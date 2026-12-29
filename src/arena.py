"""RTS Arena (rtsarena site) client: error reports and multiplayer replay upload.

Server contract:
  POST /api/reports       JSON, 4 MB, no token needed (20 per hour and address)
  POST /api/kuf/replays   raw replay bytes, X-Arena-Token required
"""
import base64
import gzip
import hashlib
import hmac
import json
import os
import platform
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import native_replay
import replay_toolbar
from diagnostics import game_identity, log_error, record_game_identity
from match_policy import inspect_replay
from replay_store import atomic_json
from updater import VERSION

APP = 'KUFReplayLauncher'
GAME_KEY = 'kuf'
DEFAULT_SITE = 'https://akansas.synology.me'
KINDS = {'error': '실행 오류', 'desync': '게임 중 튕김·싱크 오류', 'join': '방 입장 튕김', 'other': '기타'}
MAX_BODY = 3_900_000          # Server limit: 4 MiB per report
MAX_ATTACHMENT = 1_400_000    # Server limit: 2,000,000 characters per field (base64)
MAX_REPLAY = 32 * 1024 * 1024
MAX_RESPONSE = 1024 * 1024
FINAL = ('created', 'merged', 'duplicate', 'rejected')
RECENT_DAYS = 3
SETTLE_SECONDS = 5
SCAN_SECONDS = 30


class ArenaError(Exception):
    """A sentence that can be shown to the player."""


def site_url(value):
    """Validated https origin; tokens and logs must never travel in plain text."""
    text = str(value or DEFAULT_SITE).strip().rstrip('/')
    try:
        parts = urllib.parse.urlsplit(text)
        valid = (parts.scheme == 'https' and parts.hostname and parts.username is None
                 and not parts.path and not parts.query and not parts.fragment)
        parts.port  # Raises ValueError for an invalid port.
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('RTS Arena 주소는 https://로 시작하는 사이트 주소여야 합니다')
    return text


def upload_token():
    """Baked into the build from the ARENA_UPLOAD_TOKEN secret; absent in source runs."""
    try:
        from arena_secret import ARENA_TOKEN
        return str(ARENA_TOKEN)
    except ImportError:
        return ''


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # A redirect would resend the token to another address.


_opener = urllib.request.build_opener(_NoRedirect)


def _post(url, data, headers, timeout):
    """(HTTP status, JSON object). OSError means that the server was not reached."""
    request = urllib.request.Request(url, data=data, method='POST',
                                     headers={'User-Agent': f'{APP}/{VERSION}', **headers})
    try:
        with _opener.open(request, timeout=timeout) as response:
            status, body = response.status, response.read(MAX_RESPONSE)
    except urllib.error.HTTPError as error:
        with error:
            status, body = error.code, error.read(MAX_RESPONSE)
    try:
        answer = json.loads(body.decode('utf-8'))
    except ValueError:
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


def _site_link(site, value):
    """Link on the site itself, or '' for anything else the response may hold."""
    if not isinstance(value, str) or not value:
        return ''
    link = urllib.parse.urljoin(site + '/', value)
    return link if link.startswith(site + '/') else ''


# ── Error reports ──────────────────────────────────────────────

def mask(text):
    """Remove the Windows account name that paths carry."""
    home = str(Path.home())
    for form in {home, home.replace('\\', '\\\\'), home.replace('\\', '/')}:
        if len(form) > 3:
            text = re.sub(re.escape(form), lambda _: '%USERPROFILE%', text, flags=re.IGNORECASE)
    return re.sub(r'(?i)([a-z]:[\\/]+users[\\/]+)[^\\/"\r\n]+', r'\1***', text)


def _tail(path, limit, encoding='utf-8'):
    with path.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        stream.seek(max(0, size - limit))
        return stream.read(limit).decode(encoding, 'replace')


