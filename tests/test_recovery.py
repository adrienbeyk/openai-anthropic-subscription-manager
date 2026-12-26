"""What happens when macOS itself stops finishing file operations.

The real state cannot be produced on demand, so frozen processes are played by normal
ones: what macOS reports about them, or the signals sent to them, is replaced.
"""
import errno
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from account_switcher import common
from account_switcher.common import Frozen, SafetyError, locked
from account_switcher.providers.openai import OpenAI

spec = importlib.util.spec_from_file_location('profile_locks', ROOT / 'bin/codex-profile-locks.py')
locks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(locks)

HOLD_FLOCK = ('import fcntl, sys, time\nf = open(sys.argv[1], "a+")\nfcntl.flock(f, fcntl.LOCK_EX)\n'
              'f.write(sys.argv[2]); f.flush(); print("held", flush=True); time.sleep(60)')
HOLD_FCNTL = ('import fcntl, sys, time\nf = open(sys.argv[1], "r+b")\nfcntl.lockf(f, fcntl.LOCK_EX)\n'
              'print("held", flush=True); time.sleep(60)')


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        home = patch.object(common, 'HOME', self.root / 'state')
        home.start(); self.addCleanup(home.stop)
        common.HOME.mkdir()

    def child(self, script, *args):
        p = subprocess.Popen([sys.executable, '-c', script, *map(str, args)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (os.kill(p.pid, signal.SIGKILL) if p.poll() is None else None, p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), 'held\n')
        return p


class LockRecoveryTests(Case):
    def held(self, since, signed=True):
        folder = self.root / 'lock'; folder.mkdir()
        started = 'Sat Dec 26 01:00:00 2026'
        p = self.child(HOLD_FLOCK, folder / '.lock', '')
        if signed:
            (folder / '.lock').write_text('%d %d %s' % (p.pid, time.time() - since, started))
        return folder, p, started

    def looks(self, p, state, args='python3 account-switcher anthropic status', started='Sat Dec 26 01:00:00 2026'):
        real = common._look
        return patch.object(common, '_look', lambda pid: (state, started, '0:00.10', args) if pid == p.pid else real(pid))

    def take(self, folder):
        with locked(folder, what='Codex account'):
            return True

    def test_a_frozen_helper_is_ended_and_its_lock_taken(self):
        folder, p, _ = self.held(3600)
        with self.looks(p, 'U'):
            self.assertTrue(self.take(folder))
        self.assertEqual(p.wait(5), -signal.SIGKILL)

    def test_a_helper_that_cannot_even_be_killed_loses_the_lock_file(self):
        folder, p, _ = self.held(3600)
        before = (folder / '.lock').stat().st_ino
        with self.looks(p, 'U'), patch.object(common.os, 'kill'):
            self.assertTrue(self.take(folder))
            self.assertTrue(self.take(folder))  # The new lock works like any other.
        self.assertIsNone(p.poll())
        self.assertNotEqual((folder / '.lock').stat().st_ino, before)
        self.assertIn('recovered', (folder / 'activity.log').read_text())

    def test_an_ended_helper_is_recognised_by_its_start_time(self):
        folder, p, started = self.held(3600)
        with self.looks(p, 'E', args='(Python)'), patch.object(common.os, 'kill'):
            self.assertTrue(self.take(folder))

    def test_working_waiting_and_foreign_holders_are_never_touched(self):
        base = self.root
        for since, state, args, started in (
                (30, 'U', 'account-switcher openai switch b', None),            # Only just started.
                (900, 'S', 'account-switcher anthropic login x', None),         # Someone is signing in.
                (90000, 'S', 'account-switcher openai add x', None),            # However long that takes.
                (3600, 'U', 'account-switcher anthropic backup /x', None),      # A long copy.
                (3600, 'U', 'some-other-program', None),
                (3600, 'U', 'account-switcher openai usage', 'Fri Dec 25 01:00:00 2026')):  # A reused number.
            with self.subTest(state=state, args=args), tempfile.TemporaryDirectory(dir=base) as t:
                self.root = Path(t)
                folder, p, _ = self.held(since)
                with self.looks(p, state, args, started or 'Sat Dec 26 01:00:00 2026'), self.assertRaises(SafetyError):
                    self.take(folder)
                self.assertIsNone(p.poll())

    def test_a_helper_using_the_processor_is_not_frozen(self):
        folder, p, started = self.held(600)
        ticks = iter(range(1000))
        with patch.object(common, '_look', lambda pid: ('U', started, '0:%05.2f' % next(ticks), 'account-switcher openai switch b')), \
                self.assertRaises(SafetyError):
            self.take(folder)
        self.assertIsNone(p.poll())

    def test_a_helper_waiting_for_a_frozen_child_is_ended(self):
        for since, children, taken in ((3600, [], False), (600, [7], False), (3600, [7], True)):
            with self.subTest(since=since, children=children), tempfile.TemporaryDirectory(dir=self.root) as t:
                base, self.root = self.root, Path(t)
                folder, p, _ = self.held(since)
                self.root = base
                with self.looks(p, 'S'), patch.object(common, '_descendants', return_value=children), \
                        patch.object(common, '_frozen', lambda pids, watch: [n for n in pids if n == 7]):
                    if taken:
                        self.assertTrue(self.take(folder))
                    else:
                        self.assertRaises(SafetyError, self.take, folder)
                self.assertEqual(p.poll() is None and not taken, not taken)

    def test_children_of_children_are_found(self):
        p = self.child('import subprocess, sys\nc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\nprint("held", flush=True); c.wait()')
        found = common._descendants(p.pid)
        self.assertEqual(len(found), 1); self.assertIn(p.pid, common._descendants(os.getpid()))
        self.addCleanup(lambda: [os.kill(n, signal.SIGKILL) for n in found if common._look(n)])
        self.assertEqual(common._frozen(found, 0.6), [])  # Sleeping is not frozen.

    def test_a_healthy_program_with_an_unsigned_lock_open_stops_the_recovery(self):
        folder, p, _ = self.held(0, signed=False)
        with self.looks(p, 'U'), patch.object(common, '_openers', return_value=[p.pid, os.getppid()]), self.assertRaises(SafetyError):
            self.take(folder)
        self.assertIsNone(p.poll())

    def test_an_unsigned_lock_of_an_older_version_is_recovered(self):
        folder, p, _ = self.held(0, signed=False)
        with self.looks(p, 'U'), patch.object(common, '_openers', return_value=[p.pid]):
            self.assertTrue(self.take(folder))


class FolderMoveTests(Case):
    def folders(self):
        (self.root / 'a/x').mkdir(parents=True); (self.root / 'b').mkdir()
        return self.root / 'a/x', self.root / 'b/x'

    def test_a_folder_moves_and_errors_come_back_as_errors(self):
        a, b = self.folders()
        common.move_folder(a, b)
        self.assertTrue(b.is_dir()); self.assertFalse(a.exists())
        a.mkdir(); (b / 'full').mkdir()
        with self.assertRaises(OSError) as caught:
            common.move_folder(a, b)
        self.assertEqual(caught.exception.errno, errno.ENOTEMPTY)

    def test_a_frozen_move_gives_up_once_and_is_not_tried_again(self):
        a, b = self.folders()
        with patch.object(common, 'bounded', return_value=(None, '')) as run:
            for _ in range(3):
                with self.assertRaises(Frozen):
                    common.move_folder(a, b)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(a.is_dir())
        (common.HOME / '.folder-moves-frozen').write_text('an earlier start of this Mac')
        common.move_folder(a, b)  # After a restart it is tried again.
        self.assertTrue(b.is_dir())

    def test_a_move_that_finished_late_still_counts(self):
        a, b = self.folders()
        def late(*_): os.rename(a, b); return None, ''
        with patch.object(common, 'bounded', side_effect=late):
            common.move_folder(a, b)
        self.assertFalse(common.folder_moves_frozen())

    def probe(self, **limits):
        return common.needs_restart(**limits)

    def finished(self):
        """Wait for the probe itself to end, not only for its folders to be gone."""
        pid = int((common.HOME / 'folder-probe/pid').read_text().split()[0])
        for _ in range(400):
            seen = common._look(pid)
            if not seen or 'Z' in seen[0]:
                return True
            time.sleep(0.05)

    def test_a_healthy_mac_gets_no_warning_and_no_leftovers(self):
        for _ in range(3):
            self.assertFalse(self.probe(slow=0, every=0))
            self.assertTrue(self.finished())
        self.assertLessEqual({p.name for p in (common.HOME / 'folder-probe').iterdir()}, {'pid', 'last'})

    def test_an_unfinished_folder_move_asks_for_a_restart_until_it_ends(self):
        with patch.object(common, 'PROBE', 'import time; time.sleep(60)'):
            self.assertFalse(self.probe())
        pid = int((common.HOME / 'folder-probe/pid').read_text().split()[0])
        self.addCleanup(lambda: subprocess.run(['/bin/kill', '-9', str(pid)], capture_output=True))
        start = common._this_start()
        with patch.object(subprocess, 'Popen', side_effect=AssertionError('one probe at a time')), \
                patch.object(common, '_this_start', return_value=start), \
                patch.object(common, '_look', return_value=('U', 'x', '0:00.01', 'python %s' % (common.HOME / 'folder-probe'))):
            self.assertFalse(self.probe(slow=60, every=0))  # It may still be only slow.
            self.assertTrue(self.probe(slow=0, every=0))
        os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0)
        self.assertFalse(self.probe(slow=0, every=0))

    def test_a_child_that_ignores_everything_is_left_behind(self):
        class Deaf(subprocess.Popen):
            def kill(self): pass
        at = time.monotonic()
        with patch.object(subprocess, 'Popen', Deaf):
            self.assertEqual(common.bounded(['/bin/sleep', '3'], 0.2), (None, ''))
        self.assertLess(time.monotonic() - at, 2.5)

    def test_removing_an_account_changes_nothing_while_moves_are_frozen(self):
        with patch.dict(os.environ, {'CODEX_ACCOUNTS_DIR': str(self.root / 'store')}):
            handler = OpenAI(ROOT / 'bin', self.root / 'home', holders=lambda *_: [])
        (self.root / 'store/old').mkdir(parents=True); (self.root / 'store/old/auth.json').write_text('{}')
        with patch.object(common, 'bounded', return_value=(None, '')), self.assertRaisesRegex(SafetyError, 'Restart this Mac'):
            handler.remove('old')
        self.assertTrue((self.root / 'store/old/auth.json').is_file())
        self.assertEqual([p.name for p in handler.state.iterdir() if p.name.startswith('.move-check')], [])


