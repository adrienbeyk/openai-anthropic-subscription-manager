"""Private, local storage primitives. The legacy Codex engine does not use these."""
import contextlib
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


class SafetyError(Exception):
    pass


class Frozen(SafetyError):
    """macOS is not finishing a file operation."""
    def __init__(self, message='macOS is not finishing folder moves, so this cannot be done now. Restart this Mac, then try again. Nothing was changed.'):
        super().__init__(message)


HOME = Path.home() / '.ai-account-switcher'
LOG_LIMIT = 200_000


def log(text, root=None):
    """One line in a private, local activity log: what ran, how long it took and how it ended.

    Never a token, a chat or a file's contents. Best effort: it must not fail real work.
    """
    path = Path(root or HOME) / 'activity.log'
    try:
        if path.is_symlink():
            return
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            atomic(path, path.read_bytes()[-LOG_LIMIT // 2:].split(b'\n', 1)[-1])
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), ' '.join(str(text).split())[:300]))
    except OSError:
        pass


def name_checked(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name or ""):
        raise SafetyError("Use 1–64 letters, numbers, dots, dashes or underscores; start with a letter or number.")
    return name


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise SafetyError("Private storage must not be a symbolic link.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def atomic(path, data):
    path = Path(path)
    if path.is_symlink():
        raise SafetyError("Refusing to replace a symbolic link.")
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path, value):
    atomic(path, (json.dumps(value, indent=2, sort_keys=True) + '\n').encode())


def read_json(path):
    try:
        result = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise SafetyError("A required local data file is missing or invalid.")
    if not isinstance(result, dict):
        raise SafetyError("Unexpected local data format.")
    return result


STALLED_AFTER = 600
FROZEN_AFTER = 120
ABANDONED_AFTER = 1800  # For a helper that is itself fine, but waits for a frozen child.


def _look(pid):
    """(state, start time, CPU time, command line) of a process, or None."""
    out = subprocess.run(['/bin/ps', '-ww', '-o', 'stat=,lstart=,time=,args=', '-p', str(pid)],
                         capture_output=True, text=True, env={'LC_ALL': 'C'}).stdout.split(None, 7)
    return (out[0], ' '.join(out[1:6]), out[6], out[7].strip() if len(out) > 7 else '') if len(out) > 6 else None


@functools.lru_cache(maxsize=None)
def _my_start():
    me = _look(os.getpid())
    return me[1] if me else ''


def _sign(lock, text):
    """Who holds the lock and since when, so a later caller can say so. Best effort."""
    try:
        lock.seek(0)
        lock.truncate()
        lock.write(text)
        lock.flush()
    except OSError:
        pass


def _signature(lock):
    """(pid, since, start time) of the lock's holder."""
    try:
        lock.seek(0)
        pid, since, started = (lock.read(100).strip().split(None, 2) + ['', '', ''])[:3]
        return int(pid), int(since), started
    except (OSError, ValueError):
        return 0, 0, ''


def _stalled(lock, what):
    """A clear message when the lock's holder has been at it far longer than any real operation."""
    pid, since, _ = _signature(lock)
    try:
        os.kill(pid, 0) if pid else None
    except OSError:
        return ''
    if not pid or time.time() - since < STALLED_AFTER:
        return ''
    return ("An earlier %s operation has been stuck since %s. Restart this Mac to clear it; your saved logins are kept."
            % (what, time.strftime('%H:%M', time.localtime(since))))


def _openers(path):
    """Pids that have the lock file open. Versions before 2.1.2 did not sign their lock."""
    out = bounded(['/usr/sbin/lsof', '-t', '--', str(path)], 10)[1]
    return [int(n) for n in out.split() if n.isdigit() and int(n) != os.getpid()]


def _age(started):
    try:
        return time.time() - time.mktime(time.strptime(started))
    except (ValueError, OverflowError):
        return 0


def _descendants(pid):
    out = subprocess.run(['/bin/ps', '-axo', 'pid=,ppid='], capture_output=True, text=True).stdout
    pairs = [tuple(map(int, line.split())) for line in out.splitlines() if len(line.split()) == 2]
    found = [pid]
    for parent in found:
        found += [child for child, of in pairs if of == parent and child not in found]
    return found[1:]


def _frozen(pids, watch):
    """Those that sat in the kernel for the whole time without using any CPU."""
    first = {pid: _look(pid) for pid in pids}
    left = [pid for pid in pids if first[pid] and first[pid][0].startswith('U')]
    deadline = time.monotonic() + watch
    while left and time.monotonic() < deadline:
        time.sleep(0.5)
        now = {pid: _look(pid) for pid in left}
        left = [pid for pid in left if now[pid] and now[pid][0].startswith('U') and now[pid][1:3] == first[pid][1:3]]
    return left


