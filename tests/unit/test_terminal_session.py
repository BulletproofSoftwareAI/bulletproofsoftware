"""bp-terminal-session, the Terminal page's one lasting session (the owner's ruling 46): the real
program on real pseudo-terminals, its folder and its shell replaced. ttyd's part (start the program
for a socket, SIGHUP when the socket closes) is played here."""
import fcntl
import importlib.util
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

PROGRAM = (Path(__file__).resolve().parents[2] / "images/workspace/rootfs/opt/bp/libexec"
           / "bp-terminal-session")
DRIVER = """
import fcntl, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)      # as ttyd's forkpty does
from importlib.machinery import SourceFileLoader
import importlib.util
sys.dont_write_bytecode = True
loader = SourceFileLoader("bts", sys.argv[1])
bts = importlib.util.module_from_spec(importlib.util.spec_from_loader("bts", loader))
loader.exec_module(bts)
bts.DIR, bts.ARGV = sys.argv[2], ["/bin/bash", "--norc", "--noprofile"]
bts.STUCK_S, bts.SYNC_S = float(sys.argv[3]), 2
exec(sys.argv[4])
sys.argv = ["bp-terminal-session"]
sys.exit(bts.main())
"""


def module():
    loader = SourceFileLoader("bp_terminal_session", str(PROGRAM))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.dont_write_bytecode = True
    loader.exec_module(mod)
    return mod


def numbers(seen: bytes) -> list[bytes]:
    """The lines that are one number; bash's own sequences can stand before the first. A macOS
    terminal whose buffer is full writes the CR of a line's end twice, without this program too."""
    return re.findall(rb"(?<=[\r\n])(\d+)\r+\n", seen)


class Tab:
    """One page: the program on a terminal of its own, whose end answers SYNC as a browser does."""

    def __init__(self, folder: str, rows: int = 30, cols: int = 100, answers: bool = True,
                 stuck_s: float = 30, patch: str = ""):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.proc = subprocess.Popen(
            [sys.executable, "-c", DRIVER, str(PROGRAM), folder, str(stuck_s), patch],
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            env={"PATH": "/usr/bin:/bin", "PS1": "$ ", "TERM": "xterm-256color"})
        os.close(slave)
        self.seen, self.answers = b"", answers

    def _read(self, wait_s: float) -> bool:
        if not select.select([self.master], [], [], wait_s)[0]:
            return True
        try:
            data = os.read(self.master, 65536)
        except OSError:
            return False
        before = self.seen.count(b"\x1b[5n")
        self.seen += data
        if self.answers and self.seen.count(b"\x1b[5n") > before:
            os.write(self.master, b"\x1b[?62;22c\x1b[0n")   # an old query's answer, then SYNC's
        return bool(data)

    def until(self, pattern: bytes, timeout_s: float = 15) -> re.Match:
        end = time.monotonic() + timeout_s
        while True:
            found = re.search(pattern, self.seen)
            if found:
                return found
            assert time.monotonic() < end and self._read(0.5), (pattern, self.seen[-800:])

    def type(self, text: str) -> None:
        os.write(self.master, text.encode())

    def drop(self) -> None:
        """What ttyd does when the socket closes."""
        self.proc.send_signal(signal.SIGHUP)
        self.proc.wait(10)
        os.close(self.master)

    def gone(self, timeout_s: float = 15) -> None:
        end = time.monotonic() + timeout_s
        while self.proc.poll() is None:
            assert time.monotonic() < end, "the page was not sent away"
            self._read(0.2)


@pytest.fixture
def folder():
    # Short: a Unix socket's path holds about 100 characters.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="bpt-") as top:
        path = f"{top}/s"
        yield path
        # What is left names this folder on its command line; its shell gets SIGHUP.
        subprocess.run(["pkill", "-KILL", "-f", path], check=False)


def test_a_job_and_the_shell_outlive_the_page_and_the_next_one_returns(folder, tmp_path):
    one = Tab(folder)
    one.type(f"KEPT=yes; (sleep 2; echo done > {tmp_path}/job) & echo pid=$$.\r")
    pid = one.until(rb"pid=(\d+)\.")[1]
    one.drop()
    time.sleep(3)
    assert (tmp_path / "job").read_text() == "done\n"
    two = Tab(folder)
    two.until(rb"pid=" + pid)          # the old output is there again
    two.until(rb"\x1b\[5n")
    two.type("echo again=$KEPT:$$.\r")
    two.until(rb"again=yes:" + pid + rb"\.")
    assert b"62;22c" not in two.seen.split(b"\x1b[5n")[-1], "an old query's answer was typed"


