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

    def test_added_spectator_is_corrected_and_played_again(self):
        app, turn, played, shown = Launcher.__new__(Launcher), object(), [], []
        app.follow, app.store = turn, SimpleNamespace(root=Path('.'))
        app.status = SimpleNamespace(set=shown.append)
        app.root = SimpleNamespace(after=lambda delay, call: call())
        app.play_native = lambda path, game, whole: played.append((path, whole))
        running = iter([True, True, False])
        with patch('launcher.replay_toolbar.log_since', side_effect=[b'', b'Playback started', b'Playback stopped: x']), \
                patch('launcher.observer_view.known_shift', return_value=None), \
                patch('launcher.observer_view.learn', return_value=True), \
                patch('launcher.self_update.game_running', side_effect=lambda: next(running)):
            app.follow_added(turn, 'a', 'game', 0, time.time() + 60)
        self.assertEqual(played, [('a', 'added')])
        with patch('launcher.replay_toolbar.log_since', return_value=b'Playback stopped: x'), \
                patch('launcher.observer_view.known_shift', return_value=3):
            app.follow_added(turn, 'a', 'game', 0, time.time() + 60)
            app.follow_added(object(), 'a', 'game', 0, time.time() + 60)
        self.assertEqual((len(played), len(shown)), (1, 2))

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
