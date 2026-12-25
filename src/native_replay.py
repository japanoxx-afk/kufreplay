"""The replay feature built into the 64-bit Steam game.

The game writes and plays .kufrpl files itself when kufmain.ini has
[application] replay=1, so no code is injected into it.
"""
import os
import re
import shutil
import struct
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from diagnostics import log_error
from match_policy import COMPUTER, EMPTY, LOCAL_HUMAN, OBSERVER_RACE, REMOTE_HUMAN, Match, player_name
from steam_launch import APP_ID

MAGIC = b'KUFRPL01'
EXTENSION = '.kufrpl'
MAX_INI = 1024 * 1024
MAX_FILES = 2000
MAX_REPLAY = 128 * 1024 * 1024
HEADER = 93                      # Magic, format version, build and app version
START_SIZE = 1694
# Offsets inside the start record
MAP_NAME, INTERVAL, SLOTS, NAMES = 544, 812, 839, 1122
SLOT = struct.Struct('<2IHi')    # controller, race, ready, descriptor
SKIPPED_KEEP = 20
SETTLE_SECONDS = 5
STAMP = re.compile(r'(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)')
_SECTION = re.compile(rb'^[ \t]*\[([^\]\r\n]*)\]', re.MULTILINE)
_REPLAY = re.compile(rb'^([ \t]*replay[ \t]*=[ \t]*)([^\r\n;]*)', re.MULTILINE | re.IGNORECASE)


@dataclass(frozen=True)
class NativeReplay:
    match: Match
    map_name: str = ''
    start: float = 0
    ticks: int = 0
    interval: int = 0  # Milliseconds per tick


def inspect(path):
    """Decode who played from the start and end records of format 2.

    [u32 kind, u32 size, data] records follow the header: 1 start, 2 map, 3/4/5
    command batches, 6 end. Anything unexpected gives an unknown match, which is
    kept and never sent.
    """
    unknown = NativeReplay(Match('unknown'))
    try:
        with Path(path).open('rb') as stream:
            head = stream.read(HEADER + 8 + START_SIZE)
            stream.seek(-32, os.SEEK_END)
            tail = stream.read(32)
        if (len(head) != HEADER + 8 + START_SIZE or not head.startswith(MAGIC) or
                struct.unpack_from('<I', head, 8)[0] != 2 or
                struct.unpack_from('<2I', head, HEADER) != (1, START_SIZE) or
                struct.unpack_from('<2I', tail) != (6, 24)):
            return unknown
        start = head[HEADER + 8:HEADER + 8 + START_SIZE]
        network, _, last = struct.unpack_from('<I2H', start, 24)
        interval = struct.unpack_from('<I', start, INTERVAL)[0]
        if network not in (0, 1) or not 1 <= last <= 9 or not 1 <= interval <= 1000:
            return unknown
        humans = computers = unclear = 0
        names, slots = [], []
        for slot in range(8):
            controller, race, _, _ = SLOT.unpack_from(start, SLOTS + slot * SLOT.size)
            name = player_name(start[NAMES + slot * 64:NAMES + (slot + 1) * 64], slot)
            # Multiplayer leaves unused slots as a remote human called "PlayerN";
            # the participant count includes one such slot.
            if network and controller == REMOTE_HUMAN and not name and slot >= last - 1:
                continue
            if not network and slot >= last - 1:
                continue
            slots.append((controller, race))
            if race == OBSERVER_RACE or controller == EMPTY:
                continue
            if controller == COMPUTER:
                computers += 1
            elif controller in (LOCAL_HUMAN, REMOTE_HUMAN) and name and name not in names:
                humans += 1
                names.append(name)
            else:
                unclear += 1
        kind = 'computer' if computers else 'single' if not network else 'unknown' if unclear else 'humans'
        return NativeReplay(Match(kind, humans, computers, tuple(names), tuple(slots)),
                            start[MAP_NAME:MAP_NAME + 256].split(b'\0', 1)[0].decode('cp949', 'replace'),
                            struct.unpack_from('<Q', start, 16)[0], struct.unpack_from('<I', tail, 8)[0], interval)
    except (OSError, struct.error):
        return unknown


@dataclass(frozen=True)
class Commands:
    """The parts of a replay that build_order.decode_build_order reads."""
    initial: bytes
    frames: tuple
    final: tuple
    map_name: str
    player_names: tuple


