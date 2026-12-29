import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_replay
import observer_view
from test_native_replay import official

BASE = native_replay.HEADER + 8


def match(slots, names, view, network=1):
    data = bytearray(official(slots, names, network=network))
    struct.pack_into('<I', data, BASE + observer_view.VIEW, view)
    data[BASE + observer_view.HOST] = view == 0
    races = [slots[i][1] if i < len(slots) else 1000 for i in range(11)]
    command = struct.pack('<3I2HI11I11I', 20, 0, 96, 1007, 0, 12345, *races, 0, *[3] * 10)
    record = struct.pack('<2I', 4, len(command)) + command
    return bytes(data[:-32]) + record + bytes(data[-32:])


class ObserverViewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / 'a_multi_p0_v1.5.kufrpl'

    def test_player_recording_becomes_the_spectators_recording(self):
        slots, names = [(3, 1000), (3, 2000), (3, 3000)], ['가', '나', '관전자']
        self.path.write_bytes(match(slots, names, 0))
        self.assertEqual(observer_view.available(self.path), observer_view.SPECTATED)
        copy = observer_view.prepare(self.path, self.root)
        self.assertEqual(copy.read_bytes(), match(slots, names, 2))
        self.assertEqual(self.path.read_bytes(), match(slots, names, 0))
        self.assertEqual(observer_view.available(copy), observer_view.RECORDED)
        self.assertEqual(observer_view.prepare(copy, self.root), copy)

    def test_match_without_spectator_gets_one_in_the_free_slot(self):
        self.path.write_bytes(match([(3, 1000), (3, 2000)], ['가', '나'], 1))
        self.assertEqual(observer_view.available(self.path), observer_view.ADDED)
        copy = observer_view.prepare(self.path, self.root)
        self.assertEqual(copy.read_bytes(), match([(3, 1000), (3, 2000), (3, 3000)], ['가', '나'], 2))
        self.assertEqual(native_replay.inspect(copy).match.names, ('가', '나'))

    def test_learned_shift_corrects_only_the_call_count(self):
        slots, names = [(3, 1000), (3, 2000)], ['가', '나']
        check = lambda kind, *values: struct.pack('<6I', kind, 16, *values)
        make = lambda extra: (lambda data: data[:-32] + check(3, 20, 0, 0, 0) + check(5, 20, 981126850, 12 + extra,
                              982169352 + extra) + struct.pack('<8I', 6, 24, 30, 7, 20 + extra, 90 + extra, 1, 1))
        self.path.write_bytes(make(0)(match(slots, names, 0)))
        line = ('2026-12-25 17:20:49 Playback stopped: after batch 1 expected tick=20 seed=981126850 rng=15 '
                'checksum=982169355 actual tick=20 seed={} rng=18 checksum={}')
        self.assertFalse(observer_view.learn(self.path, self.root, 'Playback started: 1 batches'))
        self.assertFalse(observer_view.learn(self.path, self.root, line.format(1, 982169358)))
        self.assertFalse(observer_view.learn(self.path, self.root, line.format(981126850, 982169399)))
        self.assertIsNone(observer_view.known_shift(self.path, self.root))
        self.assertEqual(observer_view.prepare(self.path, self.root).read_bytes(),
                         make(3)(match([*slots, (3, 3000)], names, 2)))
        self.assertTrue(observer_view.learn(self.path, self.root, line.format(981126850, 982169358)))
        self.assertEqual(observer_view.known_shift(self.path, self.root), 6)
        self.assertEqual(observer_view.prepare(self.path, self.root).read_bytes(),
                         make(6)(match([*slots, (3, 3000)], names, 2)))

    def test_full_map_needs_no_shift_and_signed_log_numbers_are_read(self):
        data = bytearray(match([(3, 1000), (3, 2000)], ['가', '나'], 0))
        for name, shift in ((b'(2)DarkOrigin_beta.kfm', 0), (b'(3)TauCross.kfm', 3), (b'Other.kfm', 3)):
            struct.pack_into('32s', data, BASE + observer_view.MAP_NAME, name)
            self.assertEqual(observer_view.usual_shift(data[BASE:BASE + native_replay.START_SIZE]), shift)
        self.path.write_bytes(data)
        # The line that 0.5.2 could not read.
        line = ('2026-12-29 22:01:07 Playback stopped: after batch 1 expected tick=20 seed=-476126916 rng=48 '
                'checksum=-474885179 actual tick=20 seed=-476126916 rng=45 checksum=-474885182\r\n')
        self.assertEqual(observer_view.stopped_at(line), 20)
        self.assertTrue(observer_view.learn(self.path, self.root, line))
        self.assertEqual(observer_view.known_shift(self.path, self.root), 0)

    def test_added_spectator_sends_the_turn_messages_that_the_game_waits_for(self):
        message = lambda sender, *body: struct.pack('<4I', 4, 12 + len(body[0]), 30, sender) + struct.pack(
            '<I', len(body[0])) + body[0]
        turn = lambda sender: message(sender, struct.pack('<H', 98)) + message(sender, struct.pack('<2H2I', 1004, sender, 7, 20))
        kept = lambda sender: message(sender, struct.pack('<H', 98))
        batch = lambda *parts: b''.join(parts) + struct.pack('<6I', 5, 16, 30, 0, 0, 0)
        train = message(1, struct.pack('<2HI', 400, 1, 0))
        end = lambda commands: struct.pack('<8I', 6, 24, 60, 7, 0, 90, 2, commands)
        head = lambda slots, view: match(slots, ['가', '나'], view)[:-32]
        slots = [(3, 1000), (3, 2000)]
        self.path.write_bytes(head(slots, 0) + batch(turn(0), train, turn(1)) + batch(turn(1)) + end(8))
        self.assertEqual(observer_view.prepare(self.path, self.root).read_bytes(),
                         head([*slots, (3, 3000)], 2) + batch(kept(0), train, kept(1), kept(2)) +
                         batch(kept(1), kept(2)) + end(7))

    def test_copy_ends_when_the_last_opponent_leaves(self):
        # Two recordings of one match: the loser's ends first, the winner's a batch later.
        message = lambda sender, value: struct.pack('<5I2H2I', 4, 24, 30, sender, 12, 100, sender, value, sender)
        batch = lambda tick, *parts: b''.join(parts) + struct.pack('<6I', 5, 16, tick, 5, 6, 7)
        end = lambda tick, batches, commands: struct.pack('<8I', 6, 24, tick, 5, 6, 7, batches, commands)
        slots, names = [(3, 1000), (3, 2000), (3, 3000)], ['가', '나', '관전자']
        head = lambda view: match(slots, names, view)[:-32]
        first = batch(20, message(2, 800), message(0, 1)) + batch(30, message(1, 800))
        self.path.write_bytes(head(0) + first + batch(40, message(0, 800)) + end(40, 3, 5))
        self.assertEqual(observer_view.prepare(self.path, self.root).read_bytes(), head(2) + first + end(30, 2, 4))

    def test_blocked_file_is_remembered_until_the_next_version(self):
        self.path.write_bytes(match([(3, 1000), (3, 2000)], ['가', '나'], 0))
        self.assertFalse(observer_view.blocked(self.path, self.root))
        observer_view.block(self.path, self.root)
        self.assertTrue(observer_view.blocked(self.path, self.root))
        self.assertIsNone(observer_view.known_shift(self.path, self.root))
        with patch('observer_view.VERSION', '99.0.0'):
            self.assertFalse(observer_view.blocked(self.path, self.root))
        self.assertIsNone(observer_view.stopped_at('Playback started'))

    def test_other_matches_are_left_alone(self):
        for data in (match([(1, 1000), (2, 2000)], ['가'], 0, network=0),
                     match([(3, 1000), (2, 2000)], ['가'], 0),
                     match([(3, 1000 + i % 2 * 1000) for i in range(8)], list('가나다라마바사아'), 0), b'KUFRPL01'):
            self.path.write_bytes(data)
            self.assertEqual(observer_view.available(self.path), '')
        with self.assertRaises(ValueError):
            observer_view.convert(match([(1, 1000), (2, 2000)], ['가'], 0, network=0))

    def test_files_put_into_the_launcher_folder_are_listed(self):
        game, imports = self.root / 'game' / 'KingdomUnderFire.exe', self.root / 'Replays'
        own = game.parent / 'Replay' / 'records'
        own.mkdir(parents=True)
        imports.mkdir()
        data = match([(3, 1000), (3, 2000)], ['가', '나'], 0)
        (own / 'mine_multi_p0.kufrpl').write_bytes(data)
        (imports / 'mine_multi_p0.kufrpl').write_bytes(data)
        self.path.write_bytes(data)
        added = native_replay.import_file(self.path, imports)
        self.assertEqual(native_replay.import_file(self.path, imports), added)
        self.path.write_bytes(data + b'x')
        self.assertNotEqual(native_replay.import_file(self.path, imports), added)
        rows = [(path.name[:4], info['imported']) for path, info in native_replay.listing(game, None, imports)]
        self.assertEqual(sorted(rows), [('a_mu', True), ('a_mu', True), ('mine', False)])
        self.assertEqual(len(native_replay.listing(game)), 1)


if __name__ == '__main__':
    unittest.main()
