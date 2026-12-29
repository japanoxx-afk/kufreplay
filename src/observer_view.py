"""Play an official multiplayer replay from a spectator's place.

The start record of a .kufrpl names the slot whose view the game shows. The
recordings of different people in one match differ only in that slot, a host
flag and the start time (and the final state if one of them stayed longer), so
a copy can be shown from any participant's place. The original is never changed.

A match without a spectator gets one in the next free slot:
- The game waits for every participant's turn message in every batch, so the
  added spectator repeats the ones of a player, as real spectators do.
- Setting up the map makes a few more random calls. The game reseeds afterwards,
  so the match itself stays the same, but the call count, and the checksum that
  includes it, stay higher by a constant: 3 if the spectator gets one of the
  map's start positions, 0 if the players have taken them all (measured in both
  cases). If the first check fails anyway, the constant is read from the game's
  log, and only accepted if the seed is equal and nothing else in the checksum
  changed.
- The state hashes that participants sent each other no longer match because of
  that count, and the game would wait forever. They are left out. The recorder's
  own checks stay in the file, so the game still compares every later seed and
  checksum with the original match.

Recordings of one match end when their recorder leaves. The copy ends in the
batch in which the last opponent leaves, as the recording of that opponent does:
the short rest is only the winner or the spectators leaving.
"""
import json
import os
import re
import struct
import uuid
from pathlib import Path

from match_policy import OBSERVER_RACE, REMOTE_HUMAN, player_name
from native_replay import HEADER, MAX_REPLAY, NAMES, SLOT, SLOTS, START_SIZE, inspect
from replay_store import atomic_json
from updater import VERSION

COUNT, VIEW, HOST = 30, 800, 824     # Offsets inside the start record
START_COMMAND, START_COMMAND_SIZE = 1007, 108
RACES = 20                           # Of 11 slots, inside the start command record
TURN, LOADED = 98, 1005            # Messages that the game waits for from every participant
LEAVE, LEFT = 100, 800               # Message and its value when a participant leaves
PEER_CHECKS = (1004, 1009)           # State hashes and details that participants compare
CHECKS = (3, 5, 6)                   # Records: [u32 tick, u32 seed, u32 random calls, u32 checksum]
MAX_SHIFT = 4096
START_CALLS = 3                      # Random calls for a participant with a start position
MAP_NAME = 544
KEEP = 5
BLOCKED = 'blocked'
_STATE = r'tick=(\d+) seed=(-?\d+) rng=(-?\d+) checksum=(-?\d+)'  # The game prints signed numbers.
_STOPPED = re.compile(r'Playback stopped: .*?expected ' + _STATE + ' actual ' + _STATE)

RECORDED, SPECTATED, ADDED = 'recorded', 'spectated', 'added'


def _slots(start):
    return [(*SLOT.unpack_from(start, SLOTS + slot * SLOT.size)[:2],
             player_name(start[NAMES + slot * 64:NAMES + (slot + 1) * 64], slot)) for slot in range(8)]


def _plan(start):
    """(kind, slot) for the whole map, or ('', None)."""
    if struct.unpack_from('<I', start, 24)[0] != 1:
        return '', None
    slots = _slots(start)
    view, count = struct.unpack_from('<I', start, VIEW)[0], struct.unpack_from('<H', start, COUNT)[0]
    if view >= 8:
        return '', None
    if slots[view][1] == OBSERVER_RACE:
        return RECORDED, view
    for slot, (controller, race, name) in enumerate(slots):
        if controller == REMOTE_HUMAN and race == OBSERVER_RACE and name:
            return SPECTATED, slot
    free = count - 1  # The count includes the first unused slot.
    if 2 <= free < 8 and slots[free][0] == REMOTE_HUMAN and not slots[free][2]:
        return ADDED, free
    return '', None


def usual_shift(start):
    """Extra random calls that an added spectator causes, from the start positions in the map's name: (2)Name.kfm."""
    positions = re.match(rb'\((\d+)\)', start[MAP_NAME:MAP_NAME + 256])
    players = struct.unpack_from('<H', start, COUNT)[0] - 1
    return 0 if positions and int(positions[1]) <= players else START_CALLS


def _start(path):
    with Path(path).open('rb') as stream:
        stream.seek(HEADER + 8)
        return stream.read(START_SIZE)


def available(path):
    """How the whole map can be shown: recorded, spectated, added or ''."""
    if inspect(path).match.kind != 'humans':
        return ''
    return _plan(_start(path))[0]


def _start_command(data):
    offset = HEADER
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        offset += 8
        if kind == 4 and size == START_COMMAND_SIZE and struct.unpack_from('<H', data, offset + 12)[0] == START_COMMAND:
            return offset
        offset += size
    raise ValueError('리플레이의 시작 명령을 찾지 못해 전체 맵으로 재생할 수 없습니다.')


def _shift_checks(data, shift):
    offset = HEADER
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        offset += 8
        if kind in CHECKS and size >= 16 and offset + 16 <= len(data):
            tick, _, calls, checksum = struct.unpack_from('<4I', data, offset)
            if calls:  # Zero before the map exists.
                struct.pack_into('<2I', data, offset + 8, (calls + shift) & 0xffffffff, (checksum + shift) & 0xffffffff)
        offset += size


