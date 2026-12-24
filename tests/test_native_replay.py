import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import native_replay

ORIGINAL = b'[application]\r\nlanguage = "AUTO"\r\nmultiplayergamemode = 1\r\n'


class NativeReplayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.game = self.root / 'game' / 'KingdomUnderFire.exe'
        (self.game.parent / 'res').mkdir(parents=True)
        self.ini = native_replay.ini_path(self.game)

    def test_enable_changes_one_value_and_keeps_a_backup(self):
        self.ini.write_bytes(ORIGINAL)
        self.assertFalse(native_replay.enabled(self.game))
        self.assertTrue(native_replay.set_enabled(self.game, True, self.root / 'b'))
        self.assertEqual(self.ini.read_bytes(), ORIGINAL.replace(b'[application]', b'[application]\r\nreplay = 1'))
        self.assertTrue(native_replay.enabled(self.game))
        self.assertFalse(native_replay.set_enabled(self.game, True, self.root / 'b'))
        native_replay.set_enabled(self.game, False, self.root / 'b')
        self.assertFalse(native_replay.enabled(self.game))
        self.assertEqual((self.root / 'b/kufmain.ini.original').read_bytes(), ORIGINAL)
        self.assertEqual(list(self.ini.parent.iterdir()), [self.ini])

    def test_other_sections_and_similar_keys_are_untouched(self):
        self.ini.write_bytes(b'[other]\nreplay=1\n[Application]\nreplayKeepDays=3\nReplay = 0 ; note\n[z]\nreplay=1\n')
        self.assertFalse(native_replay.enabled(self.game))
        native_replay.set_enabled(self.game, True)
        self.assertEqual(self.ini.read_bytes(),
                         b'[other]\nreplay=1\n[Application]\nreplayKeepDays=3\nReplay = 1; note\n[z]\nreplay=1\n')
        self.assertTrue(native_replay.enabled(self.game))

    def test_missing_section_and_missing_file(self):
        self.assertFalse(native_replay.enabled(self.game))
        with self.assertRaises(OSError):
            native_replay.set_enabled(self.game, True)
        self.ini.write_bytes(b'')
        native_replay.set_enabled(self.game, True)
        self.assertTrue(native_replay.enabled(self.game))

    def test_listing_accepts_only_official_files(self):
        folder = self.game.parent / 'Replay' / 'user'
        folder.mkdir(parents=True)
        (folder / '2026-12-24_10-00-00_multi_p2.kufrpl').write_bytes(b'KUFRPL01data')
        (folder / '2026-12-25_10-00-00.kufrpl').write_bytes(b'KUFRPL01data')
        (folder / 'fake.kufrpl').write_bytes(b'MZ')
        with patch.dict('os.environ', {'LOCALAPPDATA': str(self.root / 'l'), 'APPDATA': str(self.root / 'r')}):
            items = native_replay.listing(self.game)
        self.assertEqual([(info['when'].day, info['multiplayer']) for _, info in items], [(25, False), (24, True)])

    def test_play_uses_the_official_option_without_a_shell(self):
        path = self.root / 'a b & c.kufrpl'
        path.write_bytes(b'KUFRPL01')
        with patch('native_replay.steam_executable', return_value=Path('steam.exe')), \
                patch('native_replay.subprocess.Popen') as run:
            native_replay.play(path)
            self.assertEqual(run.call_args.args[0], ['steam.exe', '-applaunch', '2183600', '-replay', str(path)])
            path.write_bytes(b'other')
            with self.assertRaises(ValueError):
                native_replay.play(path)
            self.assertEqual(run.call_count, 1)


if __name__ == '__main__':
    unittest.main()
