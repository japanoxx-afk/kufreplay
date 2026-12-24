"""Who played: decides whether a capture may become a replay or leave this PC.

A match with a computer player is never packaged into a replay and never sent
to RTS Arena. The check reads only record headers, so it also works on the
unfinished captures that crash recovery handles.
"""
import struct
import zipfile
from dataclasses import dataclass

MAGIC = b'KUFTRC01'
INITIAL, NAMES, BOOTSTRAP = 1, 9, 8
SIZES = {INITIAL: 664, NAMES: 516, BOOTSTRAP: 224}
# Controller word of each native slot (0xb83cdc + slot*0x40c).
EMPTY, LOCAL_HUMAN, COMPUTER, REMOTE_HUMAN = 0, 1, 2, 3
OBSERVER_RACE = 3000


@dataclass(frozen=True)
class Match:
    kind: str                 # humans | computer | single | unknown
    humans: int = 0
    computers: int = 0
    names: tuple = ()
    slots: tuple = ()         # (controller, race) of every participating slot

    @property
    def excluded(self):
        """No replay is created for these."""
        return self.kind in ('single', 'computer')

    @property
    def uploadable(self):
        return self.kind == 'humans' and self.humans >= 2 and len(self.names) >= 2

    @property
    def reason(self):
        if self.kind == 'single':
            return '싱글플레이(컴퓨터 상대) 경기'
        if self.kind == 'computer':
            return f'컴퓨터 {self.computers}명이 있는 경기'
        if self.kind == 'unknown':
            return '참가자 정보가 없는 기록'
        if self.humans < 2:
            return '상대 플레이어가 없는 경기'
        if len(self.names) < 2:
            return '상대 플레이어 이름이 없는 기록'
        return ''


def _headers(raw):
    found = {}
    offset = len(MAGIC)
    while raw[:8] == MAGIC and offset+8 <= len(raw) and len(found) < len(SIZES):
        kind, size = struct.unpack_from('<2I', raw, offset)
        offset += 8
        if size > 4096 or offset+size > len(raw):
            break
        if SIZES.get(kind) == size:
            found.setdefault(kind, raw[offset:offset+size])
        offset += size
    return found


def _player_name(data, slot):
    field = data[4+slot*64:4+(slot+1)*64]
    try:
        name = field.split(b'\0', 1)[0].decode('cp949').strip()
    except UnicodeError:
        return ''
    # The game fills unused slots with "PlayerN".
    if name == f'Player{slot+1}' or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return ''
    return name


def inspect_trace(raw):
    records = _headers(raw)
    initial = records.get(INITIAL)
    if initial is None:
        return Match('unknown')
    # Network mode 0 is the local custom game: its only opponents are computers.
    if struct.unpack_from('<I', initial, 16)[0] == 0:
        return Match('single', humans=1)
    bootstrap = records.get(BOOTSTRAP)
    if bootstrap is None:
        return Match('unknown')
    values = struct.unpack_from('<52I', bootstrap)
    names_record = records.get(NAMES, bytes(SIZES[NAMES]))
    humans = computers = 0
    names, slots = [], []
    # Slots outside the participant range keep stale defaults.
    for slot in range(min(values[3], 8)):
        controller, race = values[8+slot*4], values[9+slot*4]
        slots.append((controller, race))
        if race == OBSERVER_RACE:
            continue
        if controller == COMPUTER:
            computers += 1
        elif controller in (LOCAL_HUMAN, REMOTE_HUMAN):
            humans += 1
            name = _player_name(names_record, slot)
            if name and name not in names:
                names.append(name)
    return Match('computer' if computers else 'humans', humans, computers, tuple(names), tuple(slots))


def inspect_replay(path):
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo('commands.bin').file_size > 128*1024*1024:
                return Match('unknown')
            return inspect_trace(archive.read('commands.bin'))
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile):
        return Match('unknown')
