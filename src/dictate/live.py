"""Typing as you speak, the server's half: it knows everything that's been said and what's on screen.

The text of a dictation is made of three parts, from finished to rough:

  cleaned chunks   a few sentences each, already through the AI cleanup
  rough phrases    transcribed, formatted by rules only (the next chunk to be cleaned)
  the open phrase  what's being said right now: a fresh guess several times a second

Every change is sent as (at, text): "everything from character `at` on is now `text`". The client keeps
the same text and changes what's on screen to match (typer.py).

The AI cleanup runs in the background, one chunk at a time, on about a message's worth of finished
sentences (or whatever has been waiting a while). It prefers to stop where the next sentence can't change
the one before ("No wait, Wednesday"), but never waits for that longer than `max_words`: continuous
speech (a video, a call) often has no such place for minutes. When the dictation ends, the last stretch,
including chunks that were already cleaned, goes through the cleanup once more as one piece.
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Container
from dataclasses import dataclass

from dictate.cleanup.formatter import ABBREVIATIONS
from dictate.cleanup.incremental import _Rules, join_chunks, rules_for, safe_boundary
from dictate.pipeline import Pipeline, PipelineResult
from dictate.timing import Timings

log = logging.getLogger(__name__)


def common_length(a: str, b: str) -> int:
    """How many characters `a` and `b` share at the start (fast on long texts)."""
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[lo:mid] == b[lo:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def append(whole: str, piece: str) -> str:
    """join_chunks([whole, piece]) without going through all of a long text again (only its end matters)."""
    return whole[:-600] + join_chunks([whole[-600:], piece])


def count_words(text: str) -> int:
    return len(text.split())


def _bare(word: str) -> str:
    return re.sub(r"[^\w]", "", word).casefold()


def settle(shown: list[str], guess: list[str]) -> list[str]:
    """The next words to show for the open phrase. Words already shown keep their spelling while only
    their capitals or punctuation change from guess to guess, and aren't taken back just because a guess
    came out shorter: otherwise the screen would flicker. A different word further back than the last few
    waits for the finished phrase, which replaces them all: retyping everything after it each time the
    guesses disagree would be much worse."""
    n = 0
    while n < len(shown) and n < len(guess) and _bare(shown[n]) == _bare(guess[n]):
        n += 1
    if n == len(guess):
        return shown
    if n < len(shown) - 3:
        a, b = [_bare(w) for w in shown[n:]], [_bare(w) for w in guess[n:]]
        same = [m for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size > 1]
        if same:
            m = same[-1]
            return shown[: n + m.a + m.size] + guess[n + m.b + m.size :]
    return shown[:n] + guess[n:]


OVERLAP_WORDS = 7  # overlapping audio holds fewer words than this


def shared_words(before: str, after: str) -> tuple[int, int] | None:
    """`after` repeats the end of `before` (the audio overlaps), except for the words that were cut in two at
    either edge. Returns (words to drop from the end of `before`, from the start of `after`), or None if
    they don't seem to share any."""
    a, b = before.split()[-OVERLAP_WORDS:], after.split()[:OVERLAP_WORDS]
    bare_a, bare_b = [_bare(w) for w in a], [_bare(w) for w in b]
    m = difflib.SequenceMatcher(None, bare_a, bare_b, autojunk=False).find_longest_match()
    if m.size == 0 or (m.size == 1 and len(bare_a[m.a]) < 4):  # one short word could be a coincidence
        return None
    return len(a) - (m.a + m.size), m.b + m.size


def guess_words(text: str, complete: bool) -> list[str]:
    """The words of a guess that are worth showing. While someone is mid-sentence the last word may be
    half-heard, and the final full stop is only there because the audio stops."""
    words = text.split()
    if not complete:
        words = words[:-1]
    if words:
        words[-1] = words[-1].rstrip(".,!?…;:")
    return [w for w in words if w]


_SENTENCE_END = re.compile(r"[.!?…][\"'”’»)\]]*\s+")


def sentence_ends(text: str, language: str) -> list[int]:
    """Where each sentence but the last ends (character positions). "Dr. Smith" isn't an end."""
    abbreviations = ABBREVIATIONS.get(language, set())
    ends = []
    for m in _SENTENCE_END.finditer(text):
        word = text[: m.start() + 1].split()[-1].lower()
        if word in abbreviations or re.fullmatch(r"[^\W\d_]\.", word):
            continue
        if m.end() < len(text):
            ends.append(m.end())
    return ends


