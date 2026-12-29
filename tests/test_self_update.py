import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import self_update


class Process:
    """Stands in for the new launcher."""
    pid = 1

    def __init__(self, root, version=None, exited=False):
        self.code, self.stopped = 1 if exited else None, False
        self.root, self.version = root, version

    def start(self, executable, token):
        self.content = Path(executable).read_bytes()
        if self.version:
            with patch('self_update.VERSION', self.version):
                assert self_update.report_ready(self.root, [self_update.ARGUMENT, token])
        return self

    def poll(self):
        return self.code


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.exe = self.root / 'app' / 'KUFReplayLauncher.exe'
        self.exe.parent.mkdir()
        self.exe.write_bytes(b'old')
        self.download = self.root / 'new.exe'
        self.download.write_bytes(b'new')

    def apply(self, process, timeout=5):
        with patch('self_update._start', process.start), \
                patch('self_update._stop', lambda p: setattr(p, 'stopped', True)):
            self_update.apply(self.exe, self.download, '9.0.0', self.root, timeout)

    def names(self):
        return sorted(p.name for p in self.exe.parent.iterdir())

    def test_new_launcher_takes_over(self):
        process = Process(self.root, '9.0.0')
        self.apply(process)
        self.assertEqual((process.content, self.exe.read_bytes()), (b'new', b'new'))
        self.assertEqual(self.names(), ['KUFReplayLauncher.exe', 'KUFReplayLauncher.exe.old'])
        self.assertFalse(process.stopped)
        self.assertEqual(list((self.root / 'Updates').iterdir()), [])
        self.assertTrue(self_update.remove_previous(self.exe))
        self.assertEqual(self.names(), ['KUFReplayLauncher.exe'])

    def test_every_failure_puts_the_old_launcher_back(self):
        for process, timeout in ((Process(self.root, exited=True), 5), (Process(self.root), 0),
                                 (Process(self.root, '1.0.0'), 5)):
            with self.assertRaises(self_update.UpdateFailed):
                self.apply(process, timeout)
            self.assertTrue(process.stopped)
            self.assertEqual(self.exe.read_bytes(), b'old')
            self.assertEqual(self.names(), ['KUFReplayLauncher.exe'])
        with patch('self_update._start', side_effect=OSError('blocked')), self.assertRaises(self_update.UpdateFailed):
            self_update.apply(self.exe, self.download, '9.0.0', self.root)
        self.assertEqual(self.exe.read_bytes(), b'old')

    def test_locked_folder_leaves_everything_alone(self):
        with patch('self_update.os.replace', side_effect=PermissionError('denied')), \
                self.assertRaises(self_update.UpdateFailed):
            self_update.apply(self.exe, self.download, '9.0.0', self.root)
        self.assertEqual(self.names(), ['KUFReplayLauncher.exe'])
        self.assertEqual(self.exe.read_bytes(), b'old')

    def test_ready_signal_accepts_only_its_own_argument(self):
        for arguments in ([], ['--updated'], ['--updated', '../../x'], ['--other', 'a' * 32]):
            self.assertFalse(self_update.report_ready(self.root, arguments))
        self.assertTrue(self_update.report_ready(self.root, ['--updated', 'a' * 32]))
        saved = json.loads((self.root / 'Updates' / f"ready-{'a' * 32}.json").read_text(encoding='utf-8'))
        self.assertEqual(saved['version'], self_update.VERSION)

    def test_source_runs_never_update_themselves(self):
        self.assertIsNone(self_update.installed())


class ClosePlaybackTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows processes')
    def test_only_a_game_started_by_the_playback_is_closed(self):
        name = 'ping.exe'
        before = time.time()
        process = subprocess.Popen([name, '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertFalse(self_update.close_playback(time.time() + 5, (name,)))
        self.assertIsNone(process.poll())
        self.assertTrue(self_update.close_playback(before - 1, (name,)))
        process.wait(10)
        self.assertFalse(self_update.close_playback(before - 1, ('no-such-game.exe',)))


if __name__ == '__main__':
    unittest.main()
