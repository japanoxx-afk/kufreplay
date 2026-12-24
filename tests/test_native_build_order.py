import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_order import load_build_order
from test_native_replay import official


def order(tick, player, op, *values):
    data = struct.pack('<2H', op, player) + struct.pack({1: '<i', 3: '<2hi'}[len(values)], *values)
    return struct.pack('<5I', 4, len(data) + 12, tick, player, len(data)) + data


class NativeBuildOrderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'a.kufrpl'

    def load(self, commands, damage=lambda data: data):
        data = official([(3, 3000), (3, 1000), (3, 2000)], ['관전자', '가', '나'])
        self.path.write_bytes(damage(data[:-32] + commands + data[-32:]))
        return load_build_order(self.path)

    def test_orders_of_a_spectated_match(self):
        report = self.load(order(33, 1, 400, 0) + order(1000, 2, 170, 3520, 1024, 64) + order(2000, 1, 5170, 5, 6, 47) +
                           order(4433, 1, 500, 2) + order(5000, 1, 18, 0) + order(10001, 2, 401, 16))
        self.assertEqual([(e.time, e.player, e.name) for e in report.events], [
            ('0:00.990', 1, 'Peasant'), ('0:30.000', 2, 'War Camp'), ('1:00.000', 1, 'Farm'),
            ('2:12.990', 1, 'Make Steel Weapons')])  # The last order is after five minutes.
        self.assertEqual(report.players, {1: '가', 2: '나'})
        self.assertEqual((report.map_name, report.duration_ms, report.events[0].supply), ('숲.kfm', 179160, '—'))

    def test_damaged_files_are_refused(self):
        with self.assertRaises(ValueError):
            self.load(b'', lambda data: b'KUFRPL01' + bytes(50))
        with self.assertRaises(ValueError):
            self.load(struct.pack('<5I', 4, 12, 1, 0, 99))
        with self.assertRaises(ValueError):
            self.load(struct.pack('<2I', 4, 10 ** 6))


if __name__ == '__main__':
    unittest.main()