def _dead_holder(lock, path, watch=4.0):
    """Pid of a holder that will never finish: this app's own helper, frozen inside macOS.

    Being old is never enough. It must have ended without closing, or be frozen itself,
    or have waited half an hour for a child that is frozen. Someone signing in is only
    waiting, and a copy in progress uses CPU, so neither ever counts.
    """
    pid, since, started = _signature(lock)
    if pid and time.time() - since < FROZEN_AFTER:
        return None
    dead = None
    for candidate in [pid] if pid else _openers(path):
        seen = _look(candidate)
        if candidate == os.getpid() or not seen:
            continue
        if started and started != seen[1]:
            return None  # The number was reused by another program.
        if started and 'E' in seen[0]:
            return candidate  # Ended, but macOS never closed it: its name is gone, its start time matches.
        ours = 'account-switcher' in seen[3] and not re.search(r'account-switcher\S* \w+ (verify-)?backup', seen[3])
        held = time.time() - since if pid else _age(seen[1])
        if not ours or _age(seen[1]) < FROZEN_AFTER:
            return None
        if not _frozen([candidate], watch) and not (held > ABANDONED_AFTER and _frozen(_descendants(candidate), watch)):
            return None  # An unsigned lock: any healthy program that has it open may be the holder.
        dead = candidate
    return dead


def _take(lock):
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _current(lock, path):
    """False when the lock file was replaced after it was opened."""
    try:
        there, here = os.stat(path), os.fstat(lock.fileno())
    except OSError:
        return False
    return (there.st_dev, there.st_ino) == (here.st_dev, here.st_ino)


def _recover(lock, path):
    """Free a lock whose holder is frozen. True when it is worth trying again.

    A killed process never runs another instruction of its own, even while macOS still
    keeps it, so after the kill nothing can write behind the next holder's back. If the
    lock is not released by then, the lock file itself is replaced: locks belong to the
    file, not to its name.
    """
    pid = _dead_holder(lock, path)
    if not pid:
        return False
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if _take(lock):
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return True
        time.sleep(0.1)
    with path.with_name('.lock-recovery').open('a') as guard:
        if not _take(guard) or not _current(lock, path):
            return True  # Someone else is replacing it, or has.
        path.unlink()
    log('recovered: an account operation was frozen inside macOS (process %d)' % pid, _log_root(path))
    return True


def _log_root(path):
    return next((p for p in path.parents if p.name == '.ai-account-switcher'), path.parent)


@contextlib.contextmanager
def locked(root, wait=0, what='Claude account'):
    root = private_dir(root)
    path = root / '.lock'
    deadline, tried = time.monotonic() + wait, False
    while True:
        if path.is_symlink():
            raise SafetyError("Unsafe lock path.")
        lock = path.open('a+')
        try:
            if _take(lock):
                if _current(lock, path):
                    break
            elif not tried:
                tried = True
                if _recover(lock, path):
                    lock.close()
                    deadline = max(deadline, time.monotonic() + 2)
                    continue
            elif time.monotonic() >= deadline:
                raise SafetyError(_stalled(lock, what) or
                                  "Another %s operation is running. Try again in a moment." % what)
            else:
                time.sleep(0.25)
        except BaseException:
            lock.close()
            raise
        lock.close()
    with lock:
        os.chmod(path, 0o600)
        _sign(lock, '%d %d %s' % (os.getpid(), time.time(), _my_start()))
        try:
            yield
        finally:
            _sign(lock, '')


def bounded(argv, wait):
    """Run a small command. Its exit code, or None when macOS does not let it finish.

    subprocess.run() kills after a timeout and then waits without a limit, which never
    ends for a child frozen in the kernel. Such a child is left behind instead.
    """
    with tempfile.TemporaryFile() as out:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
        for limit in (wait, 1):
            try:
                code = child.wait(limit)
                out.seek(0)
                return code, out.read().decode(errors='replace').strip()
            except subprocess.TimeoutExpired:
                child.kill()
        return None, ''


def _this_start():
    """Changes only when the Mac restarts."""
    return subprocess.run(['/usr/sbin/sysctl', '-n', 'kern.boottime'], capture_output=True, text=True).stdout.split(',')[0].strip()


def folder_moves_frozen():
    """True when a folder move froze since this Mac started, as far as is known without trying."""
    marker = HOME / '.folder-moves-frozen'
    try:
        return marker.read_text() == _this_start() and time.time() - marker.stat().st_mtime < 21600
    except OSError:
        return False


