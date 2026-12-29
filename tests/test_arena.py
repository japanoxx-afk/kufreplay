import base64
import gzip
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import arena
import replay_toolbar
from engine import _key, _signature
from replay_store import Store
from test_match_policy import capture
from test_native_replay import official

HUMANS = capture([(1, 1000), (3, 2000)], ['가', '나'])
COMPUTER = capture([(1, 1000), (3, 2000), (2, 1000)], ['가', '나'])


def replay(store, name, raw=HUMANS, signed=True, age=60):
    manifest = {'map_id': '지도.kfm'}
    if signed:
        manifest['local_signature'] = _signature(_key(store.root, create=True), manifest)
    path = store.replays / name
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
        archive.writestr('commands.bin', raw)
    os.utime(path, (time.time() - age,) * 2)
    return path


class Fake:
    """Records requests and answers with a canned reply."""
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, data, headers, timeout):
        self.calls.append((url, data, headers))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


CREATED = (200, {'ok': True, 'status': 'created', 'message': '등록', 'url': '/m/1'})


class UploadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(folder.name)

    def uploader(self, token='t0ken'):
        return arena.ReplayUploader(self.store, token=lambda: token)

    def test_only_own_finished_human_matches_are_sent(self):
        good = replay(self.store, 'good.kufreplay')
        replay(self.store, 'computer.kufreplay', COMPUTER)
        replay(self.store, 'single.kufreplay', capture([], mode=0, bootstrap=False))
        replay(self.store, 'unknown.kufreplay', capture([], bootstrap=False))
        replay(self.store, 'imported.kufreplay', signed=False)
        replay(self.store, 'old.kufreplay', age=10 * 86400)
        replay(self.store, 'writing.kufreplay', age=0)
        uploader, fake = self.uploader(), Fake(CREATED)
        with patch('arena._post', fake):
            self.assertEqual([name for name, _ in uploader.run_once()], ['good.kufreplay'])
            self.assertEqual(uploader.run_once(), [])
            self.assertEqual(self.uploader().run_once(), [])  # Remembered after a restart.
        url, data, headers = fake.calls[0]
        self.assertEqual(url, 'https://akansas.synology.me/api/kuf/replays')
        self.assertEqual(data, good.read_bytes())
        self.assertEqual(headers['X-Arena-Token'], 't0ken')
        self.assertEqual(uploader.status(good), ('sent', '전송됨', 'https://akansas.synology.me/m/1'))
        self.assertEqual(uploader.status(self.store.replays / 'computer.kufreplay')[0], 'excluded')

    def test_official_replays_follow_the_same_rule(self):
        folder = self.store.root / 'records'
        folder.mkdir()
        for name, other in (('people.kufrpl', 3), ('ai.kufrpl', 2)):
            (folder / name).write_bytes(official([(1, 1000), (other, 2000)], ['seo', '상대']))
            os.utime(folder / name, (time.time() - 60,) * 2)
        uploader = arena.ReplayUploader(self.store, token=lambda: 't', native=lambda: list(folder.iterdir()))
        with patch('arena._post', Fake(CREATED)):
            self.assertEqual([name for name, _ in uploader.run_once()], ['people.kufrpl'])

    def test_manual_send_still_refuses_computer_matches(self):
        replay(self.store, 'computer.kufreplay', COMPUTER)
        old = replay(self.store, 'old.kufreplay', age=10 * 86400)
        self.store.config['arena_upload'] = False
        fake = Fake(CREATED)
        with patch('arena._post', fake):
            uploader = self.uploader()
            self.assertEqual(uploader.run_once(), [])
            self.assertEqual(uploader.run_once({'computer.kufreplay'}), [])
            self.assertEqual(len(uploader.run_once({old.name})), 1)
        self.assertEqual(len(fake.calls), 1)

    def test_connection_failure_is_retried_and_rejection_is_final(self):
        path = replay(self.store, 'a.kufreplay')
        fake = Fake(OSError('down'), (502, {}), (422, {'ok': False, 'status': 'rejected', 'message': '너무 짧음'}))
        uploader = self.uploader()
        with patch('arena._post', fake):
            self.assertEqual(uploader.run_once(), [])
            self.assertEqual(uploader.run_once()[0][1]['status'], 'error')
            self.assertEqual(uploader.status(path)[0], 'waiting')
            self.assertEqual(uploader.run_once()[0][1]['status'], 'rejected')
            self.assertEqual(uploader.run_once(), [])
        self.assertEqual(uploader.status(path)[0], 'rejected')

    def test_bad_token_stops_until_restart(self):
        replay(self.store, 'a.kufreplay')
        replay(self.store, 'b.kufreplay')
        fake, uploader = Fake((401, {'message': 'token'})), self.uploader()
        with patch('arena._post', fake):
            uploader.run_once()
            uploader.run_once()
        self.assertEqual(len(fake.calls), 1)
        self.assertIn('토큰', uploader.blocked)

    def test_build_without_token_sends_nothing(self):
        replay(self.store, 'a.kufreplay')
        fake, uploader = Fake(CREATED), self.uploader(token='')
        with patch('arena._post', fake):
            uploader.run_once()
        self.assertEqual(fake.calls, [])
        self.assertTrue(uploader.blocked)


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(folder.name)
        self.root = self.store.root

    def test_report_has_logs_but_no_key_or_account_name(self):
        (self.root / 'engine.log').write_text('MS01 C:\\Users\\hong\\AppData game', encoding='utf-8')
        (self.root / 'engine-local.key').write_bytes(b'S' * 32)
        report = arena.build_report(self.root, description=' 튕김 ', error={'title': 'GB02', 'message': 'C:/Users/hong/x'})
        text = json.dumps(report, ensure_ascii=False)
        self.assertIn('MS01', text)
        self.assertNotIn('hong', text)
        self.assertNotIn('SSSS', text)
        self.assertEqual(report['description'], '튕김')
        for key in ('app', 'app_version', 'created'):
            self.assertTrue(report[key])
        self.assertIn('MS01', arena.preview_text(report))

    def test_report_has_the_playback_log_of_the_game(self):
        game = self.root / 'game' / 'KingdomUnderFire.exe'
        log = replay_toolbar.log_path(game)
        log.parent.mkdir(parents=True)
        self.assertNotIn('게임 replay.log', [s['name'] for s in arena.build_report(self.root, game=game)['sections']])
        log.write_bytes('Replay loaded: C:\\Users\\hong\\가.kufrpl\r\nPlayback stopped: after batch 1'.encode('cp949'))
        text = next(s['text'] for s in arena.build_report(self.root, game=game)['sections'] if s['name'] == '게임 replay.log')
        self.assertIn('가.kufrpl', text)
        self.assertIn('Playback stopped', text)
        self.assertNotIn('hong', text)

    def test_attachment_follows_the_computer_rule(self):
        report = arena.build_report(self.root, replay=replay(self.store, 'a.kufreplay', COMPUTER))
        self.assertEqual(report['attachments'], [])
        self.assertIn('컴퓨터', report['sections'][0]['text'])
        path = replay(self.store, 'b.kufreplay')
        attached = arena.build_report(self.root, replay=path)['attachments'][0]
        self.assertEqual(base64.b64decode(attached['data']), path.read_bytes())

    def test_large_replay_is_compressed_or_left_out(self):
        path = replay(self.store, 'a.kufreplay', HUMANS + bytes(3_000_000))
        attached = arena.build_report(self.root, replay=path)['attachments'][0]
        self.assertTrue(attached['name'].endswith('.gz'))
        self.assertEqual(gzip.decompress(base64.b64decode(attached['data'])), path.read_bytes())
        path = replay(self.store, 'b.kufreplay', HUMANS + os.urandom(3_000_000))
        self.assertEqual(arena.build_report(self.root, replay=path)['attachments'], [])

    def test_report_fits_the_server_limit(self):
        (self.root / 'engine.log').write_text('가' * 100_000, encoding='utf-8')
        with patch('arena.MAX_BODY', 50_000):
            report = arena.build_report(self.root)
        self.assertLessEqual(len(arena._encode(report)), 50_000)
        self.assertIn('가', arena.preview_text(report))

    def test_answers(self):
        report = arena.build_report(self.root)
        with patch('arena._post', Fake((200, {'ok': True, 'id': 'R1', 'share': '/r/R1/k'}))):
            self.assertEqual(arena.send_report(report, None),
                             {'id': 'R1', 'share': 'https://akansas.synology.me/r/R1/k'})
        with patch('arena._post', Fake((200, {'ok': True, 'id': 'R1', 'share': 'https://evil.example/'}))):
            self.assertEqual(arena.send_report(report, None)['share'], '')
        for answer in ((429, {}), (500, {}), (200, {}), OSError('down')):
            with patch('arena._post', Fake(answer)), self.assertRaises(arena.ArenaError):
                arena.send_report(report, None)
        self.assertEqual(json.loads(arena.save_report(report, self.root).read_text(encoding='utf-8')), report)

    def test_site_must_be_a_plain_https_origin(self):
        self.assertEqual(arena.site_url('https://example.com:8443/'), 'https://example.com:8443')
        for bad in ('http://example.com', 'https://a@example.com', 'https://example.com/x', 'https://', 'file:///c'):
            with self.assertRaises(ValueError):
                arena.site_url(bad)


class RedirectTests(unittest.TestCase):
    def test_token_is_not_resent_to_a_redirect_target(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(302)
                self.send_header('Location', '/elsewhere')
                self.send_header('Content-Length', '0')
                self.end_headers()
            do_GET = lambda self: seen.append(self.path)
            log_message = lambda *args: None

        server = HTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.handle_request, daemon=True).start()
        with patch.dict(os.environ, {'no_proxy': '*'}):
            status, answer = arena._post(f'http://127.0.0.1:{server.server_port}/a', b'x', {'X-Arena-Token': 's'}, 5)
        self.assertEqual((status, answer, seen), (302, {}, ['/a']))


if __name__ == '__main__':
    unittest.main()
