"""Restore both application schemas onto a new MySQL volume, never a host database."""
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
                                          '--collation-server=utf8mb4_unicode_ci'],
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

    def recover(self):
        # All application writers must be stopped before taking the recovery point.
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
        # Anonymous host file survives the volume loss but never becomes a CI artifact.
        with tempfile.TemporaryFile() as backup:
            expected = self._dump(backup)
            self.close()
            if self._present(volume):
                raise RuntimeError('Original MySQL volume survived removal')
            self.start()
            if self._volume() == volume or self.query('SELECT @@server_uuid;') == server or self.query(inventory):
                raise RuntimeError('Restore target is not a new empty server')
            sp.run(self._command('mysql'), stdin=backup, stderr=sp.PIPE, check=True)
        with tempfile.TemporaryFile() as restored:
            if self.query(inventory) != tables or self._dump(restored) != expected:
                raise RuntimeError('Restored schema or contents differ from the backup')
        if self.password:
            # System schemas and accounts are not part of the application snapshot.
            self.query("GRANT ALL ON reservation.* TO 'msaportal'@'%';")
        print('Verified full database restoration:', counts, flush=True)
        return counts
