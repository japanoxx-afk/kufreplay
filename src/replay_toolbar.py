"""Hide the 64-bit game's replay toolbar (time and progress) when playback starts.

The game has no setting for it, only the H key. The launcher presses H once,
and only while the game is the window in front. H is a toggle, so it is never
pressed a second time.
"""
import ctypes
import os
import sys
import time

from native_replay import ini_path

GAME = 'kingdomunderfire.exe'
STARTED = b'Playback started'
STOPPED = b'Playback stopped'
LOAD_TIMEOUT = 180
FOCUS_TIMEOUT = 120
SETTLE = 4             # The log line is written just before the map appears.
H_SCAN_CODE = 0x23


def log_path(game):
    return ini_path(game).parent.parent / 'Replay' / 'replay.log'


def log_size(game):
    try:
        return log_path(game).stat().st_size
    except OSError:
        return 0


def log_since(game, offset):
    """What the game has written to its replay log after offset."""
    try:
        with log_path(game).open('rb') as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(offset if offset <= size else 0)
            return stream.read(1024 * 1024)
    except OSError:
        return b''


def _started(game, offset):
    return STARTED in log_since(game, offset)


def _wait(condition, timeout, step=.5):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def game_in_front():
    if sys.platform != 'win32':
        return False
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user.GetForegroundWindow.restype = ctypes.c_void_p
    user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
                                                  ctypes.POINTER(ctypes.c_uint32)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    pid = ctypes.c_uint32()
    user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(pid))
    process = kernel.OpenProcess(0x1000, 0, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return False
    try:
        name, length = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
        return bool(kernel.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(length)) and
                    os.path.basename(name.value).lower() == GAME)
    finally:
        kernel.CloseHandle(process)


def press_h():
    """Send one H key press to the window in front. True if Windows accepted it."""
    class Key(ctypes.Structure):
        _fields_ = [('code', ctypes.c_uint16), ('scan', ctypes.c_uint16), ('flags', ctypes.c_uint32),
                    ('time', ctypes.c_uint32), ('extra', ctypes.c_size_t)]

    class Body(ctypes.Union):  # Windows checks the size of the largest member, MOUSEINPUT.
        _fields_ = [('key', Key), ('size', ctypes.c_byte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24))]

    class Input(ctypes.Structure):
        _fields_ = [('type', ctypes.c_uint32), ('body', Body)]
    user = ctypes.WinDLL('user32', use_last_error=True)

    def send(flags):
        event = Input(type=1)
        event.body.key = Key(code=ord('H'), scan=H_SCAN_CODE, flags=flags)
        return user.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input)) == 1
    pressed = send(0)
    time.sleep(.08)  # Long enough for a game that polls the keyboard each frame.
    return send(2) and pressed


def hide(game, offset, wanted=lambda: True):
    """Wait for playback to start, then hide the toolbar. True when H was sent.

    Nothing is sent once wanted() is false: another playback has replaced this one.
    """
    if not _wait(lambda: not wanted() or _started(game, offset), LOAD_TIMEOUT):
        return False
    time.sleep(SETTLE)
    if not _wait(lambda: not wanted() or game_in_front(), FOCUS_TIMEOUT, .3):
        return False
    return wanted() and STOPPED not in log_since(game, offset) and press_h()
