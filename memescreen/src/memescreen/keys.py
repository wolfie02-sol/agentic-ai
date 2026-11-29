"""Keyboard shortcuts for the live dashboard.

  a-z      copy that card's contract address
  A-Z      open that card's chart in the browser
  space    pause / resume the screen (so the letters stay put while you choose)
  q        quit

Reads single key presses without Enter (raw mode on macOS/Linux, msvcrt on Windows)
and always puts the terminal back the way it was.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from typing import Callable

LABELS = "abcdefghijklmnoprstuvwxyz"  # no "q": that one quits


def copy_to_clipboard(text: str) -> bool:
    """Copy using the system's clipboard tool, or the terminal itself (OSC 52) as a fallback."""
    candidates = [["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    if os.name == "nt":
        candidates = [["clip"]]
    for cmd in candidates:
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode(), check=True, timeout=3,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    try:  # many terminals (iTerm2, kitty, WezTerm, Windows Terminal) accept this escape code
        sys.stdout.write("\x1b]52;c;" + base64.b64encode(text.encode()).decode() + "\x07")
        sys.stdout.flush()
        return True
    except OSError:
        return False


def chart_url(mint: str, migrated: bool) -> str:
    return f"https://dexscreener.com/solana/{mint}" if migrated else f"https://pump.fun/coin/{mint}"


def open_chart(mint: str, migrated: bool) -> None:
    try:
        webbrowser.open(chart_url(mint, migrated), new=2)
    except webbrowser.Error:
        pass


class KeyReader(threading.Thread):
    """Calls on_key(char) for each key press until stopped."""

    def __init__(self, on_key: Callable[[str], None]) -> None:
        super().__init__(daemon=True, name="keys")
        self.on_key = on_key
        self._stop = threading.Event()
        self._saved = None

    def stop(self) -> None:
        self._stop.set()
        self._restore()

    def run(self) -> None:
        if os.name == "nt":
            self._run_windows()
        else:
            self._run_unix()

    def _run_windows(self) -> None:
        import msvcrt
        import time

        while not self._stop.is_set():
            if msvcrt.kbhit():
                self.on_key(msvcrt.getwch())
            else:
                time.sleep(0.05)

    def _run_unix(self) -> None:
        import select
        import termios
        import tty

        if not sys.stdin.isatty():
            return
        fd = sys.stdin.fileno()
        self._saved = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while not self._stop.is_set():
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    ch = os.read(fd, 1).decode(errors="ignore")
                    if ch:
                        self.on_key(ch)
        finally:
            self._restore()

    def _restore(self) -> None:
        if self._saved is not None and os.name != "nt":
            import termios

            try:
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._saved)
            except (termios.error, OSError, ValueError):
                pass
            self._saved = None
