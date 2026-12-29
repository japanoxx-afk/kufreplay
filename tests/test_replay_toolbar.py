import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import replay_toolbar


class ReplayToolbarTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.game = Path(folder.name) / 'KingdomUnderFire.exe'
        self.log = replay_toolbar.log_path(self.game)
        self.assertEqual(self.log, Path(folder.name) / 'Replay' / 'replay.log')
        self.log.parent.mkdir()
        self.log.write_bytes(b'19:50:42 Playback started: 10 batches\r\n')
        for name, value in (('LOAD_TIMEOUT', 0), ('FOCUS_TIMEOUT', 0), ('SETTLE', 0)):
            active = patch.object(replay_toolbar, name, value)
            active.start()
            self.addCleanup(active.stop)

    def hide(self, offset, front=True):
        with patch.object(replay_toolbar, 'game_in_front', return_value=front), \
                patch.object(replay_toolbar, 'press_h', return_value=True) as press:
            return replay_toolbar.hide(self.game, offset), press.call_count

    def test_presses_once_for_a_new_playback(self):
        offset = replay_toolbar.log_size(self.game)
        self.assertEqual(self.hide(offset), (False, 0))  # An earlier playback does not count.
        with self.log.open('ab') as stream:
            stream.write(b'19:55:00 Playback started: 20 batches\r\n')
        self.assertEqual(self.hide(offset), (True, 1))

    def test_does_nothing_after_a_stop_or_for_a_replaced_playback(self):
        with self.log.open('ab') as stream:
            stream.write(b'19:55:00 Playback started: 20 batches\r\n19:55:01 Playback stopped: after batch 1\r\n')
        self.assertEqual(self.hide(0), (False, 0))
        with patch.object(replay_toolbar, 'press_h') as press:
            self.assertFalse(replay_toolbar.hide(self.game, 0, lambda: False))
        press.assert_not_called()

    def test_never_types_into_another_window(self):
        self.assertEqual(self.hide(0, front=False), (False, 0))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows input')
    def test_windows_calls(self):
        self.assertFalse(replay_toolbar.game_in_front())
        self.assertIsInstance(replay_toolbar.press_h(), bool)


if __name__ == '__main__':
    unittest.main()