class ProfileLockTests(Case):
    def setUp(self):
        super().setUp()
        self.data = self.root / 'Codex'
        self.lock = self.data / 'Default/Local Storage/leveldb/LOCK'
        self.lock.parent.mkdir(parents=True); self.lock.touch()
        (self.data / 'Default/Preferences').write_text('{"kept": true}')
        (self.data / 'Other').mkdir(); (self.data / 'Other/LOCK').touch()

    def dead(self, *pids):
        return patch.object(locks, 'exiting', return_value=set(pids))

    def test_a_dead_copys_folder_is_replaced_by_an_unlocked_copy(self):
        p = self.child(HOLD_FCNTL, self.lock)
        (self.data / 'SingletonLock').symlink_to('example-mac-%d' % p.pid)
        (self.data / 'SingletonSocket').symlink_to('/nowhere')
        other = (self.data / 'Other').stat().st_ino
        self.assertEqual(locks.holder(self.lock), p.pid)
        with self.dead(p.pid):
            self.assertEqual(locks.free(self.data, patience=0), 1)
        self.assertIsNone(locks.holder(self.lock))
        self.assertEqual((self.data / 'Default/Preferences').read_text(), '{"kept": true}')
        self.assertEqual((self.data / 'Other').stat().st_ino, other)
        self.assertFalse((self.data / 'SingletonLock').is_symlink() or (self.data / 'SingletonSocket').is_symlink())
        aside = [d.name for d in self.data.iterdir() if locks.SET_ASIDE.search(d.name)]
        self.assertEqual(len(aside), 1); self.assertTrue(aside[0].startswith('Default.locked-'))

    def test_a_running_codex_is_never_touched(self):
        p = self.child(HOLD_FCNTL, self.lock)
        before = self.lock.stat().st_ino
        with self.dead():
            self.assertEqual(locks.free(self.data, patience=0), 0)
        with self.dead(1):
            self.assertEqual(locks.free(self.data, patience=0), 0)
        self.assertEqual(self.lock.stat().st_ino, before)
        q = self.child(HOLD_FCNTL, self.data / 'Default/Preferences')
        (self.data / 'Default/LOCK').touch()
        r = self.child(HOLD_FCNTL, self.data / 'Default/LOCK')
        with self.dead(p.pid), self.assertRaisesRegex(RuntimeError, 'still open'):
            locks.free(self.data, patience=0)
        self.assertEqual(self.lock.stat().st_ino, before)

    def test_a_bad_copy_leaves_the_original_in_place(self):
        p = self.child(HOLD_FCNTL, self.lock)
        before = self.lock.stat().st_ino
        with self.dead(p.pid), patch.object(locks, 'contents', side_effect=[[1], [2]]), self.assertRaises(RuntimeError):
            locks.free(self.data, patience=0)
        self.assertEqual(self.lock.stat().st_ino, before)
        self.assertEqual(sorted(d.name for d in self.data.iterdir()), ['Default', 'Other'])

    def test_old_set_aside_folders_go_and_recent_ones_stay(self):
        old, new = self.data / 'Default.locked-20200101-010101', self.data / ('Default.locked-' + time.strftime('%Y%m%d'))
        for d in (old, new): d.mkdir()
        (self.data / 'Default.locked-99999999').mkdir()
        with self.dead():
            locks.free(self.data, patience=0)
        for _ in range(50):
            if not old.exists(): break
            time.sleep(0.05)
        self.assertFalse(old.exists()); self.assertTrue(new.is_dir())
        self.assertTrue((self.data / 'Default.locked-99999999').is_dir())

    def test_ready_means_that_this_copy_has_the_window_data(self):
        p = self.child(HOLD_FCNTL, self.lock)
        self.assertTrue(locks.ready(self.data, p.pid)); self.assertFalse(locks.ready(self.data, 1))
        self.lock.unlink()
        self.assertTrue(locks.ready(self.data, 1))  # Another layout: nothing to check, so no false alarm.

    def test_only_ended_codex_processes_count(self):
        table = ' 11 ?E   (ChatGPT)\n 12 ?Es  (Codex (Aperitif))\n 13 S    /Applications/ChatGPT.app/Contents/MacOS/ChatGPT\n 14 ?E   (Python)\n 15 U    /x/ChatGPT\n'
        with patch.object(locks.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, table, '')):
            self.assertEqual(locks.exiting(), {11, 12})


