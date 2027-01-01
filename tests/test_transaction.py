from functools import cached_property
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from fractal import transaction


def snapshot(path):
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


class TransactionTests(unittest.TestCase):
    @cached_property
    def root(self) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        home = base / 'home'
        home.mkdir()
        home_patch = mock.patch.dict(os.environ, {'HOME': str(home)})
        home_patch.start()
        self.addCleanup(home_patch.stop)
        root = base / 'checkout'
        root.mkdir()
        return root

    def child(self, code):
        return subprocess.run([sys.executable, '-c', code, str(self.root)],
                              env=os.environ.copy(), capture_output=True, text=True)

    def test_publish_preserves_modes_and_only_prunes_requested_dirs(self):
        source = self.root / 'old/nested/file'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'old')
        source.chmod(0o751)
        before = {'old/nested/file': snapshot(source)}
        after = {'new/file': (b'new', 0o640)}
        with transaction.locked(self.root, recover=True):
            transaction.publish(self.root, before, after, prune=['old/nested'])
        self.assertEqual(snapshot(self.root / 'new/file'), (b'new', 0o640))
        self.assertFalse(source.parent.exists())
        self.assertTrue((self.root / 'old').is_dir())

    def test_default_keeps_empty_directories(self):
        source = self.root / 'app/models/item.rb'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'item')
        with transaction.locked(self.root, recover=True):
            transaction.publish(self.root, {'app/models/item.rb': snapshot(source)}, {})
        self.assertTrue(source.parent.is_dir())

    def test_stale_source_or_destination_refused(self):
        source = self.root / 'source'
        source.write_bytes(b'changed')
        with transaction.locked(self.root, recover=True):
            with self.assertRaisesRegex(ValueError, 'changed'):
                transaction.publish(self.root, {'source': (b'old', 0o644)},
                                    {'destination': (b'new', 0o644)})
        self.assertEqual(source.read_bytes(), b'changed')
        self.assertFalse((self.root / 'destination').exists())

    def test_concurrent_destination_creation_does_not_clobber_user_file(self):
        dest = self.root / 'new'
        link = os.link

        def create_first(*args, **kwargs):
            dest.write_bytes(b'user')
            return link(*args, **kwargs)

        with transaction.locked(self.root, recover=True), mock.patch.object(os, 'link', create_first):
            with self.assertRaisesRegex(ValueError, 'modified file'):
                transaction.publish(self.root, {}, {'new': (b'planned', 0o600)})
        self.assertEqual(dest.read_bytes(), b'user')

    def test_edit_during_recovery_is_preserved(self):
        dest = self.root / 'dest'

        def interrupt(*args):
            raise OSError('publication interrupted')

        def edit(*args):
            dest.write_bytes(b'user')

        with transaction.locked(self.root, recover=True), \
             mock.patch.object(transaction, '_remove_empty', interrupt), \
             mock.patch.object(transaction, '_restore_dirs', edit):
            with self.assertRaisesRegex(ValueError, 'modified file'):
                transaction.publish(self.root, {}, {'dest': (b'planned', 0o600)})
        self.assertEqual(dest.read_bytes(), b'user')

    def test_failed_write_restores_files_and_created_directories(self):
        source = self.root / 'old/file'
        source.parent.mkdir()
        source.write_bytes(b'original')
        source.chmod(0o640)
        original = transaction._write
        calls = 0

        def fail_once(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('injected failure')
            return original(*args)

        with mock.patch.object(transaction, '_write', fail_once):
            with transaction.locked(self.root, recover=True):
                with self.assertRaisesRegex(OSError, 'injected failure'):
                    transaction.publish(self.root, {'old/file': snapshot(source)},
                                        {'new/a': (b'a', 0o600), 'new/b': (b'b', 0o600)})
        self.assertEqual(snapshot(source), (b'original', 0o640))
        self.assertFalse((self.root / 'new').exists())

    def test_process_crash_and_interrupted_recovery(self):
        source = self.root / 'old/file'
        source.parent.mkdir()
        source.parent.chmod(0o751)
        source.write_bytes(b'original')
        source.chmod(0o640)
        code = '''
import os, sys
from pathlib import Path
from fractal import transaction as t
root = Path(sys.argv[1])
original = t._remove_empty
def crash(*args):
    original(*args)
    os._exit(71)
t._remove_empty = crash
with t.locked(root, recover=True):
    t.publish(root, {'old/file': (b'original', 0o640)}, {'new/file': (b'new', 0o600)}, prune=['old'])
'''
        self.assertEqual(self.child(code).returncode, 71)
        self.assertFalse(source.exists())
        for args in (["python", "--apply", "--policy", "policy.json"], ["terraform", "--apply"]):
            rejected = self.child(f'''
import os, sys
from fractal import scan
os.chdir(sys.argv[1])
sys.exit(scan.main({args!r}))
''')
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            if args[0] == "terraform":
                self.assertIn("recovery", rejected.stderr)
            self.assertFalse(source.exists())
            self.assertEqual((self.root / 'new/file').read_bytes(), b'new')
        with self.assertRaisesRegex(ValueError, 'recovery'):
            with transaction.locked(self.root, recover=False):
                pass
        recovery_crash = '''
import os, sys
from pathlib import Path
from fractal import transaction as t
original = t._write
def crash(*args):
    original(*args)
    os._exit(72)
t._write = crash
with t.locked(Path(sys.argv[1]), recover=True):
    pass
'''
        self.assertEqual(self.child(recovery_crash).returncode, 72)
        with transaction.locked(self.root, recover=True):
            pass
        self.assertEqual(snapshot(source), (b'original', 0o640))
        self.assertEqual(stat.S_IMODE(source.parent.stat().st_mode), 0o751)
        self.assertFalse((self.root / 'new').exists())
        with transaction.locked(self.root, recover=False):
            pass

    def test_recovery_does_not_write_to_a_different_checkout_path(self):
        source = self.root / 'source'
        source.write_bytes(b'old')
        source.chmod(0o644)
        code = '''
import os, sys
from pathlib import Path
from fractal import transaction as t
root = Path(sys.argv[1])
t._write = lambda *args: os._exit(74)
with t.locked(root, recover=True):
    t.publish(root, {'source': (b'old', 0o644)}, {'dest': (b'new', 0o644)})
'''
        self.assertEqual(self.child(code).returncode, 74)
        other = self.root.rename(self.root.with_name('other'))
        (other / 'source').unlink()
        with self.assertRaisesRegex(ValueError, 'different checkout'):
            with transaction.locked(other, recover=True):
                pass
        self.assertFalse((other / 'source').exists())
        other.rename(self.root)
        with transaction.locked(self.root, recover=True):
            self.assertEqual(source.read_bytes(), b'old')

    def test_recovery_refuses_diverging_user_edits(self):
        source = self.root / 'file'
        source.write_bytes(b'old')
        source.chmod(0o644)
        code = '''
import os, sys
from pathlib import Path
from fractal import transaction as t
original = t._write
def crash(*args):
    original(*args)
    os._exit(73)
t._write = crash
with t.locked(Path(sys.argv[1]), recover=True):
    t.publish(Path(sys.argv[1]), {'file': (b'old', 0o644)}, {'file': (b'new', 0o644)})
'''
        self.assertEqual(self.child(code).returncode, 73)
        source.write_bytes(b'user edit')
        with self.assertRaisesRegex(ValueError, 'modified file'):
            with transaction.locked(self.root, recover=True):
                pass
        self.assertEqual(source.read_bytes(), b'user edit')

    def test_lock_contention_between_processes(self):
        code = '''
import sys
from pathlib import Path
from fractal import transaction as t
with t.locked(Path(sys.argv[1]), recover=True):
    print('locked', flush=True)
    sys.stdin.readline()
'''
        process = subprocess.Popen([sys.executable, '-u', '-c', code, str(self.root)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=os.environ.copy())
        try:
            assert process.stdout is not None
            self.assertEqual(process.stdout.readline().strip(), 'locked')
            with self.assertRaisesRegex(ValueError, 'locked'):
                with transaction.locked(self.root, recover=False):
                    pass
        finally:
            process.communicate('\n', timeout=10)
        self.assertEqual(process.returncode, 0)

    def test_state_inside_checkout_is_rejected_without_creating_directories(self):
        with mock.patch.dict(os.environ, {'HOME': str(self.root)}):
            with self.assertRaisesRegex(ValueError, 'outside the checkout'):
                with transaction.locked(self.root, recover=False):
                    pass
        self.assertFalse((self.root / '.local').exists())

    def test_post_install_verification_rolls_back_incomplete_removal(self):
        source = self.root / 'source'
        source.write_bytes(b'original')
        before = {'source': snapshot(source)}
        original_unlink = transaction._unlink

        def skip_source(root_fd, path):
            if path != 'source':
                original_unlink(root_fd, path)

        with mock.patch.object(transaction, '_unlink', skip_source):
            with transaction.locked(self.root, recover=True):
                with self.assertRaisesRegex(ValueError, 'changed during publication'):
                    transaction.publish(self.root, before, {'dest': (b'new', 0o600)})
        self.assertEqual(snapshot(source), before['source'])
        self.assertFalse((self.root / 'dest').exists())

    def test_symlink_path_is_not_followed(self):
        outside = self.root.parent / 'outside'
        outside.mkdir()
        (outside / 'file').write_bytes(b'outside')
        (self.root / 'link').symlink_to(outside, target_is_directory=True)
        with transaction.locked(self.root, recover=True):
            with self.assertRaises((ValueError, OSError)):
                transaction.publish(self.root, {}, {'link/file': (b'changed', 0o644)})
        self.assertEqual((outside / 'file').read_bytes(), b'outside')


if __name__ == '__main__':
    unittest.main()
