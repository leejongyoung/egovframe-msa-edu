"""Restore both application schemas onto a new MySQL volume, never a host database."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import tempfile

from probe import ready
from recovery_time import locate


def volume_present(name):
    return name in sp.check_output(['docker', 'volume', 'ls', '-q', '--filter', 'name=' + name], text=True).splitlines()


def data_volume(container, destination):
    fmt = '{{range .Mounts}}{{if eq .Destination "' + destination + '"}}{{.Name}}{{end}}{{end}}'
    name = sp.check_output(['docker', 'inspect', '-f', fmt, container], text=True).strip()
    if not name or not volume_present(name):
        raise RuntimeError('Expected a disposable data volume at ' + destination)
    return name


class FixtureDatabase:
    def __init__(self, image, network='none', password=None):
        self.image = image
        self.legacy = image == 'mysql:5.7'
        self.network = network
        self.password = password
        self.container = None

    def start(self, *, initialize=False):
        env = {'MYSQL_ROOT_PASSWORD': secrets.token_hex(24), 'TZ': 'Asia/Seoul'}
        args = ['docker', 'run', '-d', '--network', self.network]
        if self.password:
            env.update(MYSQL_USER='msaportal', MYSQL_PASSWORD=self.password, MYSQL_DATABASE='msaportal')
            args += ['--name', self.network + '-mysql', '--network-alias', 'mysql']
        if initialize:
            init = Path(__file__).resolve().parents[2] / 'docker-compose/mysql/init'
            args += ['-v', f'{init}:/docker-entrypoint-initdb.d:ro']
        for key in env:
            args += ['-e', key]
        self.container = sp.check_output([*args, self.image, '--character-set-server=utf8mb4',
                                          '--collation-server=utf8mb4_unicode_ci', '--server-id=1',
                                          '--log-bin=/var/lib/mysql/recovery-bin', '--binlog-format=ROW',
                                          '--binlog-checksum=CRC32'],
                                         env={**os.environ, **env}, text=True).strip()
        ready('MySQL TCP', lambda: sp.run(self._command('mysql', '-e', 'SELECT 1'), capture_output=True).returncode == 0)

    def close(self):
        if self.container:
            # Only a container ID returned by this fixture's docker run can reach rm.
            sp.run(['docker', 'rm', '-fv', self.container], stdout=sp.DEVNULL, check=True)
            self.container = None

    def _command(self, program, *args):
        return ['docker', 'exec', '-i', self.container, 'sh', '-ec',
                'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec "$@"', 'client', program,
                '--protocol=TCP', '-h127.0.0.1', '-uroot', '--default-character-set=utf8mb4', *args]

    def query(self, statement):
        return sp.run(self._command('mysql', '-BN'), text=True, input=statement,
                      stdout=sp.PIPE, check=True).stdout.rstrip('\n')

    def _dump_command(self, *options):
        return self._command('mysqldump', '--single-transaction', '--quick', '--hex-blob',
                             '--master-data=2' if self.legacy else '--source-data=2',
                             '--routines', '--events', '--triggers', '--set-gtid-purged=OFF',
                             '--skip-comments', '--order-by-primary', '--skip-add-drop-table',
                             *options, '--databases', 'msaportal', 'reservation')

    @staticmethod
    def _manifest(file):
        file.seek(0)
        header = file.read(4096)
        # Only the server-local coordinates differ after restoring onto another server.
        marker = re.search(rb"^-- CHANGE (?:MASTER TO MASTER|REPLICATION SOURCE TO SOURCE)_LOG_FILE="
                           rb"'(recovery-bin\.\d+)', (?:MASTER|SOURCE)_LOG_POS=(\d+);$", header, re.M)
        if not marker:
            raise RuntimeError('Missing consistent snapshot coordinates')
        checksum = hashlib.sha256(header[:marker.start()] + header[marker.end():])
        for block in iter(lambda: file.read(1024 * 1024), b''):
            checksum.update(block)
        file.seek(0)
        return (marker[1].decode(), int(marker[2])), checksum.digest()

    def _dump(self, file):
        sp.run(self._dump_command(), stdout=file, check=True)
        return self._manifest(file)[1]

    def _position(self):
        status = 'SHOW MASTER STATUS' if self.legacy else 'SHOW BINARY LOG STATUS'
        name, offset, *_ = self.query(status + ';').split('\t')
        return name, int(offset)

    @contextmanager
    def snapshot(self):
        # Hold only the dump reader at its first row, after its consistent read view is open.
        # Booking writers never acquire this fixture-only advisory lock.
        gate = 'online_snapshot'
        predicate = f"IF(IS_USED_LOCK('{gate}')=CONNECTION_ID(),1,GET_LOCK('{gate}',180))"
        query = f"""SELECT COUNT(*) FROM information_schema.processlist WHERE id<>CONNECTION_ID()
                    AND state='User lock' AND info LIKE '%{gate}%'"""
        ledger = 'SELECT COUNT(*) FROM msaportal.reserve_inventory_result;'
        original = int(self.query(ledger))
        with tempfile.TemporaryFile() as backup, sp.Popen(
                self._command('mysql', '-BN', '--unbuffered'), text=True, stdin=sp.PIPE, stdout=sp.PIPE) as guard:
            guard.stdin.write(f"SELECT GET_LOCK('{gate}',0);\n")
            guard.stdin.flush()
            if guard.stdout.readline().strip() != '1':
                raise RuntimeError('Cannot synchronize backup reader')
            with sp.Popen(self._dump_command('--where=' + predicate), stdout=backup) as dump:
                def waiting():
                    if dump.poll() is not None:
                        raise RuntimeError('Backup exited before the concurrent writes')
                    return self.query(query) == '1'

                def finish():
                    concurrent = int(self.query(ledger)) - original
                    if not waiting() or concurrent <= 0:
                        raise RuntimeError('No inventory decisions committed during backup')
                    guard.stdin.close()
                    if guard.wait(timeout=10) or dump.wait(timeout=60):
                        raise RuntimeError('Online backup failed')
                    start, checksum = self._manifest(backup)
                    return backup, start, checksum, original, concurrent

                try:
                    ready('active snapshot read', waiting, 30)
                    yield finish
                finally:
                    guard.stdin.close()

    def _utc(self):
        return datetime.fromisoformat(self.query('SELECT UTC_TIMESTAMP(6);')).replace(tzinfo=timezone.utc)

    def _archive(self, folder, start, end):
        # Archive the full interval, including the deliberately unwanted final transaction.
        self.query('FLUSH BINARY LOGS;')
        sizes = {name: int(size) for name, size, *_ in
                 (row.split('\t') for row in self.query('SHOW BINARY LOGS;').splitlines())}
        first, last = (int(name.rsplit('.', 1)[1]) for name in (start[0], end[0]))
        if first >= last or sizes.get(end[0], 0) < end[1]:
            raise RuntimeError('Expected a rotated log and a post-target transaction')
        logs = []
        for number in range(first, last + 1):
            name = f'recovery-bin.{number:06d}'
            if name not in sizes:
                raise RuntimeError('Gap in the binary log archive')
            path = Path(folder) / name
            with path.open('xb') as output:
                sp.run(['docker', 'exec', self.container, 'cat', '/var/lib/mysql/' + name],
                       stdout=output, check=True)
                if output.tell() != sizes[name]:
                    raise RuntimeError('Incomplete binary log copy')
            logs.append('/logs/' + name)
        return logs

    def _replay(self, reader, folder, logs, start, target):
        # mysqlbinlog applies the start position to the first file and stop to the last.
        # Decode completely before applying anything; never print SQL or upload row images.
        logs = logs[:logs.index('/logs/' + target[0]) + 1]
        with tempfile.TemporaryFile() as changes:
            sp.run(['docker', 'run', '--rm', '--network', 'none', '-v', f'{folder}:/logs:ro', reader,
                    f'--start-position={start[1]}', f'--stop-position={target[1]}', *logs],
                   stdout=changes, check=True)
            changes.seek(0)
            sp.run(self._command('mysql', '--binary-mode'), stdin=changes, stderr=sp.PIPE, check=True)

    def recover(self, snapshot, *, after_cutoff=None, on_loss=None):
        # The recorded position is an independent oracle, never an input to the time search.
        backup, start, baseline, original, concurrent = snapshot
        expected_position = self._position()
        cutoff = self._utc()
        if self.legacy:
            cutoff = cutoff.replace(microsecond=0) + timedelta(seconds=1)
            ready('next UTC event second', lambda: self._utc() >= cutoff, 10)
        inventory = """SELECT table_schema, COUNT(*), SUM(engine='InnoDB')
                       FROM information_schema.tables WHERE table_schema IN ('msaportal','reservation')
                       GROUP BY table_schema ORDER BY table_schema;"""
        tables = self.query(inventory)
        counts = {}
        for row in tables.splitlines():
            schema, total, transactional = row.split()
            if total != transactional:
                raise RuntimeError('Non-transactional fixture table')
            counts[schema] = int(total)
        if set(counts) != {'msaportal', 'reservation'}:
            raise RuntimeError('Missing application database')
        server = self.query('SELECT @@server_uuid;')
        volume = data_volume(self.container, '/var/lib/mysql')
        with tempfile.TemporaryFile() as reference:
            expected = self._dump(reference)
        if baseline == expected or expected_position != self._position():
            raise RuntimeError('Expected a changed but quiescent recovery point')

        if after_cutoff is not None:
            after_cutoff()

        # A committed cross-schema change after the target must not leak into the restored state.
        changed = self.query('''START TRANSACTION;
            UPDATE msaportal.reserve_item SET inventory_qty=inventory_qty+1 WHERE inventory_qty IS NOT NULL;
            SELECT ROW_COUNT();
            UPDATE reservation.reserve_stream_result SET accepted=1-accepted;
            SELECT ROW_COUNT();
            COMMIT;''').splitlines()
        end = self._position()
        if len(changed) != 2 or min(map(int, changed)) < 1 or end == expected_position:
            raise RuntimeError('Post-target updates were not logged in both databases')

        recipe = Path(__file__).with_name('Binlog.Dockerfile')
        reader = sp.check_output(['docker', 'build', '-q', '-'], input=recipe.read_text(), text=True).strip()
        with tempfile.TemporaryDirectory() as folder:
            logs = self._archive(folder, start, end)
            target = locate(reader, folder, logs, start, cutoff, self.legacy)
            if target != expected_position:
                raise RuntimeError(f'Unexpected log boundary for {cutoff.isoformat()}: {target} != {expected_position}')
            self.close()
            if volume_present(volume):
                raise RuntimeError('Original MySQL volume survived removal')
            if on_loss is not None:
                on_loss()
            self.start()
            if (data_volume(self.container, '/var/lib/mysql') == volume
                    or self.query('SELECT @@server_uuid;') == server or self.query(inventory)):
                raise RuntimeError('Restore target is not a new empty server')
            sp.run(self._command('mysql'), stdin=backup, stderr=sp.PIPE, check=True)
            with tempfile.TemporaryFile() as restored:
                if self._dump(restored) != baseline:
                    raise RuntimeError('Base restore differs from the original snapshot')
            if int(self.query('SELECT COUNT(*) FROM msaportal.reserve_inventory_result;')) != original:
                raise RuntimeError('Concurrent inventory decisions leaked into the base snapshot')
            self._replay(reader, folder, logs, start, target)
        with tempfile.TemporaryFile() as restored:
            if self.query(inventory) != tables or self._dump(restored) != expected:
                raise RuntimeError('Restored schema or contents differ from the selected commit boundary')
        if self.password:
            # System schemas and accounts are not part of the application snapshot.
            self.query("GRANT ALL ON reservation.* TO 'msaportal'@'%';")
        print('Verified online PITR:', counts, cutoff.isoformat(), start, 'through', target,
              'excluding', end, 'concurrent decisions:', concurrent, flush=True)
        return {'tables': counts, 'logFiles': len(logs), 'excludedUpdates': len(changed),
                'concurrentDecisions': concurrent}