def test_every_line_of_fast_output_reaches_the_page_and_the_next_page(folder):
    one = Tab(folder)
    one.type("seq 1 5000; echo end=$((40+2))\r")
    one.until(rb"end=42")
    want = [str(n).encode() for n in range(1, 5001)]
    assert numbers(one.seen) == want
    one.drop()
    two = Tab(folder)
    two.until(rb"end=42")
    assert numbers(two.seen) == want


def test_output_made_while_no_page_was_there_is_shown_to_the_next(folder):
    one = Tab(folder)
    one.type("(sleep 1; echo late=$((40+2))) & echo up=$((40+2))\r")
    one.until(rb"up=42")
    one.drop()
    time.sleep(2)
    Tab(folder).until(rb"late=42")


def test_a_second_page_takes_the_session_and_the_first_is_sent_away(folder):
    one = Tab(folder)
    one.type("echo pid=$$.\r")
    pid = one.until(rb"pid=(\d+)\.")[1]
    two = Tab(folder)
    one.gone()
    two.until(rb"\x1b\[5n")
    two.type("echo now=$$.\r")
    two.until(rb"now=" + pid + rb"\.")


def test_exit_ends_the_session_and_the_next_page_has_a_new_shell(folder):
    one = Tab(folder)
    one.type("echo pid=$$.\r")
    pid = one.until(rb"pid=(\d+)\.")[1]
    one.type("echo last=$((40+2)); exit\r")
    one.gone()
    assert b"last=42" in one.seen
    assert not os.path.exists(f"{folder}/socket")
    two = Tab(folder)
    two.type("echo pid=$$.\r")
    assert two.until(rb"pid=(\d+)\.")[1] != pid
    assert b"last=42" not in two.seen


def test_exit_ends_the_page_although_a_job_still_holds_the_terminal(folder):
    one = Tab(folder)
    one.type("(trap '' HUP; sleep 20) & exit\r")
    one.gone(8)


def test_the_window_follows_the_page(folder):
    one = Tab(folder, rows=30, cols=100)
    one.type("stty size\r")
    one.until(rb"30 100")
    fcntl.ioctl(one.master, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 61, 0, 0))
    time.sleep(0.5)
    one.type("stty size\r")
    one.until(rb"20 61")
    one.drop()
    two = Tab(folder, rows=41, cols=77)
    two.until(rb"\x1b\[5n")
    two.type("stty size\r")
    two.until(rb"41 77")


def test_a_page_that_never_answers_can_type_after_the_wait(folder):
    Tab(folder).until(rb"\$ ")
    two = Tab(folder, answers=False)
    two.until(rb"\x1b\[5n")
    two.type("echo no=$((40+1))\r")
    time.sleep(2.5)
    two.type("echo yes=$((40+2))\r")
    two.until(rb"yes=42")
    assert b"no=41" not in two.seen


def test_a_page_that_takes_nothing_does_not_hold_up_the_job(folder, tmp_path):
    one = Tab(folder, stuck_s=2)
    one.until(rb"\$ ")
    one.type(f"seq 1 300000; echo done > {tmp_path}/job\r")
    end = time.monotonic() + 25        # nothing is read from this page: a dead connection
    while not (tmp_path / "job").exists():
        assert time.monotonic() < end, "the dead page held up the job"
        time.sleep(0.2)


def test_a_long_paste_passes_whole_while_its_echo_comes_back(folder, tmp_path):
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type(f"stty raw -echo; echo ready=$((40+2)); head -c 1500000 | tee {tmp_path}/got; "
             "stty sane; echo end=$((40+2))\r")
    one.until(rb"ready=42")
    paste, sent, end = b"0123456789abcde" * 100000, 0, time.monotonic() + 25
    os.set_blocking(one.master, False)
    while sent < len(paste):
        assert time.monotonic() < end, f"stopped after {sent} bytes"
        try:
            sent += os.write(one.master, paste[sent:sent + 4096])
        except BlockingIOError:
            pass
        one._read(0)
    one.until(rb"end=42")
    assert (tmp_path / "got").read_bytes() == paste


