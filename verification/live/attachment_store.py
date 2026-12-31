"""Keep attachment bytes outside the database backup and the portal container."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess as sp
import tempfile
from uuid import UUID

from database import data_volume, volume_present

MOUNT = '/app/msa-attach-volume'


def metadata(sql):
    rows = sql('''SELECT attachment_id, physical_file_name, attachment_size
                  FROM attachment WHERE delete_at=0 ORDER BY attachment_id;''')
    files = {}
    for row in rows.splitlines():
        key, name, size = row.split('\t')
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or len(path.parts) != 2:
            raise ValueError('Expected a relative attachment path under the monthly directory')
        files[str(UUID(key))] = (path, int(size))
    return files


def digest(path):
    checksum = sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.digest()


def stage(archive, manifest, expected, destination):
    # Never expose a partial restore: validate the entire set before populating the new volume.
    for key, (name, size) in expected.items():
        source = archive / key
        if source.is_symlink() or not source.is_file():
            raise ValueError('Missing attachment object')
        if source.stat().st_size != size or manifest.get(key) != (name, size, digest(source)):
            raise ValueError('Attachment content or metadata mismatch')
    for key, (name, _) in expected.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(archive / key, target)


class AttachmentStore:
    def __init__(self, folder):
        self.archive = folder / 'attachment-backup'
        self.archive.mkdir(mode=0o700)
        self.manifest = {}
        self.original = None

    def mount(self, container, sql):
        self.container = container
        volume = data_volume(container, MOUNT)
        if self.original is None:
            self.original = volume
            return
        if volume == self.original:
            raise RuntimeError('Portal reused the original attachment volume')
        expected = metadata(sql)
        if expected != self.at_cutoff:
            raise RuntimeError('Recovered metadata differs from the selected point in time')
        with tempfile.TemporaryDirectory(dir=self.archive) as directory:
            stage(self.archive, self.manifest, expected, Path(directory))
            sp.run(['docker', 'cp', directory + '/.', container + ':' + MOUNT], check=True)

    def capture(self, sql):
        self.at_cutoff = metadata(sql)
        if len(self.at_cutoff) != 2:
            raise RuntimeError('Expected two committed reservation files')
        self._copy(self.at_cutoff)

    def _copy(self, files):
        for key, (name, size) in files.items():
            target = self.archive / key
            sp.run(['docker', 'cp', f'{self.container}:{MOUNT}/{name}', str(target)], check=True)
            if target.is_symlink() or not target.is_file() or target.stat().st_size != size:
                raise ValueError('Incomplete attachment backup')
            self.manifest[key] = (name, size, digest(target))

    def capture_later(self, sql):
        later = {key: entry for key, entry in metadata(sql).items() if key not in self.at_cutoff}
        if len(later) != 1:
            raise RuntimeError('Expected one post-cutoff upload')
        self._copy(later)

    def discard(self):
        sp.run(['docker', 'rm', '-fv', self.container], check=True, stdout=sp.DEVNULL)
        if volume_present(self.original):
            raise RuntimeError('Original attachment volume survived removal')

    def verify(self):
        for key, (name, _, _) in self.manifest.items():
            result = sp.run(['docker', 'exec', self.container, 'test', '-f', f'{MOUNT}/{name}'])
            if result.returncode != (0 if key in self.at_cutoff else 1):
                raise RuntimeError('Unexpected restored attachment inventory')
        return {'restored': len(self.at_cutoff), 'excluded': len(self.manifest) - len(self.at_cutoff)}
