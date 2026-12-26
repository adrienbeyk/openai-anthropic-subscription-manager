#!/usr/bin/env python3
"""Free Codex's window data from a copy of Codex that macOS could not finish closing.

A process stuck inside macOS while it exits can never run again, yet it keeps the
locks on its files. Codex then opens with "Something went wrong when opening your
profile" and a blank window. Locks belong to a file, not to its name, so each locked
folder is set aside under a new name and replaced by an identical copy.

  free  [folder]        do that, only for locks held by such dead copies of Codex
  tidy  [folder]        remove what was set aside more than three days ago
  ready <pid> [folder]  exit 0 when that copy of Codex has its window data open

Nothing is read into the output, nothing is signalled, and chats are not kept here.
"""
import fcntl
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

DATA = Path(os.environ.get("CODEX_ELECTRON_USER_DATA_PATH") or
            Path.home() / "Library/Application Support/Codex")
SET_ASIDE = re.compile(r"\.locked-\d{8}(-\d{6})?$")
KEEP_DAYS = 3
FLOCK = "qqihh"  # struct flock: start, length, pid, type, whence
WINDOW = "Default/Local Storage/leveldb/LOCK"


def exiting():
    """Codex processes that have ended but that macOS has not finished closing."""
    out = subprocess.run(["/bin/ps", "-axo", "pid=,stat=,comm="], capture_output=True, text=True).stdout
    found = set()
    for line in out.splitlines():
        pid, state, name = (line.split(None, 2) + ["", "", ""])[:3]
        # An ended process has lost its path: macOS shows its short name in brackets.
        if "E" in state and re.match(r"\((ChatGPT|Codex)", name.strip()):
            found.add(int(pid))
    return found


def holder(path):
    """Pid holding a lock on this file, or None."""
    with open(path, "rb") as stream:
        reply = fcntl.fcntl(stream, fcntl.F_GETLK, struct.pack(FLOCK, 0, 0, 0, fcntl.F_WRLCK, 0))
    _, _, pid, kind, _ = struct.unpack(FLOCK, reply)
    return None if kind == fcntl.F_UNLCK else pid


def lockable(path):
    if path.name == "LOCK":
        return True
    with open(path, "rb") as stream:
        return stream.read(15) == b"SQLite format 3"


def files(top):
    if top.is_symlink():
        return
    if top.is_file():
        yield top
        return
    for folder, _, names in os.walk(top):
        for name in names:
            path = Path(folder, name)
            if path.is_file() and not path.is_symlink():
                yield path


def holders(top):
    found = set()
    for path in files(top):
        try:
            pid = holder(path) if lockable(path) else None
        except OSError:
            continue
        if pid:
            found.add(pid)
    return found


def contents(top):
    return sorted((str(p.relative_to(top)) if p != top else "", p.stat().st_size) for p in files(top))


def replace(item, stamp):
    """Swap an item for its own copy. Both renames stay inside one folder on purpose:
    moving a folder to another folder is what freezes on a Mac in this state."""
    aside, fresh = item.with_name(item.name + ".locked-" + stamp), item.with_name("." + item.name + ".new-" + stamp)
    # -c clones on APFS: instant, and no extra space. Sockets cannot be copied and are made anew.
    subprocess.run(["/bin/cp", "-cRp", str(item), str(fresh)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not fresh.exists() or contents(fresh) != contents(item):
        subprocess.run(["/bin/rm", "-rf", str(fresh)], stderr=subprocess.DEVNULL)
        raise RuntimeError("the copy did not match")
    os.rename(item, aside)
    try:
        os.rename(fresh, item)
    except OSError:
        os.rename(aside, item)
        raise


def tidy(data):
    """Remove what was set aside, once it is a few days old and nothing holds it."""
    for item in data.iterdir():
        if SET_ASIDE.search(item.name) and not item.is_symlink():
            try:
                made = time.strptime(SET_ASIDE.search(item.name).group(0)[8:16], "%Y%m%d")
            except ValueError:
                continue  # Not a date: not ours.
            if time.time() - time.mktime(made) > KEEP_DAYS * 86400 and not holders(item):
                subprocess.Popen(["/bin/rm", "-rf", str(item)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)


def free(data, patience=1.5):
    """Number of items replaced. A normal quit passes through the same state for a moment."""
    if not data.is_dir():
        return 0
    deadline = time.monotonic() + patience
    dead = exiting()
    while dead and time.monotonic() < deadline:
        time.sleep(0.25)
        dead = exiting()
    if not dead:
        tidy(data)
        return 0
    stamp, count = time.strftime("%Y%m%d-%H%M%S"), 0
    for item in sorted(data.iterdir()):
        if item.is_symlink() or SET_ASIDE.search(item.name) or item.name.startswith("."):
            continue
        held = holders(item)
        if held & dead:
            if held - dead:
                raise RuntimeError("Codex is still open")
            replace(item, stamp)
            count += 1
    marker = data / "SingletonLock"  # "This Mac-pid" of the copy that is open.
    if marker.is_symlink() and os.readlink(marker).rpartition("-")[2] in {str(pid) for pid in dead}:
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            if (data / name).is_symlink():
                (data / name).unlink()  # Or a new copy waits 20 seconds for the dead one to answer.
    return count


def ready(data, pid):
    lock = data / WINDOW
    try:
        return not lock.exists() or holder(lock) == pid  # No such file: this build keeps it elsewhere.
    except OSError:
        return False


def main(args):
    if args[:1] == ["free"]:
        try:
            print(free(Path(args[1]) if args[1:] else DATA))
        except (OSError, RuntimeError) as error:
            print("error: %s" % (error if isinstance(error, RuntimeError) else type(error).__name__), file=sys.stderr)
            return 1
        return 0
    if args[:1] == ["tidy"]:
        data = Path(args[1]) if args[1:] else DATA
        try:
            tidy(data) if data.is_dir() else None
        except OSError:
            pass  # The next start of Codex tries again.
        return 0
    if args[:1] == ["ready"] and args[1:2] and args[1].isdigit():
        return 0 if ready(Path(args[2]) if args[2:] else DATA, int(args[1])) else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
