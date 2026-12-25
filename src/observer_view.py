"""Play an official multiplayer replay from a spectator's place.

The start record of a .kufrpl names the slot whose view the game shows. The
recordings of different people in one match differ only in that slot, a host
flag and the start time (and the final state if one of them stayed longer), so
a copy can be shown from any participant's place. The original is never changed.
"""
import os
import struct
import uuid
from pathlib import Path

from match_policy import OBSERVER_RACE, REMOTE_HUMAN, player_name
from native_replay import HEADER, MAX_REPLAY, NAMES, SLOT, SLOTS, START_SIZE, inspect

COUNT, VIEW, HOST = 30, 800, 824     # Offsets inside the start record
START_COMMAND, START_COMMAND_SIZE = 1007, 108
RACES = 20                           # Of 11 slots, inside the start command record
KEEP = 5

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


def available(path):
    """How the whole map can be shown: recorded, spectated, added or ''."""
    if inspect(path).match.kind != 'humans':
        return ''
    with Path(path).open('rb') as stream:
        stream.seek(HEADER + 8)
        return _plan(stream.read(START_SIZE))[0]


def _start_command(data):
    offset = HEADER
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from('<2I', data, offset)
        offset += 8
        if kind == 4 and size == START_COMMAND_SIZE and struct.unpack_from('<H', data, offset + 12)[0] == START_COMMAND:
            return offset
        offset += size
    raise ValueError('리플레이의 시작 명령을 찾지 못해 전체 맵으로 재생할 수 없습니다.')


def convert(data):
    """Replay bytes that show the match from a spectator's place."""
    data, base = bytearray(data), HEADER + 8
    kind, slot = _plan(data[base:base + START_SIZE])
    if not kind:
        raise ValueError('이 리플레이는 전체 맵으로 재생할 수 없습니다.')
    if kind == ADDED:
        # Same layout as a match in which somebody spectated from the next free slot.
        command = _start_command(data)
        struct.pack_into('<I', data, command + RACES + slot * 4, OBSERVER_RACE)
        struct.pack_into('<I', data, base + SLOTS + slot * SLOT.size + 4, OBSERVER_RACE)
        struct.pack_into('<H', data, base + COUNT, slot + 2)
    struct.pack_into('<I', data, base + VIEW, slot)
    data[base + HOST] = slot == 0
    return bytes(data)


def prepare(path, root):
    """Path to play: the original if it is already a spectator's, else a converted copy."""
    path = Path(path)
    kind = available(path)
    if kind == RECORDED:
        return path
    if path.stat().st_size > MAX_REPLAY:
        raise ValueError('리플레이 파일이 너무 커서 전체 맵으로 재생할 수 없습니다.')
    data = convert(path.read_bytes())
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