def _until_decided(data):
    """End the replay with the batch after which at most one player is left."""
    base = HEADER + 8
    playing = {slot for slot, (controller, race, name) in enumerate(_slots(data[base:base + START_SIZE]))
               if controller == REMOTE_HUMAN and race != OBSERVER_RACE and name}
    offset, batches, commands = HEADER, 0, 0
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        body = offset + 8
        offset = body + size
        if offset > len(data):
            break
        if kind == 4:
            commands += 1
            if size == 24:
                sender, op, value = (struct.unpack_from(form, data, body + at)[0]
                                     for form, at in (('<I', 4), ('<H', 12), ('<H', 16)))
                if op == LEAVE and value == LEFT:
                    playing.discard(sender)
        elif kind == 5:
            batches += 1
            if len(playing) <= 1 and size >= 16:
                return data[:offset] + struct.pack('<2I', 6, 24) + data[body:body + 16] + struct.pack(
                    '<2I', batches, commands)
    return data


def _with_turns(data, slot):
    """Give slot the turn messages that another participant sent, and drop the peer checks."""
    result, offset, change, batch = bytearray(data[:HEADER]), HEADER, 0, {}
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        body = data[offset + 8:offset + 8 + size]
        if len(body) != size:
            raise ValueError('리플레이 명령 기록이 손상되었습니다.')
        offset += 8 + size
        if kind == 4 and size >= 14:
            sender, op = struct.unpack_from('<I', body, 4)[0], struct.unpack_from('<H', body, 12)[0]
            if op in PEER_CHECKS:
                change -= 1
                continue
            if op in (TURN, LOADED):
                batch.setdefault(sender, []).append((op, body))
        elif kind == 5:
            messages = next((sent for sent in batch.values() if any(op == TURN for op, _ in sent)), [])
            for op, message in messages:
                copy = bytearray(message)
                struct.pack_into('<I', copy, 4, slot)
                if op != TURN:
                    struct.pack_into('<H', copy, 14, slot)
                result += struct.pack('<2I', 4, len(copy)) + copy
                change += 1
            batch = {}
        elif kind == 6 and size >= 24:
            body = bytearray(body)
            struct.pack_into('<I', body, 20, struct.unpack_from('<I', body, 20)[0] + change)
        result += struct.pack('<2I', kind, size) + body
    return result


def convert(data, shift=0):
    """Replay bytes that show the match from a spectator's place."""
    data, base = bytearray(data), HEADER + 8
    kind, slot = _plan(data[base:base + START_SIZE])
    if not kind:
        raise ValueError('이 리플레이는 전체 맵으로 재생할 수 없습니다.')
    if kind in (SPECTATED, ADDED):
        data = _until_decided(data)
    if kind == ADDED:
        # Same layout as a match in which somebody spectated from the next free slot.
        command = _start_command(data)
        struct.pack_into('<I', data, command + RACES + slot * 4, OBSERVER_RACE)
        struct.pack_into('<I', data, base + SLOTS + slot * SLOT.size + 4, OBSERVER_RACE)
        struct.pack_into('<H', data, base + COUNT, slot + 2)
        if shift:
            _shift_checks(data, shift)
        data = _with_turns(data, slot)
    struct.pack_into('<I', data, base + VIEW, slot)
    data[base + HOST] = slot == 0
    return bytes(data)


def _read_shifts(root):
    try:
        value = json.loads(_shift_file(root).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _shift_file(root):
    return Path(root) / 'Playback' / 'observer-shifts.json'


def known_shift(path, root):
    """Extra random calls measured for this match, or None."""
    value = _read_shifts(root).get(_key(path))
    return value if type(value) is int and 0 <= value <= MAX_SHIFT else None


def block(path, root):
    """Remember that the whole map does not work for this file, until the launcher is updated."""
    known = _read_shifts(root)
    known[_key(path)] = f'{BLOCKED} {VERSION}'
    _save(root, known)


def blocked(path, root):
    return _read_shifts(root).get(_key(path)) == f'{BLOCKED} {VERSION}'


def stopped_at(log):
    """Game tick at which a playback stopped, or None."""
    stopped = _STOPPED.search(log)
    return int(stopped[1]) if stopped else None


def _save(root, known):
    _shift_file(root).parent.mkdir(parents=True, exist_ok=True)
    atomic_json(_shift_file(root), known)


def _key(path):
    return f'{Path(path).name}|{Path(path).stat().st_size}'


def learn(path, root, log):
    """Read the shift from the log lines of a playback that used the usual one. True if it can be corrected."""
    stopped = _STOPPED.search(log)
    if not stopped:
        return False
    expected, actual = ([int(value) for value in stopped.groups()[i:i + 4]] for i in (0, 4))
    error = actual[2] - expected[2]
    shift = usual_shift(_start(path)) + error
    if (expected[:2] != actual[:2] or not error or not 0 <= shift <= MAX_SHIFT or
            (actual[3] - expected[3] - error) & 0xffffffff):
        return False  # The match itself would differ.
    known = _read_shifts(root)
    known[_key(path)] = shift
    _save(root, known)
    return True


def prepare(path, root):
    """Path to play: the original if it is already a spectator's, else a converted copy."""
    path = Path(path)
    kind = available(path)
    if kind == RECORDED:
        return path
    if path.stat().st_size > MAX_REPLAY:
        raise ValueError('리플레이 파일이 너무 커서 전체 맵으로 재생할 수 없습니다.')
    shift = known_shift(path, root)
    data = convert(path.read_bytes(), usual_shift(_start(path)) if shift is None else shift)
    folder = Path(root) / 'Playback' / 'Observer'
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    temporary = folder / f'{uuid.uuid4().hex}.tmp'
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    copies = sorted(folder.glob('*.kufrpl'), key=lambda item: item.stat().st_mtime, reverse=True)
    for old in copies[KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass  # Still open in the game.
    return target