PROBE = r"""import os, sys
d = sys.argv[1]
os.makedirs(d + '/a/x', exist_ok=True); os.makedirs(d + '/b', exist_ok=True)
if not os.path.isdir(d + '/b/x'): os.rename(d + '/a/x', d + '/b/x')
for part in ('b/x', 'b', 'a/x', 'a'):
    try: os.rmdir(d + '/' + part)
    except OSError: pass
os.remove(d + '/pid')
"""


def needs_restart(slow=60, every=600):
    """True while a tiny folder move, started by an earlier call, is still not finished.

    Never waits. No new probe starts while one runs, so a frozen Mac does not collect
    stuck processes, and a probe that was only slow clears the warning by itself.
    """
    here = HOME / 'folder-probe'
    try:
        here.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            pid, start = (here / 'pid').read_text().split(None, 1)
            seen = _look(int(pid)) if start == _this_start() else None
            if seen and (str(here) in seen[3] or 'E' in seen[0]):
                return time.time() - (here / 'pid').stat().st_mtime > slow
        except (OSError, ValueError):
            pass
        last = here / 'last'
        if last.exists() and 0 <= time.time() - last.stat().st_mtime < every:
            return False
        last.touch()
        child = subprocess.Popen([sys.executable or '/usr/bin/python3', '-I', '-c', PROBE, str(here)], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        # The child may finish first; a leftover pid file is then recognised as ended.
        (here / 'pid').write_text('%d %s' % (child.pid, _this_start()))
    except OSError:
        pass
    return False


def move_folder(source, target, wait=10):
    """Rename, also into another folder, without ever hanging on it.

    macOS serializes moving a folder into another folder for the whole disk. When one
    such move freezes, every later one does too, in any app, until the Mac restarts. So
    it runs in a child with a time limit. After one failure, later tidying is skipped
    for six hours or until the next restart: each attempt leaves one more frozen process.
    """
    source, target = Path(source), Path(target)
    if source.parent == target.parent or not source.is_dir():
        os.rename(source, target)
        return
    if folder_moves_frozen():
        raise Frozen()
    code, _ = bounded([sys.executable or '/usr/bin/python3', '-I', '-c',
                       'import os, sys\ntry: os.rename(sys.argv[1], sys.argv[2])\nexcept OSError as e: sys.exit(e.errno or 1)',
                       str(source), str(target)], wait)
    if code is None and target.is_dir() and not source.exists():
        return  # Only the goodbye was slow.
    if code is None:
        try:
            atomic(HOME / '.folder-moves-frozen', _this_start().encode())
        except OSError:
            pass
        log('macOS is not finishing folder moves; a restart clears it')
        raise Frozen()
    if code:
        raise OSError(code, os.strerror(code))


def check_folder_moves(root):
    """Raise Frozen before changing anything when folders cannot be moved right now."""
    here = Path(tempfile.mkdtemp(prefix='.move-check-', dir=root))
    try:
        (here / 'a/x').mkdir(parents=True)
        (here / 'b').mkdir()
        move_folder(here / 'a/x', here / 'b/x')
    finally:
        shutil.rmtree(here, ignore_errors=True)


def trash(path, label, home=None):
    """Move a file or folder to the user's Trash, never delete. Returns the new path."""
    path = Path(path)
    if path.is_symlink() or not path.exists():
        raise SafetyError("Nothing to move to the Trash.")
    bin_ = Path(home or Path.home()) / '.Trash'
    base = '%s (%s)' % (re.sub(r'[/:]', '-', label), time.strftime('%Y-%m-%d %H.%M.%S'))
    try:
        bin_.mkdir(exist_ok=True)
        target, i = bin_ / base, 2
        while target.exists():
            target, i = bin_ / ('%s %d' % (base, i)), i + 1
        move_folder(path, target) if os.stat(path).st_dev == os.stat(bin_).st_dev else shutil.move(str(path), str(target))
        return target
    except PermissionError:
        # Looking inside ~/.Trash can be refused too; the system picks a free name.
        return _finder_trash(path, base)


def _finder_trash(path, name):
    """macOS may refuse direct writes into ~/.Trash; the system Trash API is always allowed."""
    named = path.with_name(name)
    os.rename(path, named)
    script = ('function run(argv) { ObjC.import("Foundation"); var out = Ref(); '
              'var ok = $.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError('
              '$.NSURL.fileURLWithPath(argv[0]), out, null); return ok ? ObjC.unwrap(out[0].path) : ""; }')
    done = bounded(['/usr/bin/osascript', '-l', 'JavaScript', '-e', script, str(named)], 30)[1]
    if not done:
        if named.exists():
            os.rename(named, path)
        raise SafetyError("Could not move an old copy to the Trash.")
    return Path(done)
