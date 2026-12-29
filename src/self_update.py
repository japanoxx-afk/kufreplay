"""Replace the running launcher with a verified download and restart into it.

Windows lets a running program be renamed but not overwritten, so the old file
steps aside as <name>.old. It is put back unless the new launcher reports, with
the expected version, that its window is up.
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from replay_store import atomic_json
from updater import VERSION

ARGUMENT = '--updated'
START_TIMEOUT = 90   # A first start can be slowed by a virus scan.
GAMES = ('kingdomunderfire.exe',)


class UpdateFailed(Exception):
    """The old launcher is back in place and still running."""


def installed():
    """Path of the launcher file, or None when running from source."""
    return Path(sys.executable).resolve() if getattr(sys, 'frozen', False) else None


def _ready_path(root, token):
    if not re.fullmatch(r'[0-9a-f]{32}', token):
        raise ValueError('업데이트 확인 값 오류')
    return Path(root) / 'Updates' / f'ready-{token}.json'


def report_ready(root, arguments):
    """Called by the new launcher once its window exists. True after an update."""
    if len(arguments) != 2 or arguments[0] != ARGUMENT:
        return False
    try:
        atomic_json(_ready_path(root, arguments[1]), {'version': VERSION})
    except (OSError, ValueError):
        return False
    return True


def remove_previous(executable):
    """Delete the replaced launcher. False while it is still closing."""
    try:
        Path(str(executable) + '.old').unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _start(executable, token):
    # A one-file PyInstaller program must not inherit this one's unpacked folder.
    environment = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
    return subprocess.Popen([str(executable), ARGUMENT, token], env=environment, cwd=str(Path(executable).parent),
                            close_fds=True)


def _stop(process):
    """End the launcher that this update started, with its unpacked child process."""
    if process.poll() is None:
        if sys.platform == 'win32':
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, timeout=20,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            process.kill()
    process.wait(timeout=20)


def _restore(executable, previous):
    for attempt in range(20):
        try:
            os.replace(previous, executable)
            return
        except OSError:
            if attempt == 19:
                raise
            time.sleep(.5)  # Windows can hold the stopped program's file for a moment.


def apply(executable, download, version, root, timeout=START_TIMEOUT):
    """Swap in the download and wait for it to start. The caller then exits."""
    executable = Path(executable)
    staged, previous = Path(str(executable) + '.new'), Path(str(executable) + '.old')
    token = uuid.uuid4().hex
    ready = _ready_path(root, token)
    try:
        shutil.copyfile(download, staged)
        previous.unlink(missing_ok=True)
        os.replace(executable, previous)
    except OSError as error:
        staged.unlink(missing_ok=True)
        raise UpdateFailed(f'런처 파일을 바꿀 수 없습니다: {error}') from error
    process = None
    try:
        os.replace(staged, executable)
        process = _start(executable, token)
        deadline = time.monotonic() + timeout
        while not ready.exists():
            if process.poll() is not None:
                raise UpdateFailed('새 런처가 바로 종료되었습니다')
            if time.monotonic() > deadline:
                raise UpdateFailed('새 런처가 시작되지 않았습니다')
            time.sleep(.2)
        started = json.loads(ready.read_text(encoding='utf-8')).get('version')
        if started != version:
            raise UpdateFailed(f'새 런처의 버전이 {version}이 아니라 {started}입니다')
    except Exception as error:
        if process is not None:
            _stop(process)
        _restore(executable, previous)
        staged.unlink(missing_ok=True)
        if isinstance(error, UpdateFailed):
            raise
        raise UpdateFailed(f'새 런처를 시작하지 못했습니다: {error}') from error
    finally:
        ready.unlink(missing_ok=True)


def _kernel():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    return kernel


def _game_processes(names=GAMES):
    """Process ids of the open game, or None if Windows does not tell."""
    class Entry(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('usage', ctypes.c_uint32), ('pid', ctypes.c_uint32),
                    ('heap', ctypes.c_size_t), ('module', ctypes.c_uint32), ('threads', ctypes.c_uint32),
                    ('parent', ctypes.c_uint32), ('priority', ctypes.c_long), ('flags', ctypes.c_uint32),
                    ('name', ctypes.c_wchar * 260)]
    kernel = _kernel()
    for function in (kernel.Process32FirstW, kernel.Process32NextW):
        function.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return None
    try:
        entry, found = Entry(size=ctypes.sizeof(Entry)), []
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.name.lower() in names:
                found.append(entry.pid)
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        return found
    finally:
        kernel.CloseHandle(snapshot)


def game_running():
    """True while the game is open, so that an update never interrupts it."""
    if sys.platform != 'win32':
        return False
    found = _game_processes()
    return found is None or bool(found)  # Unknown: wait rather than risk a restart during a match.


def close_playback(since, names=GAMES):
    """Close a game that was started after since (Unix time). True if one was closed.

    Only for a playback that the game itself has stopped. A game that was
    already open before, such as a match, is never touched.
    """
    if sys.platform != 'win32':
        return False
    kernel, closed = _kernel(), False
    for pid in _game_processes(names) or ():
        process = kernel.OpenProcess(0x1001, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE
        if not process:
            continue
        try:
            times = [ctypes.c_uint64() for _ in range(4)]
            if kernel.GetProcessTimes(process, *map(ctypes.byref, times)) and \
                    times[0].value / 1e7 - 11644473600 >= since:
                closed = bool(kernel.TerminateProcess(process, 0)) or closed
        finally:
            kernel.CloseHandle(process)
    return closed