def commands(path, limit_ms):
    """(Commands, milliseconds per tick) for the opening of a match.

    A command record holds [u32 tick, u32 sender, u32 size, command]; the command
    has the layout and numbers of the 32-bit game.
    """
    path = Path(path)
    replay = inspect(path)
    if replay.match.kind == 'unknown' and not replay.interval:
        raise ValueError('이 리플레이 형식은 빌드오더 분석을 지원하지 않습니다.')
    if path.stat().st_size > MAX_REPLAY:
        raise ValueError('리플레이 파일이 너무 커서 빌드오더를 분석할 수 없습니다.')
    data = path.read_bytes()
    frames, offset, ended = [], HEADER, False
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        offset += 8
        if offset + size > len(data):
            break
        if kind == 6:
            ended = True
            break
        if kind == 4 and size >= 12:
            tick, _, length = struct.unpack_from('<3I', data, offset)
            if length != size - 12:
                raise ValueError('리플레이 명령 기록이 손상되었습니다.')
            if tick * replay.interval > limit_ms:
                ended = True
                break
            frames.append(((tick,), ((tick, 0, 0, data[offset + 12:offset + size]),), None))
        offset += size
    if not ended:
        raise ValueError('리플레이 명령 기록이 손상되었습니다.')
    start = data[HEADER + 8:HEADER + 8 + START_SIZE]
    names = tuple(player_name(start[NAMES + slot * 64:NAMES + (slot + 1) * 64], slot) for slot in range(8))
    return Commands(bytes(4), tuple(frames), (replay.ticks,), replay.map_name, names), replay.interval


def set_aside(game, root, since, extra=None):
    """Move new matches with a computer out of the game's replay list. Returns the count."""
    moved, folder = 0, Path(root) / 'Skipped'
    for path, _ in listing(game, extra):
        try:
            modified = path.stat().st_mtime
            if modified < since or time.time() - modified < SETTLE_SECONDS:
                continue
            match = inspect(path).match
            if not match.excluded:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / path.name
            if target.exists():
                target = folder / f'{path.stem}_{uuid.uuid4().hex[:8]}{EXTENSION}'
            shutil.move(path, target)
            moved += 1
            log_error(root, 'match-skipped', f'{path.name}: {match.reason} slots={match.slots}')
        except OSError as error:
            log_error(root, 'match-skip', error)
    if moved:
        kept = sorted(folder.glob('*' + EXTENSION), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in kept[SKIPPED_KEEP:]:
            old.unlink(missing_ok=True)
    return moved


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


def listing(game, extra=None, imports=None):
    """Newest first: [(path, info)]. imports is the launcher's own folder, where people put files from others."""
    items, own = {}, set()
    for folder in [*folders(game, extra), *([Path(imports)] if imports else [])]:
        imported = imports is not None and folder == Path(imports)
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
            if imported and (path.name, stat.st_size) in own:
                continue  # A copy of a match that the game's folder already has.
            own.add((path.name, stat.st_size))
            when = datetime.fromtimestamp(stat.st_mtime)
            if stamp := STAMP.search(path.name):
                try:
                    when = datetime.strptime(stamp[1], '%Y-%m-%d_%H-%M-%S')
                except ValueError:
                    pass
            items[path] = {'when': when, 'size': stat.st_size, 'multiplayer': '_multi_p' in path.name.lower(),
                           'imported': imported}
    return sorted(items.items(), key=lambda item: item[1]['when'], reverse=True)


def import_file(source, folder):
    """Copy a replay from somebody else into the launcher's folder."""
    source, folder = Path(source), Path(folder)
    if source.stat().st_size > MAX_REPLAY:
        raise ValueError('리플레이 파일이 너무 큽니다')
    with source.open('rb') as stream:
        if stream.read(len(MAGIC)) != MAGIC:
            raise ValueError('킹덤언더파이어 공식 리플레이 파일이 아닙니다')
    target = folder / source.name
    if target.exists():
        if target.samefile(source) or target.read_bytes() == source.read_bytes():
            return target
        target = folder / f'{source.stem}_{uuid.uuid4().hex[:8]}{EXTENSION}'
    temporary = folder / f'{uuid.uuid4().hex}.partial'
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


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