def cut_point(text: str, rules: _Rules, language: str, *, min_words: int, max_words: int, due: bool) -> int:
    """How much of `text` (from its start) to clean now; 0 for nothing yet."""
    ends = sentence_ends(text, language)
    safe = any_end = start = 0
    for i, end in enumerate(ends):
        if any_end and count_words(text[:end]) > max_words:
            break
        following = text[end : ends[i + 1] if i + 1 < len(ends) else len(text)]
        any_end = end
        if safe_boundary(text[start:end], following, rules):
            safe = end
        start = end
    if safe and (due or count_words(text[:safe]) >= min_words):
        return safe
    if count_words(text) <= max_words + max_words // 4:
        return 0
    cut = safe or any_end  # no ideal place, but waiting longer would leave it all uncleaned
    if cut and count_words(text[:cut]) <= max_words * 2:
        return cut
    return list(re.finditer(r"\S+\s*", text))[max_words - 1].end()  # no sentence in sight: between two words


@dataclass
class Chunk:
    raw: str
    text: str = ""
    used_llm: bool = False


class LiveText:
    """One dictation. commit() and guess() come from the speech recognition threads."""

    def __init__(
        self,
        pipeline: Pipeline,
        send: Callable[[int, str], None],
        *,
        min_words: int = 30,
        max_words: int = 80,
        clean_after_s: float = 12.0,
        final_words: int = 120,
        finish_budget_s: float = 8.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.pipeline = pipeline
        self.language = pipeline.cfg.asr.language
        self.rules = rules_for(self.language)
        self.min_words, self.max_words, self.clean_after_s = min_words, max_words, clean_after_s
        self.final_words = final_words  # the final cleanup covers at most this much (0: only what's new)
        self.finish_budget_s = finish_budget_s
        self._send = send
        self._clock = clock
        self._cv = threading.Condition()
        self._head = ""  # cleaned text too far back for the final cleanup
        self._recent: deque[Chunk] = deque()  # cleaned chunks the final cleanup may redo
        self._cleaned = ""  # head + recent, joined
        self._cleaning: Chunk | None = None  # being cleaned right now
        self._pending = ""  # finished phrases waiting for the cleanup
        self._pending_since = 0.0
        self._phrase = 0  # how many phrases are finished, which is also the open phrase's number
        self._guess: list[str] = []
        self._said = ""  # the last words of the finished phrases
        self.overlaps: Container[int] = ()  # the phrases whose start repeats the one before (streaming.py)
        self._sent = ""
        self._closed = False

    # -- from the speech recognition ------------------------------------------------------------------
    def commit(self, index: int, text: str) -> None:
        """Phrase `index` is finished: `text` replaces the guesses at it."""
        with self._cv:
            if self._closed:
                return
            if text.strip():
                if not self._pending:
                    self._pending_since = self._clock()
                self._pending = self._joined(index, text)
                self._said = " ".join(f"{self._said} {text}".split()[-OVERLAP_WORDS:])
            self._phrase, self._guess = index + 1, []
            self._clean_more()
            self._publish()

    def guess(self, index: int, text: str, complete: bool) -> None:
        """A guess at the open phrase so far (`complete`: there's a pause, so the last word is whole)."""
        with self._cv:
            if self._closed or index != self._phrase:
                return  # it's about a phrase that has finished since
            self._guess = settle(self._guess, guess_words(text, complete))
            self._clean_more()
            self._publish()

    def _joined(self, index: int, text: str, *, unsure: bool = False) -> str:
        """The waiting text followed by phrase `index`, without the words it repeats. (`unsure`: with no such
        words found yet, leave it out: it probably hasn't got past them.)"""
        words = text.split()
        pending = self._pending.split()
        if index in self.overlaps:
            if (shared := shared_words(self._said, text)) is not None:
                drop, skip = min(shared[0], len(pending)), shared[1]
                pending, words = pending[: len(pending) - drop], words[skip:]
                if pending:  # the full stop was only there because the audio ended
                    pending[-1] = pending[-1].rstrip(".") if words else pending[-1]
            elif unsure and len(words) < OVERLAP_WORDS:
                words = []
        return " ".join([*pending, *words])

    def _publish(self) -> None:  # (with the lock held, so changes are sent in order)
        waiting = [
            self._cleaning.raw if self._cleaning else "",
            self._joined(self._phrase, " ".join(self._guess), unsure=True) if self._guess else self._pending,
        ]
        whole = append(self._cleaned, self.pipeline.rough(" ".join(x for x in waiting if x)))
        at = common_length(self._sent, whole)
        if at == len(whole) == len(self._sent):
            return
        self._sent = whole
        try:
            self._send(at, whole[at:])
        except Exception:
            log.debug("couldn't send a live update", exc_info=True)

    # -- the cleanup while speaking ---------------------------------------------------------------------
    def _clean_more(self) -> None:  # (with the lock held)
        if self._cleaning is not None or self._closed or not self._pending:
            return
        due = self._clock() - self._pending_since >= self.clean_after_s
        cut = cut_point(
            self._pending, self.rules, self.language, min_words=self.min_words, max_words=self.max_words, due=due
        )
        if not cut:
            return
        chunk = Chunk(self._pending[:cut].strip())
        self._pending = self._pending[cut:].strip()
        self._pending_since = self._clock()
        self._cleaning = chunk
        threading.Thread(target=self._clean, args=(chunk,), name="live-cleanup", daemon=True).start()

    def _clean(self, chunk: Chunk) -> None:
        cleaned = Chunk(chunk.raw)
        self._clean_into(cleaned)
        with self._cv:
            if self._cleaning is not chunk:
                return  # the dictation ended without waiting for this one, or was cancelled
            self._cleaning = None
            self._recent.append(cleaned)
            self._cleaned = append(self._cleaned, cleaned.text)
            while self._recent and sum(count_words(c.raw) for c in self._recent) > self.final_words:
                self._head = append(self._head, self._recent.popleft().text)
            self._cv.notify_all()
            if not self._closed:
                self._clean_more()
                self._publish()

    def _clean_into(self, chunk: Chunk, *, raw: bool = False, last: bool = False) -> PipelineResult | None:
        try:
            res = self.pipeline.clean_text(chunk.raw, raw=raw)
        except Exception:
            log.exception("live cleanup failed")
            chunk.text = self.pipeline.rough(chunk.raw)
            return None
        chunk.text, chunk.used_llm = res.text, res.used_llm
        if not last and chunk.text.endswith(".") and not re.search(r"[.!?…:;]\W*$", chunk.raw):
            chunk.text = chunk.text[:-1]  # it was cut mid-sentence: the sentence goes on in the next chunk
        return res

    # -- the end ------------------------------------------------------------------------------------------
    def finish(self, final: str, *, raw: bool = False, timings: Timings | None = None) -> PipelineResult:
        """`final`: the last phrase. Returns the whole text, after the last cleanup."""
        t = timings or Timings()
        deadline = self._clock() + self.finish_budget_s
        with self._cv:
            self._closed = True
            with t.stage("llm_wait"):
                self._cv.wait_for(lambda: self._cleaning is None, timeout=self.finish_budget_s / 2)
            left = self._cleaning.raw if self._cleaning else ""
            self._cleaning = None
            tail = " ".join(x for x in (left, self._joined(self._phrase, final)) if x)
            done = list(self._recent)
        locked = len(done)
        fallback = ""
        with t.stage("llm"):
            redone = None if raw else self._redo(done, tail)
            if redone is not None:
                done = redone
            else:
                pieces = self._pieces(tail)
                for i, piece in enumerate(pieces):
                    chunk = Chunk(piece)
                    late = self._clock() > deadline
                    res = self._clean_into(chunk, raw=raw or late, last=i == len(pieces) - 1)
                    fallback = fallback or ("too slow" if late else res.fallback_reason if res else "error")
                    done.append(chunk)

        whole = append(self._head, join_chunks([c.text for c in done]))
        res = PipelineResult(whole, " ".join(c.raw for c in done), 0.0, 0.0, timings=t)
        res.used_llm = any(c.used_llm for c in done)
        res.fallback_reason = "" if raw else fallback
        res.chunks, res.locked_chunks = len(done), locked
        # A short dictation gets its greeting / sign-off on their own lines, as it would without live typing.
        return res if self._head else self.pipeline.layout(res, raw)

    def _redo(self, done: list[Chunk], tail: str) -> list[Chunk] | None:
        """Clean the last stretch again as one piece. Returns all the chunks, or None if there's nothing to
        gain from it or it didn't work (then only the tail is cleaned)."""
        kept = len(done)
        words = count_words(tail)
        while kept > 0 and words + count_words(done[kept - 1].raw) <= self.final_words:
            kept -= 1
            words += count_words(done[kept].raw)
        again = done[kept:]
        if not again or (not tail and len(again) == 1):
            return None
        chunk = Chunk(" ".join([*(c.raw for c in again), tail]).strip())
        res = self._clean_into(chunk, last=True)
        if res is None or res.fallback_reason:
            return None  # what's already cleaned is better than this
        return [*done[:kept], chunk]

    def _pieces(self, text: str) -> list[str]:
        out = []
        while cut := cut_point(
            text, self.rules, self.language, min_words=self.max_words * 2, max_words=self.max_words, due=False
        ):
            out.append(text[:cut].strip())
            text = text[cut:].strip()
        return [*out, text] if text else out

    def cancel(self) -> None:
        with self._cv:
            self._closed = True
            self._cleaning = None