@pytest.mark.parametrize("size", [6000, 700000])
def test_a_paste_that_nothing_reads_locks_nobody_out(folder, size):
    """Review 2, M1: every later page stayed blank, and Ctrl-C did nothing."""
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type("echo here=$((40+2)); sleep 1000\r")
    one.until(rb"here=42")
    time.sleep(0.5)
    paste, sent, end = b"pasted by mistake\n" * (size // 18), 0, time.monotonic() + 20
    os.set_blocking(one.master, False)
    while sent < len(paste):
        assert time.monotonic() < end
        try:
            sent += os.write(one.master, paste[sent:sent + 4096])
        except BlockingIOError:
            one._read(0.01)
    one.drop()
    two = Tab(folder)
    two.until(rb"here=42")
    two.until(rb"\x1b\[5n")
    time.sleep(0.5)
    two.type("\x03")
    time.sleep(1)
    two.type("echo free=$((40+2))\r")
    two.until(rb"free=42")


def test_ctrl_c_passes_a_paste_on_the_same_page(folder):
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type("sleep 1000\r")
    time.sleep(0.5)
    os.set_blocking(one.master, False)
    paste, sent, end = b"pasted by mistake\n" * 30000, 0, time.monotonic() + 20
    while sent < len(paste):
        assert time.monotonic() < end
        try:
            sent += os.write(one.master, paste[sent:sent + 4096])
        except BlockingIOError:
            one._read(0.01)
    one.type("\x03")
    time.sleep(1)
    one.type("echo free=$((40+2))\r")
    one.until(rb"free=42")


def test_a_program_sees_a_real_change_of_size_when_a_page_joins(folder):
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type("trap 'echo size=$(stty size).' WINCH; echo set=$((40+2))\r")
    one.until(rb"set=42")
    one.drop()
    two = Tab(folder)
    two.until(rb"\x1b\[5n")
    time.sleep(1)
    two.type("\r")
    two.until(rb"size=[^.]*\.")
    two.type("stty size\r")
    two.until(rb"30 100")


def test_the_changed_size_lasts_long_enough_to_be_noticed(folder, tmp_path):
    """Review 3, 1: the page's second word on its size ended it after a millisecond."""
    watch = tmp_path / "watch.py"
    watch.write_text("import os, time\nn = 0\nprint('up=%d' % 42, flush=True)\n"
                     "end = time.monotonic() + 15\n"
                     "while n < 10 and time.monotonic() < end:\n"
                     "    n += os.get_terminal_size().lines == 29\n    time.sleep(0.01)\n"
                     "print('small=%d.' % n)\n")
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type(f"{sys.executable} {watch}\r")
    one.until(rb"up=42")
    one.drop()
    two = Tab(folder)
    two.until(rb"small=10\.", 10)
    time.sleep(0.5)                    # and then it is the page's own again
    two.type("stty size\r")
    two.until(rb"30 100")


def test_a_size_that_the_shell_puts_back_is_set_again(folder):
    """bash reads and writes the size before each prompt; a change in between was undone."""
    one = Tab(folder, rows=30, cols=100)
    one.type("sh -c 'trap \"trap - WINCH; stty rows 30 cols 100; echo back=\\$((40+2))\" WINCH; "
             "echo ready=$((40+2)); for i in $(seq 30); do sleep 0.05; done'; stty size\r")
    one.until(rb"ready=42")
    fcntl.ioctl(one.master, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 61, 0, 0))
    one.until(rb"back=42")
    one.until(rb"\n(?:20 61|30 100)\r")
    assert re.search(rb"\n20 61\r", one.seen)


def test_a_page_that_never_answers_can_type_while_output_flows(folder):
    """Review 3, 2: every byte sent to it began the wait for its answer again."""
    one = Tab(folder)
    one.until(rb"\$ ")
    one.type("for i in $(seq 100); do echo tick; sleep 0.1; done &\r")
    one.until(rb"tick\r+\n")
    one.drop()
    two = Tab(folder, answers=False)
    two.until(rb"\x1b\[5n")
    end = time.monotonic() + 3.5
    while time.monotonic() < end:
        two._read(0.1)
    two.type("echo free=$((40+2))\r")
    two.until(rb"free=42")


