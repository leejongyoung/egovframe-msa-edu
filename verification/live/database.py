"""Restore both application schemas onto a new MySQL volume, never a host database."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import subprocess as sp
import tempfile

from probe import ready


class FixtureDatabase:
    def __init__(self, image, network='none', password=None):
        self.image = image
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

    def _volume(self):
        fmt = '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Name}}{{end}}{{end}}'
        name = sp.check_output(['docker', 'inspect', '-f', fmt, self.container], text=True).strip()
        if not name or not self._present(name):
            raise RuntimeError('Expected a disposable MySQL data volume')
        return name

    @staticmethod
    def _present(name):
        return name in sp.check_output(['docker', 'volume', 'ls', '-q', '--filter', 'name=' + name], text=True).splitlines()

    def _dump(self, file):
        # No dates or server GTIDs in the comparison. Keep binary data and schema settings.
        command = self._command('mysqldump', '--single-transaction', '--quick', '--hex-blob',
                                '--routines', '--events', '--triggers', '--set-gtid-purged=OFF',
                                '--skip-comments', '--order-by-primary', '--skip-add-drop-table',
                                '--databases', 'msaportal', 'reservation')
        sp.run(command, stdout=file, check=True)
        if not file.tell():
            raise RuntimeError('Empty MySQL backup')
        file.seek(0)
        checksum = hashlib.sha256()
        for block in iter(lambda: file.read(1024 * 1024), b''):
            checksum.update(block)
        file.seek(0)
        return checksum.digest()

    def _position(self):
        status = 'SHOW MASTER STATUS' if self.image == 'mysql:5.7' else 'SHOW BINARY LOG STATUS'
        name, offset, *_ = self.query(status + ';').split('\t')
        return name, int(offset)

    @contextmanager
    def snapshot(self):
        # Take the initial dump while idle. Refuse ambiguous coordinates if a writer slips in.
        with tempfile.TemporaryFile() as backup:
            start = self._position()
            checksum = self._dump(backup)
            if self._position() != start:
                raise RuntimeError('Binary log advanced during the base snapshot')
            yield backup, start, checksum

    def _archive(self, folder, start, target):
        # Close the last log only after a later transaction has committed in that same file.
        self.query('FLUSH BINARY LOGS;')
        sizes = {name: int(size) for name, size, *_ in
                 (row.split('\t') for row in self.query('SHOW BINARY LOGS;').splitlines())}
        first, last = (int(name.rsplit('.', 1)[1]) for name in (start[0], target[0]))
        if first >= last or sizes.get(target[0], 0) <= target[1]:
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
        with tempfile.TemporaryFile() as changes:
            sp.run(['docker', 'run', '--rm', '--network', 'none', '-v', f'{folder}:/logs:ro', reader,
                    f'--start-position={start[1]}', f'--stop-position={target[1]}', *logs],
                   stdout=changes, check=True)
            changes.seek(0)
            sp.run(self._command('mysql', '--binary-mode'), stdin=changes, stderr=sp.PIPE, check=True)

    def recover(self, snapshot):
        # Stop all writers before recording the target. Only the base dump and raw logs survive.
        backup, start, baseline = snapshot
        target = self._position()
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
        volume = self._volume()
        with tempfile.TemporaryFile() as reference:
            expected = self._dump(reference)
        if baseline == expected or target != self._position():
            raise RuntimeError('Expected a changed but quiescent recovery point')

        # A committed cross-schema change after the target must not leak into the restored state.
        changed = self.query('''START TRANSACTION;
            UPDATE msaportal.reserve_item SET inventory_qty=inventory_qty+1 WHERE inventory_qty IS NOT NULL;
            SELECT ROW_COUNT();
            UPDATE reservation.reserve_stream_result SET accepted=1-accepted;
            SELECT ROW_COUNT();
            COMMIT;''').splitlines()
        end = self._position()
        if len(changed) != 2 or min(map(int, changed)) < 1 or end[0] != target[0] or end[1] <= target[1]:
            raise RuntimeError('Post-target updates were not logged in both databases')

        recipe = Path(__file__).with_name('Binlog.Dockerfile')
        reader = sp.check_output(['docker', 'build', '-q', '-'], input=recipe.read_text(), text=True).strip()
        with tempfile.TemporaryDirectory() as folder:
            logs = self._archive(folder, start, target)
            self.close()
            if self._present(volume):
                raise RuntimeError('Original MySQL volume survived removal')
            self.start()
            if self._volume() == volume or self.query('SELECT @@server_uuid;') == server or self.query(inventory):
                raise RuntimeError('Restore target is not a new empty server')
            sp.run(self._command('mysql'), stdin=backup, stderr=sp.PIPE, check=True)
            with tempfile.TemporaryFile() as restored:
                if self._dump(restored) != baseline:
                    raise RuntimeError('Base restore differs from the original snapshot')
            self._replay(reader, folder, logs, start, target)
        with tempfile.TemporaryFile() as restored:
            if self.query(inventory) != tables or self._dump(restored) != expected:
                raise RuntimeError('Restored schema or contents differ from the selected commit boundary')
        if self.password:
            # System schemas and accounts are not part of the application snapshot.
            self.query("GRANT ALL ON reservation.* TO 'msaportal'@'%';")
        print('Verified PITR:', counts, start, 'through', target, 'excluding', end, flush=True)
        return {'tables': counts, 'logFiles': len(logs), 'excludedUpdates': len(changed)}