def _sections(root, game=None):
    root = Path(root)
    errors, inbox = root / 'Errors', root / 'CaptureInbox'
    sources = [('engine.log', root / 'engine.log', 200_000),
               ('launcher-errors.log', errors / 'launcher-errors.log', 100_000),
               ('session-cleanup.log', root / 'session-cleanup.log', 50_000),
               ('game-build.json', errors / 'game-build.json', 10_000)]

    def newest(folder, pattern, count):
        found = []
        for path in folder.glob(pattern):
            try:
                found.append((path.stat().st_mtime, path))
            except OSError:
                pass
        return [path for _, path in sorted(found, reverse=True)[:count]]

    sources += [(p.name, p, 50_000) for p in newest(errors / 'History', '*.log', 2)]
    sources += [(p.name, p, 5_000) for p in newest(inbox, '*.rejected*.json', 5)]
    sections = []
    if game:  # Written by the game itself: which replay was played, and where it stopped.
        try:
            log = replay_toolbar.log_path(game)
            if log.is_file():
                sections.append({'name': '게임 replay.log', 'text': mask(_tail(log, 20_000, 'cp949'))})
        except OSError as error:
            sections.append({'name': '게임 replay.log', 'text': f'읽기 실패: {type(error).__name__}'})
    for name, path, limit in sources:
        try:
            if path.is_file() and not path.is_symlink():
                sections.append({'name': name, 'text': mask(_tail(path, limit))})
        except OSError as error:
            sections.append({'name': name, 'text': f'읽기 실패: {type(error).__name__}'})
    captures = []
    for path in newest(inbox, '*', 30):
        try:
            captures.append(f'{path.stat().st_size:>12,}  {path.name}')
        except OSError:
            pass
    sections.append({'name': '기록 원본 목록', 'text': '\n'.join(captures) or '(없음)'})
    return sections


def replay_match(path):
    path = Path(path)
    return native_replay.inspect(path).match if path.suffix.lower() == native_replay.EXTENSION else inspect_replay(path)


def _attachment(path):
    """(attachment or None, summary text). Matches with a computer are never attached."""
    path = Path(path)
    match = replay_match(path)
    summary = f'{path.name}\n참가자: {", ".join(match.names) or "확인 불가"}'
    if not match.uploadable:
        return None, summary + f'\n첨부하지 않음: {match.reason}'
    if path.stat().st_size > MAX_REPLAY:
        return None, summary + '\n첨부하지 않음: 파일이 너무 큼'
    data, name = path.read_bytes(), path.name
    if len(data) > MAX_ATTACHMENT:
        data, name = gzip.compress(data, 6), name + '.gz'
    if len(data) > MAX_ATTACHMENT:
        return None, summary + f'\n첨부하지 않음: 압축해도 {len(data):,}바이트'
    return {'name': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
            'data': base64.b64encode(data).decode('ascii')}, summary


def _encode(report):
    return json.dumps(report, ensure_ascii=False).encode('utf-8')