def test_a_holder_that_fails_gives_a_plain_shell_and_says_so(folder):
    one = Tab(folder, patch="def no(): raise OSError('no terminal left')\nbts.pty.openpty = no")
    one.until(rb"bp-terminal-session: the lasting session cannot be opened")
    one.type("echo up=$((40+2)); exit\r")
    one.until(rb"up=42")
    one.gone()
    assert not os.path.exists(f"{folder}/socket")


def test_a_page_that_joins_at_the_exit_gets_a_shell(folder):
    for wait_s in (0, 0.01, 0.02, 0.04, 0.08):
        one = Tab(folder)
        one.until(rb"\$ ")
        one._read(0.3)
        one.type("exit\r")
        time.sleep(wait_s)
        two = Tab(folder)
        two.until(rb"\$ ")
        for _ in range(5):
            two._read(0.1)
        if two.proc.poll() is None:
            two.type("echo up=$((40+2))\r")
            two.until(rb"up=42")
            two.type("exit\r")
            two.gone()


def test_two_pages_that_come_together_share_one_shell(folder):
    tabs = [Tab(folder) for _ in range(4)]
    time.sleep(2)
    left = [t for t in tabs if t.proc.poll() is None]
    assert len(left) == 1
    for _ in range(10):
        left[0]._read(0.1)       # the old output, and the answer to the holder's query
    left[0].type("echo one=$((40+2))\r")
    left[0].until(rb"one=42")


def test_a_killed_holders_socket_is_replaced(folder):
    os.mkdir(folder, 0o700)
    import socket
    dead = socket.socket(socket.AF_UNIX)
    dead.bind(f"{folder}/socket")
    dead.close()
    one = Tab(folder)
    one.type("echo up=$((40+2))\r")
    one.until(rb"up=42")


def test_a_folder_that_is_not_ours_alone_gives_a_plain_shell_and_says_so(folder):
    os.mkdir(folder)
    os.chmod(folder, 0o755)
    one = Tab(folder)
    one.until(rb"bp-terminal-session: the lasting session cannot be opened")
    one.type("echo up=$((40+2)); exit\r")
    one.until(rb"up=42")
    one.gone()
    assert not os.path.exists(f"{folder}/socket")


def test_the_shell_has_its_signals_at_their_defaults(folder):
    one = Tab(folder)
    one.type("(yes | head -c 1 >/dev/null; echo st=${PIPESTATUS[0]}.)\r")
    one.until(rb"st=141\.")


def test_kept_output_remembers_modes_and_forgets_what_was_erased():
    bts = module()
    kept = bts.Kept(limit=200)
    kept.add(b"\x1b[?1049;25h\x1b[?2004h\x1b[?25l")
    for n in range(100):
        kept.add(b"line %d\r\n" % n)
    out = kept.replay()
    assert out.startswith(b"\x1b[?1049h\x1b[?2004h\x1b[?25l")
    assert out.endswith(b"line 99\r\n") and len(kept.buf) <= 400
    assert b"line 0\r\n" not in out and re.search(rb"25l(line \d+)\r\n", out)
    kept.add(b"kept\x1b[3J")                  # the scrollback only: the screen is still there
    assert kept.replay().endswith(b"kept\x1b[3J")
    kept.add(b"secret\x1b[H\x1b[2J\x1b[3")
    kept.add(b"J$ ")
    assert kept.replay() == b"\x1b[?1049h\x1b[?2004h\x1b[?25l$ "
    kept.add(b"\x1bcnew")
    assert kept.replay() == b"new"


def test_old_queries_are_not_sent_again():
    kept = module().Kept()
    kept.add(b"a\x1b[5nb\x1b[6n\x1b[?6nc\x1b[c\x1b[>0c\x1b[0md\x1b[>4;1m")
    assert kept.replay() == b"abc\x1b[0md\x1b[>4;1m"


def test_a_cut_without_a_line_end_is_between_two_characters():
    kept = module().Kept(limit=100)
    for _ in range(5):
        kept.add("x€€€€€€€€€€€€€€€€".encode())
    kept.replay().decode()


def test_a_message_that_is_too_long_is_refused():
    bts = module()
    assert list(bts.messages(bytearray(bts.message(b"d", b"ab") + b"w\0"))) == [(b"d", b"ab")]
    with pytest.raises(ValueError):
        list(bts.messages(bytearray(b"d\xff\xff\xff\xff")))
