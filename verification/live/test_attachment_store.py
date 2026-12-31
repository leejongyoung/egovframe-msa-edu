from pathlib import Path
import tempfile
import unittest

from attachment_store import digest, stage


class AttachmentRestoreTest(unittest.TestCase):
    def test_incomplete_archive_stops_before_copying_any_file(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder)
            target = archive / 'new'
            target.mkdir()
            expected = {'a': (Path('202612/a.txt'), 3), 'b': (Path('202612/b.txt'), 3)}
            for key in expected:
                (archive / key).write_bytes(b'abc')
            manifest = {k: (*info, digest(archive / k)) for k, info in expected.items()}
            (archive / 'b').unlink()
            for content in (None, b'ab', b'xyz'):
                with self.subTest(content=content):
                    if content is not None:
                        (archive / 'b').write_bytes(content)
                    with self.assertRaises(ValueError):
                        stage(archive, manifest, expected, target)
                    self.assertEqual(list(target.iterdir()), [])

    def test_only_objects_referenced_at_cutoff_are_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder)
            (archive / 'first').write_bytes(b'original')
            (archive / 'later').write_bytes(b'replaced')
            name = Path('202612/proof.txt')
            manifest = {key: (name, 8, digest(archive / key)) for key in ('first', 'later')}
            target = archive / 'new'
            stage(archive, manifest, {'first': (name, 8)}, target)
            self.assertEqual((target / name).read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