def build_report(root, game=None, kind='error', description='', error=None, replay=None):
    if kind not in KINDS:
        raise ValueError('리포트 종류 오류')
    engine = ''
    if game:
        identity = game_identity(game)
        record_game_identity(root, identity)
        engine = f"{identity.get('machine', '?')} {str(identity.get('sha256', '읽기 실패'))[:16]}"
    sections, attachments = _sections(root, game), []
    if replay:
        try:
            attachment, summary = _attachment(replay)
        except OSError as failure:
            attachment, summary = None, f'리플레이 읽기 실패: {type(failure).__name__}'
        sections.insert(0, {'name': '선택한 리플레이', 'text': summary})
        attachments = [attachment] if attachment else []
    report = {'app': APP, 'app_version': VERSION,
              'created': datetime.now().astimezone().isoformat(timespec='seconds'),
              'kind': kind, 'game': GAME_KEY, 'engine_version': engine, 'os': platform.platform(),
              'python': platform.python_version(), 'frozen': bool(getattr(sys, 'frozen', False)),
              'description': description.strip()[:10_000],
              'error': {key: mask(str(value))[:50_000] for key, value in error.items()} if error else None,
              'match': None, 'sections': sections, 'attachments': attachments}
    while len(_encode(report)) > MAX_BODY:
        longest = max(sections, key=lambda section: len(section['text']))
        if len(longest['text']) < 2:
            report['attachments'] = []
            break
        longest['text'] = longest['text'][-(len(longest['text']) // 2):]
    return report


def preview_text(report):
    lines = [f"런처 {report['app_version']} · 게임 빌드 {report['engine_version'] or '-'}",
             f"{report['os']} · {report['created']} · {KINDS[report['kind']]}", '']
    lines += [f"[첨부] {a['name']} ({a['size']:,}바이트)" for a in report['attachments']]
    if report['description']:
        lines += ['[설명]', report['description'], '']
    if report['error']:
        lines += ['[오류]', *report['error'].values(), '']
    for section in report['sections']:
        lines += [f"───── {section['name']} ─────", section['text'], '']
    return '\n'.join(lines)


def save_report(report, root):
    folder = Path(root) / 'Errors' / 'Unsent'
    path = folder / datetime.now().strftime('Report-%Y%m%d-%H%M%S-%f.json')
    atomic_json(path, report)
    return path


def send_report(report, site, timeout=40):
    """{'id', 'share'}; raises ArenaError."""
    site = site_url(site)
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    if token := upload_token():
        headers['X-Arena-Token'] = token
    try:
        status, answer = _post(site + '/api/reports', _encode(report), headers, timeout)
    except OSError as error:
        raise ArenaError(f'RTS Arena에 연결하지 못했습니다: {getattr(error, "reason", error)}') from error
    if status != 200 or answer.get('ok') is not True:
        reasons = {404: '사이트에 에러 리포트 기능이 없습니다.', 413: '리포트가 너무 큽니다.',
                   429: '한 시간에 보낼 수 있는 횟수를 넘었습니다. 잠시 뒤 다시 보내 주세요.'}
        detail = reasons.get(status) or str(answer.get('message') or '')[:300]
        raise ArenaError(f'에러 리포트를 보내지 못했습니다 (HTTP {status}). {detail}'.strip())
    return {'id': str(answer.get('id') or ''), 'share': _site_link(site, answer.get('share'))}


# ── Replay upload ──────────────────────────────────────────────

def recorded_here(path, root):
    """True for a replay that this PC recorded. Imported files are not ours to publish."""
    try:
        key = (Path(root) / 'engine-local.key').read_bytes()
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo('manifest.json')
            if info.file_size > 64 * 1024:
                return False
            manifest = json.loads(archive.read(info))
        unsigned = {k: v for k, v in manifest.items() if k != 'local_signature'}
        expected = hmac.new(key, json.dumps(unsigned, sort_keys=True, separators=(',', ':'),
                                            ensure_ascii=False).encode(), hashlib.sha256).hexdigest()
        return len(key) == 32 and hmac.compare_digest(expected, str(manifest.get('local_signature')))
    except (OSError, ValueError, KeyError, AttributeError, RuntimeError, zipfile.BadZipFile):
        return False


class ReplayUploader:
    """Sends finished human multiplayer replays; every other file stays on this PC."""

    def __init__(self, store, token=upload_token, native=lambda: ()):
        self.store, self.token, self.native = store, token, native  # native() lists .kufrpl files
        self.path = store.root / 'arena-uploads.json'
        self.lock = threading.RLock()     # State shared with the UI thread
        self.scan_lock = threading.Lock()
        self.wake = threading.Event()
        self.verdicts = {}                # name -> ((size, mtime), reason or '')
        self.blocked = ''
        self.message = ''
        self.revision = 0                 # The UI redraws when this changes.
        self.state = {'since': time.time() - RECENT_DAYS * 86400, 'files': {}}
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(saved['files'], dict) and isinstance(saved['since'], (int, float)):
                self.state = {'since': saved['since'],
                              'files': {k: v for k, v in saved['files'].items() if isinstance(v, dict)}}
        except (OSError, ValueError, KeyError, TypeError):
            self._save()

    @property
    def enabled(self):
        return self.store.config.get('arena_upload', True) is True

    def _save(self):
        try:
            atomic_json(self.path, self.state)
        except OSError as error:
            log_error(self.store.root, 'arena-state', error)

    def _changed(self, message):
        with self.lock:
            self.message = message
            self.revision += 1

    def verdict(self, path):
        """Reason why this file may not be sent, or ''."""
        stat = path.stat()
        mark = (stat.st_size, stat.st_mtime_ns)
        known = self.verdicts.get(path.name)
        if known and known[0] == mark:
            return known[1]
        match = replay_match(path)
        if not match.uploadable:
            reason = match.reason
        elif stat.st_size > MAX_REPLAY:
            reason = '파일이 너무 큼'
        elif (path.parent == self.store.replays if path.suffix.lower() == native_replay.EXTENSION else
              not recorded_here(path, self.store.root)):
            reason = '가져온 파일'
        else:
            reason = ''
        self.verdicts[path.name] = (mark, reason)
        return reason

    def status(self, path):
        """(key, label, link) for the list."""
        with self.lock:
            sent = dict(self.state['files'].get(path.name) or {})
        if sent.get('status') == 'rejected':
            return 'rejected', '사이트가 받지 않음', ''
        if sent:
            return 'sent', '전송됨', sent.get('url', '')
        known = self.verdicts.get(path.name)
        if known and known[1]:
            return 'excluded', '전송 안 함', ''
        try:
            old = path.stat().st_mtime < self.state['since']
        except OSError:
            old = True
        if old:
            return 'old', '이전 경기', ''
        return ('waiting', '전송 대기', '') if self.enabled else ('off', '전송 꺼짐', '')

    def counts(self):
        with self.lock:
            return sum(1 for f in self.state['files'].values() if f.get('status') != 'rejected')

    def pending(self, force=()):
        now, found = time.time(), []
        for path in [*self.store.replays.glob('*.kufreplay'), *self.native()]:
            try:
                stat = path.stat()
                if path.name in self.state['files'] and path.name not in force:
                    continue
                if now - stat.st_mtime < SETTLE_SECONDS and path.name not in force:
                    continue
                if stat.st_mtime < self.state['since'] and path.name not in force:
                    continue
                if self.verdict(path) == '':
                    found.append((stat.st_mtime, path))
            except OSError:
                continue
        return [path for _, path in sorted(found)]

    def upload(self, path):
        """One file. OSError means retry later."""
        site = site_url(self.store.config.get('arena_site'))
        data = path.read_bytes()
        status, answer = _post(f'{site}/api/{GAME_KEY}/replays', data, {
            'Content-Type': 'application/octet-stream', 'X-Arena-Token': self.token(),
            'X-Filename': urllib.parse.quote(path.name)}, 90)
        outcome = answer.get('status')
        message = str(answer.get('message') or '')[:300]
        if status == 401:
            self.blocked = '사이트가 업로드 토큰을 거부했습니다. 런처를 업데이트해 주세요.'
        elif status == 404:
            self.blocked = '사이트가 아직 킹덤언더파이어 리플레이를 받지 않습니다.'
        if status not in (200, 201, 422) or outcome not in FINAL:
            return {'status': 'error', 'message': self.blocked or message or f'HTTP {status}'}
        record = {'status': outcome, 'message': message, 'url': _site_link(site, answer.get('url')),
                  'sha256': hashlib.sha256(data).hexdigest(), 'at': int(time.time())}
        with self.lock:
            self.state['files'][path.name] = record
            self._save()
        return record

    def run_once(self, force=()):
        """Send every waiting file, or only the named ones. [(name, result)]"""
        if not force and (not self.enabled or self.blocked):
            return []
        if not self.token():
            self.blocked = '이 빌드에는 업로드 토큰이 없어 리플레이를 보낼 수 없습니다.'
            self._changed(self.blocked)
            return []
        results = []
        with self.scan_lock:
            if force:
                self.blocked = ''
            for path in self.pending(force):
                if force and path.name not in force:
                    continue
                try:
                    result = self.upload(path)
                except (OSError, ValueError) as error:
                    log_error(self.store.root, 'arena-upload', error)
                    self._changed('RTS Arena에 연결하지 못했습니다. 잠시 뒤 다시 시도합니다.')
                    break
                results.append((path.name, result))
                if result['status'] == 'error':
                    log_error(self.store.root, 'arena-upload', f"{path.name}: {result['message']}")
                    self._changed(result['message'])
                    break
                self._changed(f"마지막 전송 결과: {result['message'] or '받았습니다.'}")
        return results

    def start(self):
        threading.Thread(target=self._loop, name='arena-upload', daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.run_once()
            except Exception as error:  # An upload problem must never stop later uploads.
                log_error(self.store.root, 'arena-upload', repr(error))
            self.wake.wait(SCAN_SECONDS)
            self.wake.clear()
