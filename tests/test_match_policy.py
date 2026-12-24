import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from match_policy import inspect_replay, inspect_trace


def record(kind, payload):
    return struct.pack('<2I', kind, len(payload)) + payload


def capture(slots, names=(), mode=1, bootstrap=True):
    """slots = [(controller, race)] of the participating slots."""
    initial = bytearray(664)
    struct.pack_into('<I', initial, 16, mode)
    raw = b'KUFTRC01' + record(1, initial)
    raw += record(9, struct.pack('<I', 1) + b''.join(
        n.encode('cp949').ljust(64, b'\0') for n in (list(names) + [''] * 8)[:8]))
    if bootstrap:
        values = [1, 0, 1, len(slots), 0, 0, 0, 30]
        # Unused slots keep the computer controller word in real captures.
        for controller, race in (list(slots) + [(2, 1000)] * 11)[:11]:
            values += [controller, race, 1, 1]
        raw += record(8, struct.pack('<52I16s', *values, bytes(16)))
    return raw


class MatchPolicyTests(unittest.TestCase):
    def test_humans_only_match_is_uploadable(self):
        match = inspect_trace(capture([(1, 1000), (3, 2000)], ['가', '나']))
        self.assertEqual((match.kind, match.humans, match.names), ('humans', 2, ('가', '나')))
        self.assertTrue(match.uploadable)
        self.assertFalse(match.excluded)

    def test_any_computer_excludes_the_match(self):
        match = inspect_trace(capture([(1, 1000), (3, 2000), (2, 1000)], ['가', '나', 'Computer']))
        self.assertEqual((match.kind, match.computers), ('computer', 1))
        self.assertTrue(match.excluded)
        self.assertFalse(match.uploadable)

    def test_single_player_is_excluded(self):
        self.assertTrue(inspect_trace(capture([], mode=0, bootstrap=False)).excluded)

    def test_missing_participants_are_kept_but_never_sent(self):
        for raw in (capture([(1, 1000)], bootstrap=False), b'', b'KUFTRC01', b'junk' * 20):
            match = inspect_trace(raw)
            self.assertEqual(match.kind, 'unknown')
            self.assertFalse(match.excluded)
            self.assertFalse(match.uploadable)

    def test_observers_and_empty_slots_are_not_players(self):
        match = inspect_trace(capture([(1, 1000), (3, 3000), (3, 1000)], ['가', '관전', 'Player3']))
        self.assertEqual(match.names, ('가',))
        self.assertFalse(match.uploadable)

    def test_replay_container(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.kufreplay'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('commands.bin', capture([(1, 1000), (3, 1000)], ['a', 'b']))
            self.assertTrue(inspect_replay(path).uploadable)
            path.write_bytes(b'broken')
            self.assertFalse(inspect_replay(path).uploadable)


if __name__ == '__main__':
    unittest.main()
