import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import native_replay

ORIGINAL = b'[application]\r\nlanguage = "AUTO"\r\nmultiplayergamemode = 1\r\n'


def official(slots, names, network=1, last=None):
    """Layout taken from real single and multiplayer format 2 files of game version 1.5."""
    start = bytearray(native_replay.START_SIZE)
    struct.pack_into('<QI2H', start, 16, 1798107389, network, 1, last or len(slots) + 1)
    start[544:544 + 10] = '숲.kfm'.encode('cp949').ljust(10, b'\0')
    struct.pack_into('<I', start, 812, 30)
    for i in range(11):  # Unused slots: computer words in single player, remote human words online.
        controller, race = slots[i] if i < len(slots) else (3 if network else 2, 1000)
        struct.pack_into('<2IHi', start, 839 + i * 14, controller, race, 1, -1)
    for i in range(8):
        name = names[i] if i < len(names) else f'Player{i + 1}'
        start[1122 + i * 64:1122 + i * 64 + 64] = name.encode('cp949').ljust(64, b'\0')
    record = lambda kind, data: struct.pack('<2I', kind, len(data)) + bytes(data)
    return (b'KUFRPL01' + struct.pack('<I', 2) + bytes(81) + record(1, start) + record(2, b'KUF Map File v0.67') +
            record(3, bytes(16)) + record(6, struct.pack('<6I', 5972, 0, 0, 0, 1, 1)))


class DecodeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def inspect(self, data):
        path = self.root / 'a.kufrpl'
        path.write_bytes(data)
        return native_replay.inspect(path)

    def test_computer_and_human_matches(self):
        replay = self.inspect(official([(1, 1000), (2, 2000)], ['seo'], network=0))
        self.assertEqual((replay.map_name, replay.start, replay.ticks, replay.interval), ('숲.kfm', 1798107389, 5972, 30))
        self.assertEqual((replay.match.kind, replay.match.computers), ('computer', 1))
        self.assertTrue(self.inspect(official([(1, 1000)], ['seo'], network=0)).match.excluded)
        replay = self.inspect(official([(3, 1000), (3, 2000)], ['가', '나']))
        self.assertEqual(replay.match.names, ('가', '나'))
        self.assertTrue(replay.match.uploadable)
        self.assertTrue(self.inspect(official([(3, 1000), (3, 2000), (2, 1000)], ['가', '나'])).match.excluded)

    def test_spectated_match_lists_only_the_players(self):
        match = self.inspect(official([(3, 3000), (3, 1000), (3, 2000)], ['관전자', '가', '나'])).match
        self.assertEqual((match.names, match.humans, match.uploadable), (('가', '나'), 2, True))
        match = self.inspect(official([(3, 3000), (3, 1000), (2, 2000)], ['관전자', '가'])).match
        self.assertTrue(match.excluded)

    def test_doubtful_files_are_kept_and_not_sent(self):
        good = official([(1, 1000), (3, 2000)], ['seo', '상대'])
        newer = bytearray(good)
        newer[8] = 3
        for data in (official([(3, 1000), (3, 2000), (3, 1000)], ['seo', '상대']), official([(1, 1000), (7, 1000)], ['a', 'b']),
                     bytes(newer), good[:-1], good[:200], b''):
            match = self.inspect(data).match
            self.assertEqual(match.kind, 'unknown')
            self.assertFalse(match.excluded or match.uploadable)

    def test_new_computer_matches_are_moved_and_bounded(self):
        game = self.root / 'game/KingdomUnderFire.exe'
        records = game.parent / 'Replay/records'
        records.mkdir(parents=True)

        def save(name, slots, age):
            path = records / name
            path.write_bytes(official(slots, ['seo', '상대']))
            os.utime(path, (time.time() - age,) * 2)
        for i in range(3):
            save(f'ai{i}.kufrpl', [(1, 1000), (2, 1000)], 60 + i)
        save('old.kufrpl', [(1, 1000), (2, 1000)], 5000)
        save('writing.kufrpl', [(1, 1000), (2, 1000)], 0)
        save('people.kufrpl', [(1, 1000), (3, 1000)], 60)
        with patch('native_replay.SKIPPED_KEEP', 2):
            self.assertEqual(native_replay.set_aside(game, self.root / 'data', time.time() - 1000), 3)
        self.assertEqual(sorted(p.name for p in records.iterdir()), ['old.kufrpl', 'people.kufrpl', 'writing.kufrpl'])
        self.assertEqual(sorted(p.name for p in (self.root / 'data/Skipped').iterdir()), ['ai0.kufrpl', 'ai1.kufrpl'])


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
