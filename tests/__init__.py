"""Tests never read or write the real state of the Mac they run on."""
import atexit
import shutil
import tempfile
from pathlib import Path

from account_switcher import common

_home = Path(tempfile.mkdtemp(prefix='switcher-tests-'))
atexit.register(shutil.rmtree, _home, ignore_errors=True)
common.HOME = _home
