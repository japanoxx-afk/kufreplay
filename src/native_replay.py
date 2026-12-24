"""The replay feature built into the 64-bit Steam game.

The game writes and plays .kufrpl files itself when kufmain.ini has
[application] replay=1, so no code is injected into it.
"""
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from steam_launch import APP_ID

MAGIC = b'KUFRPL01'
EXTENSION = '.kufrpl'
MAX_INI = 1024 * 1024
MAX_FILES = 2000
STAMP = re.compile(r'(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)')
_SECTION = re.compile(rb'^[ \t]*\[([^\]\r\n]*)\]', re.MULTILINE)
_REPLAY = re.compile(rb'^([ \t]*replay[ \t]*=[ \t]*)([^\r\n;]*)', re.MULTILINE | re.IGNORECASE)


def ini_path(game):
    return Path(game).parent / 'res' / 'kufmain.ini'


def _application(data):
    """(start, end) of the [application] body, or None."""
    sections = list(_SECTION.finditer(data))
    for index, section in enumerate(sections):
        if section[1].strip().lower() == b'application':
            end = sections[index + 1].start() if index + 1 < len(sections) else len(data)
            return section.end(), end
    return None


def _read(game):
    path = ini_path(game)
    if path.stat().st_size > MAX_INI:
        raise ValueError('kufmain.ini 파일이 너무 큽니다')
    return path.read_bytes()


def enabled(game):
    try:
        data = _read(game)
    except (OSError, ValueError):
        return False
    body = _application(data)
    found = _REPLAY.search(data, *body) if body else None
    return bool(found) and found[2].strip() == b'1'


def set_enabled(game, on, backup_dir=None):
    """Change only the replay value; every other byte of the file is preserved."""
    path, data = ini_path(game), _read(game)
    value = b'1' if on else b'0'
    body = _application(data)
    newline = b'\r\n' if b'\r\n' in data or not data else b'\n'
    if body is None:
        gap = b'' if not data or data.endswith(b'\n') else newline
        changed = data + gap + b'[application]' + newline + b'replay = ' + value + newline
    elif found := _REPLAY.search(data, *body):
        changed = data[:found.start(2)] + value + data[found.end(2):]
    else:
        changed = data[:body[0]] + newline + b'replay = ' + value + data[body[0]:]
    if changed == data:
        return False
    if backup_dir is not None:
        backup = Path(backup_dir) / 'kufmain.ini.original'
        if not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(data)
    temporary = path.with_name(path.name + '.kufreplay-tmp')
    try:
        temporary.write_bytes(changed)
        os.replace(temporary, path)
    except PermissionError as error:
        raise ValueError('게임 설정 파일(res\\kufmain.ini)을 바꿀 권한이 없습니다. 게임을 닫고 다시 시도해 주세요.') from error
    finally:
        temporary.unlink(missing_ok=True)
    return True


def folders(game, extra=None):
    """Existing folders where the game may keep its replays."""
    game_dir = Path(game).parent
    home = Path.home()
    bases = [game_dir]
    for root in (os.environ.get('LOCALAPPDATA'), os.environ.get('APPDATA'), home / 'Documents',
                 home / 'OneDrive' / 'Documents', home / 'Saved Games'):
        if root:
            bases += [Path(root) / name for name in
                      ('KingdomUnderFire', 'Kingdom Under Fire', 'Kingdom Under Fire War of Heroes', 'KUF')]
    candidates = [Path(extra)] if extra else []
    candidates += [base / 'Replay' for base in bases]
    found = []
    for folder in candidates:
        try:
            if folder.is_dir() and folder.resolve() not in found:
                found.append(folder.resolve())
        except OSError:
            continue
    return found


def listing(game, extra=None):
    """Newest first: [(path, info)]. Who played is not decoded, so none of these is ever sent."""
    items = {}
    for folder in folders(game, extra):
        for path in folder.rglob('*' + EXTENSION):
            if len(items) >= MAX_FILES:
                break
            try:
                with path.open('rb') as stream:
                    if stream.read(len(MAGIC)) != MAGIC:
                        continue
                stat = path.stat()
            except OSError:
                continue
            when = datetime.fromtimestamp(stat.st_mtime)
            if stamp := STAMP.search(path.name):
                try:
                    when = datetime.strptime(stamp[1], '%Y-%m-%d_%H-%M-%S')
                except ValueError:
                    pass
            items[path] = {'when': when, 'size': stat.st_size, 'multiplayer': '_multi_p' in path.name.lower()}
    return sorted(items.items(), key=lambda item: item[1]['when'], reverse=True)


def steam_executable():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
            path = Path(winreg.QueryValueEx(key, 'SteamExe')[0])
    except (ImportError, OSError) as error:
        raise ValueError('Steam 설치 위치를 찾지 못했습니다. Steam을 한 번 실행한 뒤 다시 시도해 주세요.') from error
    if not path.is_file():
        raise ValueError('Steam 실행 파일을 찾지 못했습니다')
    return path


def play(path):
    """Ask Steam to start the game with its own -replay option."""
    path = Path(path)
    with path.open('rb') as stream:
        if stream.read(len(MAGIC)) != MAGIC:
            raise ValueError('킹덤언더파이어 공식 리플레이 파일이 아닙니다')
    subprocess.Popen([str(steam_executable()), '-applaunch', str(APP_ID), '-replay', str(path)], close_fds=True)
