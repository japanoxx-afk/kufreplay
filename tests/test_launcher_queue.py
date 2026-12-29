import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from launcher import Launcher


class LauncherQueueTests(unittest.TestCase):
    def test_busy_background_does_not_block_or_duplicate_user_launch(self):
        app = Launcher.__new__(Launcher)
        app.busy = True
        app.work_key = 'collect'
        app.pending = []
        app.status = SimpleNamespace(set=lambda value: None)
        app.work(lambda: None, lambda result: None, key='collect', background=True)
        launch = lambda: 123
        app.work(launch, lambda result: None, key='launch')
        app.work(launch, lambda result: None, key='launch')
        self.assertEqual(len(app.pending), 1)
        self.assertIs(app.pending[0][0], launch)

    def test_completion_starts_queued_operation(self):
        app = Launcher.__new__(Launcher)
        app.busy = True
        app.work_key = 'collect'
        app.events = queue.Queue()
        app.status = SimpleNamespace(set=lambda value: None)
        app.root = SimpleNamespace(after=lambda *args: None)
        app.store = SimpleNamespace(replays=Path('fixture'))
        ran = threading.Event()
        app.pending = [(lambda: (ran.set(), 456)[1], lambda result: None, 'launch')]
        completed = []
        app.events.put((completed.append, 'saved', None))
        app.poll()
        self.assertTrue(ran.wait(2))
        self.assertEqual(completed, ['saved'])
        self.assertEqual(app.work_key, 'launch')
        self.assertEqual(app.events.get(timeout=2)[1], 456)

    def follow(self, whole, log, *, known=None, learned=False, closed=True):
        """What happens after the game wrote log: (views played, status texts, blocked files, logged errors)."""
        app, played, shown, blocked, errors = Launcher.__new__(Launcher), [], [], [], []
        app.follow, app.store = object(), SimpleNamespace(root=Path('.'))
        app.status = SimpleNamespace(set=shown.append)
        app.root = SimpleNamespace(after=lambda delay, call: call())
        app.refresh = lambda: None
        app.play_native = lambda path, game, whole: played.append(whole)
        running, now = iter([True, True, False]), time.time()
        with patch('launcher.replay_toolbar.log_since', side_effect=[b'', b'Playback started', b'Playback stopped: x', log]), \
                patch('launcher.observer_view.known_shift', return_value=known), \
                patch('launcher.observer_view.learn', return_value=learned), \
                patch('launcher.observer_view.block', side_effect=lambda path, root: blocked.append(path.name)), \
                patch('launcher.log_error', side_effect=lambda root, kind, text: errors.append(text)), \
                patch('launcher.self_update.close_playback', return_value=closed) as close, \
                patch('launcher.self_update.game_running', side_effect=lambda: next(running)):
            app.follow_playback(app.follow, Path('a'), 'game', whole, 0, now, now + 60)
            app.follow_playback(object(), Path('a'), 'game', whole, 0, now, now + 60)
        for call in close.call_args_list:
            self.assertEqual(call.args, (now,))
        return played, shown, blocked, errors, close.call_count

    STOP = 'Playback stopped: after batch 1 expected tick={0} seed=5 rng=12 checksum=9 actual tick={0} seed=5 rng=15 checksum=9\r\n'

    def test_added_spectator_is_corrected_and_played_again(self):
        for closed in (True, False):
            played, shown, blocked, errors, _ = self.follow('added', self.STOP.format(20).encode(), learned=True, closed=closed)
            self.assertEqual((played, len(shown), blocked), (['added'], 1, []))
            self.assertIn('expected tick=20', errors[0])

    def test_early_stop_falls_back_to_the_recorded_view(self):
        for whole, known in (('added', 4), ('added', None), ('spectated', None)):
            played, _, blocked, _, closes = self.follow(whole, self.STOP.format(20).encode(), known=known)
            self.assertEqual((played, blocked, closes), ([''], ['a'], 1))

    def test_late_stop_or_recorded_view_never_closes_the_game(self):
        for whole, tick in (('spectated', 5000), ('added', 5000), ('', 20)):
            played, shown, blocked, errors, closes = self.follow(whole, self.STOP.format(tick).encode())
            self.assertEqual((played, len(shown), blocked, len(errors), closes), ([], 1, [], 1, 0))

    def test_finished_playback_is_left_alone(self):
        self.assertEqual(self.follow('added', b'Playback finished: final state matched\r\n'), ([], [], [], [], 0))

    def test_play_shows_the_whole_map_whenever_possible(self):
        app, played = Launcher.__new__(Launcher), []
        app.actions = {'play': ({'state': 'normal'}, 0)}
        app.game_path = SimpleNamespace(get=lambda: 'game')
        app.play_native = lambda path, game, whole='': played.append(whole)
        for view in ('spectated', 'added', 'recorded', ''):  # The last one: single player, computers or no free slot.
            app.current = lambda: {'path': 'a', 'native': True, 'view': view}
            app.play()
            app.play_recorded()
        self.assertEqual(played, ['spectated', '', 'added', '', '', ''])
