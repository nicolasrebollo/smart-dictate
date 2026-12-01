"""Typing as you speak, the client's half: keeps what's on screen the same as the dictation's text.

The server sends the text as it changes (live.py). This remembers exactly what it has typed, and changes
the screen to match: Backspace over what's different at the end, then type the rest.

Backspace must never reach anything Dictate didn't type, so:

  - It only types in the window you started in. If you switch to another one (to press play, say), it
    waits, and catches up when you're back. When you stop, it goes back to that window to finish.
  - If you click or type in that window, the cursor may have moved. What's on screen by then is left as it
    is for good, and the words that follow go where the cursor is now.
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

log = logging.getLogger(__name__)

BATCH = 40  # characters per step: between steps it checks that you haven't switched windows or clicked
CLICK_SETTLE_S = 0.3  # after a click: wait to see which window it was in
TYPING_SETTLE_S = 0.7  # while you type: don't mix Dictate's words into yours
PASTE_SETTLE_S = 0.15  # a paste takes the app a moment; keys typed right after could overtake it


class Screen(Protocol):
    """What types (insert.py on Windows, insert_mac.py on the Mac)."""

    def window(self) -> Any: ...  # the window in front (Mac: the app)
    def clicks(self) -> int: ...  # a number that grows with every mouse click
    def can_type(self) -> bool: ...  # False: the window in front doesn't take keys from Dictate
    def type_text(self, text: str) -> None: ...
    def backspace(self, count: int) -> None: ...
    def insert(self, text: str, *, live: bool = False) -> Any: ...  # paste
    def bring_back(self, window: Any) -> bool: ...
    def copy(self, text: str) -> None: ...


def common_length(a: str, b: str) -> int:
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[lo:mid] == b[lo:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def find_place(old: str, new: str, pos: int) -> int:
    """Where position `pos` of `old` is in `new`, an edited version of it: the place after the same words."""
    same = common_length(old, new)
    if pos <= same:
        return pos
    limit = min(len(old), len(new)) - same
    end = min(common_length(old[same:][::-1], new[same:][::-1]), limit)
    if 0 < len(old) - pos <= end:  # (at the very end of `old`, what follows in `new` may be new words)
        return len(new) - (len(old) - pos)
    while same > 0 and not old[same - 1].isspace():  # back to the start of the word that differs
        same -= 1
    old_words = [(m.group().casefold().strip(".,!?…;:"), m.end()) for m in re.finditer(r"\S+", old[same:])]
    new_words = [(m.group().casefold().strip(".,!?…;:"), m.end()) for m in re.finditer(r"\S+", new[same:])]
    before = sum(1 for _, e in old_words if same + e <= pos)
    if before < len(old_words) and any(not c.isspace() for c in old[_end(old_words, before, same) : pos]):
        before += 1  # in the middle of a word: after that word
    matcher = difflib.SequenceMatcher(None, [w for w, _ in old_words], [w for w, _ in new_words], autojunk=False)
    after = 0
    for _, i1, i2, j1, j2 in matcher.get_opcodes():
        if i1 < before <= i2:
            whole = before == i2 and i2 < len(old_words)  # (at the end, part of the new words may be new)
            after = j2 if whole else min(j1 + (before - i1), j2)
    return _end(new_words, after, same)


def _end(words: list[tuple[str, int]], count: int, start: int) -> int:
    return start + words[count - 1][1] if count else start


class LiveTyper:
    """begin(), then update() as the text changes, then finish() or stop(). Types on a thread of its own."""

    def __init__(
        self,
        screen: Screen,
        *,
        on_waiting: Callable[[bool], None] = lambda waiting: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.screen = screen
        self.on_waiting = on_waiting  # told when it waits for you to come back to the window, and when you do
        self._clock = clock
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self.active = False
        self.target = ""  # the whole text of the dictation, as it should be
        self._base = 0  # the text before here is on screen for good
        self._shown = ""  # what was typed after that: it ends at the cursor, so it can be changed
        self._home: Any = None  # the window being typed in
        self._waiting = False
        self._finishing = False
        self._outcome = ""
        self._clicks = 0
        self._clicked_at: float | None = None
        self._quiet_until = 0.0

    @property
    def typed(self) -> bool:
        return bool(self._base or self._shown)

    # -- what the client calls --------------------------------------------------------------------------
    def begin(self, home: Any) -> None:
        with self._cv:
            self.target, self._shown, self._base = "", "", 0
            self._home = home
            self._waiting = self._finishing = False
            self._outcome, self._clicked_at, self._quiet_until = "", None, 0.0
            self._clicks = self.screen.clicks()
            self.active = self.screen.can_type()
            if not self.active:
                self._outcome = "stopped"
                log.info("this window doesn't take keys from Dictate: no typing as you speak here")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="live-typing", daemon=True)
                self._thread.start()
            self._cv.notify_all()

    def update(self, at: int, text: str) -> None:
        """Everything from character `at` on is now `text`."""
        with self._cv:
            if not self.active or not 0 <= at <= len(self.target):
                return
            self._set(self.target[:at] + text)

    def touched(self) -> None:
        """You pressed a key (not one of Dictate's)."""
        if not self.active or self.screen.window() != self._home:
            return
        with self._cv:
            self._quiet_until = self._clock() + TYPING_SETTLE_S
            self._freeze()

    def finish(self, text: str, timeout_s: float = 20.0) -> str:
        """Make the screen show `text`, the final version, and stop. Returns "done", "clipboard" (the
        window is gone or won't come back: the rest is on the clipboard), "unfinished" (something went wrong
        part-way) or "stopped" (it never typed anything: there was nothing to keep up to date)."""
        return self._finish(text, timeout_s)

    def erase(self, timeout_s: float = 20.0) -> None:
        """Take back what was typed, as far as that's safe, and stop."""
        with self._cv:
            text = self.target[: self._base]
        self._finish(text, timeout_s)

    def stop(self) -> None:
        """Stop, and leave what's on screen as it is."""
        with self._cv:
            self._end("stopped")

    # -- inside ---------------------------------------------------------------------------------------------
    def _set(self, text: str) -> None:  # (with the lock held, like the methods below)
        if self._base and self.target[: self._base] != text[: self._base]:
            self._base = find_place(self.target, text, self._base)
        self.target = text
        self._cv.notify_all()

    def _freeze(self) -> None:
        """The cursor may have moved: what's been typed stays as it is."""
        if not self._shown:
            return
        rest = self.target[self._base :]
        self._base += find_place(self._shown, rest, len(self._shown))
        self._shown = ""

    def _finish(self, text: str, timeout_s: float) -> str:
        with self._cv:
            if not self.active:
                return self._outcome or "stopped"
            self._set(text)
            self._finishing = True
            self._cv.notify_all()
            if not self._cv.wait_for(lambda: not self.active, timeout=timeout_s):
                log.warning("typing the end of the dictation took too long")
                self._end("unfinished")
            return self._outcome

    def _end(self, outcome: str) -> None:
        self.active = self._finishing = False
        self._outcome = outcome
        self._set_waiting(False)
        self._cv.notify_all()

    def _set_waiting(self, waiting: bool) -> None:
        if waiting != self._waiting:
            self._waiting = waiting
            threading.Thread(target=self.on_waiting, args=(waiting,), daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self.active)
                try:
                    pause = self._step()
                except Exception:
                    log.exception("typing as you speak failed")
                    self._end("unfinished")
                    continue
            time.sleep(pause)  # (with the lock free: updates can come in)

    def _step(self) -> float:
        """Do a little (at most one batch of keys). Returns how long to wait before the next step."""
        now = self._clock()
        clicks = self.screen.clicks()
        if clicks != self._clicks:
            self._clicks, self._clicked_at = clicks, now
        front = self.screen.window()
        if self._clicked_at is not None:
            if now - self._clicked_at < CLICK_SETTLE_S:
                return 0.015
            self._clicked_at = None
            if front == self._home:  # (a click elsewhere doesn't move the cursor here)
                self._freeze()
        wanted = self.target[self._base :]
        if wanted == self._shown:
            if self._finishing:
                self._end("done")
            return 0.015
        if front != self._home:
            if not self._finishing:
                self._set_waiting(True)
                return 0.05
            if not self.screen.bring_back(self._home):
                if rest := wanted[common_length(wanted, self._shown) :].strip():
                    self.screen.copy(rest)
                self._end("clipboard" if rest else "done")
            return 0.05
        self._set_waiting(False)
        if now < self._quiet_until:
            return 0.02

        same = common_length(wanted, self._shown)
        if extra := len(self._shown) - same:
            count = min(extra, BATCH)
            self.screen.backspace(count)
            self._shown = self._shown[:-count]
            return 0.008
        rest = wanted[same:]
        if "\n" in rest[:BATCH] or (self._finishing and len(rest) > 200):
            # Enter would send the message in a chat, and Shift+Enter runs code in some editors: paste it
            self.screen.insert(rest, live=True)
            self._shown += rest
            return PASTE_SETTLE_S
        piece = rest[:BATCH]
        if len(rest) > BATCH and " " in piece[1:]:
            piece = piece[: piece.rindex(" ")]  # whole words, in case you click somewhere else now
        self.screen.type_text(piece)
        self._shown += piece
        return 0.008