class HonestResultTests(Case):
    def handler(self):
        with patch.dict(os.environ, {'CODEX_ACCOUNTS_DIR': str(self.root / 'store')}):
            return OpenAI(ROOT / 'bin', self.root / 'home', holders=lambda *_: [])

    def test_a_switch_says_when_codex_did_not_open(self):
        handler = self.handler()
        with patch.object(handler, 'run', return_value='{}\nopened: yes'):
            self.assertEqual(handler.action('switch', 'work')['message'], 'Codex now uses work.')
        with patch.object(handler, 'run', return_value='{}\nopened: no'):
            self.assertIn('did not open properly. Choose Reopen Codex', handler.action('switch', 'work')['message'])

    def test_reopen_reports_what_happened(self):
        handler = self.handler()
        with patch.object(handler, 'run', return_value='opened: yes') as run:
            self.assertEqual(handler.action('reopen')['message'], 'Codex was reopened.')
        run.assert_called_once_with('reopen')
        with patch.object(handler, 'run', return_value='opened: no'), self.assertRaisesRegex(SafetyError, 'Restart this Mac'):
            handler.action('reopen')

    def test_a_mac_that_needs_a_restart_is_named(self):
        handler = self.handler()
        for out, frozen, says in (('dead: yes\nopened: yes', True, True), ('dead: yes\nopened: yes', False, False), ('opened: yes', True, False)):
            with self.subTest(out=out, frozen=frozen), patch.object(handler, 'run', return_value=out), \
                    patch('account_switcher.providers.openai.check_folder_moves', side_effect=Frozen() if frozen else None):
                for message in (handler.action('reopen')['message'], handler.action('switch', 'work')['message']):
                    self.assertEqual('Restart this Mac when you can' in message, says)

    def test_the_log_is_private_bounded_and_one_line_per_entry(self):
        common.log('first\nsecond')
        path = common.HOME / 'activity.log'
        self.assertTrue(path.read_text().endswith(' first second\n'))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.write_text('2026-01-01 00:00:00 old\n' * 10000)
        common.log('newest')
        self.assertLess(path.stat().st_size, common.LOG_LIMIT)
        self.assertTrue(path.read_text().endswith('newest\n'))

    def test_the_command_line_logs_changes_and_their_errors(self):
        env = dict(os.environ, HOME=str(self.root), CODEX_ACCOUNTS_DIR=str(self.root / 'store'))
        (self.root / '.ai-account-switcher').mkdir()
        r = subprocess.run(['/usr/bin/python3', str(ROOT / 'bin/account-switcher'), 'openai', 'remove', 'nobody'],
                           env=env, capture_output=True, text=True)
        self.assertIn('error', json.loads(r.stdout))
        text = (self.root / '.ai-account-switcher/activity.log').read_text()
        self.assertIn('start: openai remove nobody', text); self.assertIn('failed: openai remove nobody', text)


if __name__ == '__main__':
    unittest.main()
