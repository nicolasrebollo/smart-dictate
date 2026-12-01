"""Typing word by word, the server's half (live.py): what's on screen while speaking, when it's cleaned
up, and what the final text is. `Screen` applies the updates exactly as the client's copy does."""

import threading
import time

import numpy as np
import pytest

from dictate.cleanup.incremental import rules_for
from dictate.config import parse_config
from dictate.live import (
    LiveText,
    common_length,
    cut_point,
    guess_words,
    sentence_ends,
    settle,
    shared_words,
)
from dictate.pipeline import Pipeline, PipelineResult
from dictate.streaming import ASRWorker, Segmenter, StreamConfig, StreamingSession
from dictate.vad import FRAME, FRAME_MS


class Screen:
    def __init__(self) -> None:
        self.text = ""
        self.history: list[str] = []

    def __call__(self, at: int, text: str) -> None:
        assert 0 <= at <= len(self.text)
        self.text = self.text[:at] + text
        self.history.append(self.text)


class FakeAI(Pipeline):
    """The real pipeline, except that the "AI" upper-cases the text and says what it was given."""

    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        super().__init__(parse_config(""), None, None)  # type: ignore[arg-type]
        self.seen: list[str] = []
        self.delay, self.fail = delay, fail

    def clean_text(self, asr_text, *, raw=False, timings=None):
        if raw:
            return super().clean_text(asr_text, raw=True)
        self.seen.append(asr_text)
        time.sleep(self.delay)
        if self.fail:
            res = super().clean_text(asr_text, raw=True)
            res.fallback_reason = "timeout"
            return res
        return PipelineResult(asr_text.upper(), asr_text, 0.0, 0.0, used_llm=True)


def wait_for(check, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "took too long"
        time.sleep(0.01)


SENTENCE = "The quick brown fox jumps over the lazy dog near the river bank today."  # 14 words


# -- the words being spoken ------------------------------------------------------------------------------
def test_words_appear_while_the_phrase_is_still_being_spoken() -> None:
    screen = Screen()
    live = LiveText(FakeAI(), screen)
    live.guess(0, "So.", False)  # one word, maybe half-heard
    assert screen.text == ""
    live.guess(0, "So the.", False)
    assert screen.text == "So"
    live.guess(0, "So the plan is.", False)
    assert screen.text == "So the plan"
    live.guess(0, "So the plan is.", True)  # a pause: the last word is whole
    assert screen.text == "So the plan is"
    live.commit(0, "So the plan is simple,")
    assert screen.text == "So the plan is simple,"
    live.guess(1, "we ship on", False)
    assert screen.text == "So the plan is simple, we ship"


def test_a_late_guess_about_a_finished_phrase_is_ignored() -> None:
    screen = Screen()
    live = LiveText(FakeAI(), screen)
    live.guess(0, "hello there", True)
    live.commit(0, "Hello there.")
    live.guess(0, "hello their", True)
    assert screen.text == "Hello there."


def test_guesses_dont_flicker() -> None:
    assert settle(["So", "the"], ["So,", "The", "plan"]) == ["So", "the", "plan"]  # only capitals / commas
    assert settle(["So", "the", "plan"], ["so", "the"]) == ["So", "the", "plan"]  # a shorter guess
    assert settle(["I", "scream"], ["Ice", "cream"]) == ["Ice", "cream"]  # a real change
    shown = ["we", "went", "two", "the", "shop", "on", "the", "corner"]
    again = ["we", "went", "to", "the", "shop", "on", "the", "corner", "today"]
    assert settle(shown, again) == [*shown, "today"]  # far back: it waits for the finished phrase
    assert guess_words("We met.", False) == ["We"]
    assert guess_words("", True) == []


@pytest.mark.parametrize(
    ("before", "after", "joined"),
    [
        ("gets ready in the back.", "in the background and that", "gets ready in the background and that"),
        ("is usually much", "usual. much milder than", "is usually much milder than"),
        ("some of them help the B", "them help the B cells which", "some of them help the B cells which"),
        ("and some of them help.", "Help the B cells", "and some of them help the B cells"),
        ("it ends here.", "Something else entirely", "it ends here. Something else entirely"),  # nothing shared
    ],
)
def test_a_phrase_cut_without_a_pause_is_joined_on_the_shared_words(before: str, after: str, joined: str) -> None:
    screen = Screen()
    live = LiveText(FakeAI(), screen)
    live.overlaps = {1}
    live.commit(0, before)
    live.guess(1, " ".join(after.split()[:1]), True)  # only the repeated part so far
    assert len(screen.text.split()) <= len(before.split())
    live.commit(1, after)
    assert screen.text.casefold() == joined.casefold()
    assert live._pending == joined
    assert live.finish("", raw=True).text.rstrip(".").casefold() == joined.casefold()


def test_ordinary_phrases_are_never_joined_that_way() -> None:
    screen = Screen()
    live = LiveText(FakeAI(), screen)
    live.commit(0, "We went to the shop.")
    live.commit(1, "To the shop we went.")
    assert screen.text == "We went to the shop. To the shop we went."
    assert shared_words("I like the", "the") is None  # one short word may be a coincidence


def test_overlapping_audio_covers_a_forced_cut_and_nothing_else() -> None:
    got: list[np.ndarray] = []
    s = StreamingSession(ASRWorker(SlowASR(), threading.Lock()), StreamConfig(max_segment_s=4, overlap_s=1.6))
    s._transcribe_segment = lambda audio, probs: (got.append(audio), "x")[1]  # type: ignore[method-assign]
    for i in range(_frames(6000)):  # nonstop: one forced cut
        s.feed(np.full(FRAME, i, np.float32), [0.9])
    s.finalize()
    assert s.overlaps == {1} and len(got) == 2
    parts = sorted(got, key=lambda a: a[0])
    shared = parts[0][-1] - parts[1][0]
    assert parts[0][0] == 0 and parts[1][-1] == _frames(6000) - 1  # nothing is missing
    assert 0.8 <= shared * FRAME_MS / 1000 <= 1.7


# -- when the AI cleans up --------------------------------------------------------------------------------
def test_a_message_worth_of_sentences_is_cleaned_while_speaking() -> None:
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=20)
    live.commit(0, f"{SENTENCE} {SENTENCE}")
    live.commit(1, "And this one waits.")
    wait_for(lambda: SENTENCE.upper() in screen.text)
    assert "And this one waits" in screen.text  # the newest sentence could still be corrected
    assert len(ai.seen) == 1 and "waits" not in ai.seen[0]


def test_continuous_speech_without_a_safe_place_to_stop_is_still_cleaned() -> None:
    """The old bug: a video or call could go on for minutes before anything appeared."""
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=30, max_words=40)
    for i in range(12):  # no sentence ever ends, and every phrase goes on in lower case
        live.commit(i, "and then we looked at the numbers again and they were")
        assert screen.history[-1].lower().count("numbers") == i + 1  # on screen at once, cleaned or not
        time.sleep(0.02)
    wait_for(lambda: len(ai.seen) >= 2)
    assert all(len(s.split()) <= 80 for s in ai.seen)  # never too much for the model at once


def test_little_is_cleaned_after_a_while() -> None:
    now = [0.0]
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=30, clean_after_s=12, clock=lambda: now[0])
    live.commit(0, "We start at noon. Bring the laptop.")
    assert ai.seen == []
    now[0] = 13.0
    live.guess(1, "Then we", False)
    wait_for(lambda: ai.seen == ["We start at noon."])


def test_a_correction_stays_with_what_it_corrects() -> None:
    rules = rules_for("en")
    text = "Let's meet on Tuesday. No wait, Wednesday. Bring the laptop. Thanks"
    cut = cut_point(text, rules, "en", min_words=1, max_words=80, due=True)
    assert text[:cut].strip() == "Let's meet on Tuesday. No wait, Wednesday. Bring the laptop."
    assert cut_point("Let's meet on Tuesday. No wait, Wednesday", rules, "en",
                     min_words=1, max_words=80, due=True) == 0  # fmt: skip


def test_titles_and_initials_dont_end_sentences() -> None:
    text = "Dr. Smith met J. Doe at noon. They left."
    assert [text[:e].strip() for e in sentence_ends(text, "en")] == ["Dr. Smith met J. Doe at noon."]


# -- the end ----------------------------------------------------------------------------------------------
def test_the_last_stretch_is_cleaned_again_as_one_piece() -> None:
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=10)
    live.commit(0, SENTENCE)
    live.commit(1, "This one waits.")
    wait_for(lambda: len(ai.seen) == 1 and SENTENCE.upper() in screen.text)
    res = live.finish("The end.")
    assert ai.seen[-1] == f"{SENTENCE} This one waits. The end."
    assert res.text == ai.seen[-1].upper() and res.used_llm


def test_a_long_dictation_only_redoes_its_end() -> None:
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=10, final_words=40)
    for i in range(10):
        live.commit(i, SENTENCE)
        time.sleep(0.03)
    wait_for(lambda: len(ai.seen) >= 5)
    res = live.finish("The end.")
    assert len(ai.seen[-1].split()) <= 40 and ai.seen[-1].endswith("The end.")
    assert res.text.count("QUICK") == 10 and res.text.endswith("THE END.")


def test_when_the_final_cleanup_fails_the_earlier_one_is_kept() -> None:
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen, min_words=10)
    live.commit(0, SENTENCE)
    live.commit(1, "This one waits")
    wait_for(lambda: SENTENCE.upper() in screen.text)
    ai.fail = True
    res = live.finish("and ends.")
    assert res.text == SENTENCE.upper() + " This one waits and ends."
    assert res.fallback_reason == "timeout"


def test_a_stuck_cleanup_loses_nothing() -> None:
    ai, screen = FakeAI(delay=5.0), Screen()
    live = LiveText(ai, screen, min_words=10, final_words=0, finish_budget_s=0.2)
    live.commit(0, SENTENCE)
    live.commit(1, "This one waits.")
    ai.delay = 0.3
    res = live.finish("The end.")
    assert res.text.lower().count("quick brown fox") == 1 and res.text.lower().endswith("the end.")


def test_shift_at_the_end_skips_the_ai_for_whats_left() -> None:
    ai, screen = FakeAI(), Screen()
    live = LiveText(ai, screen)
    live.commit(0, "um hello there")
    assert live.finish("my friend", raw=True).text == "Hello there my friend."
    assert ai.seen == []


def test_nothing_is_sent_after_the_end_or_a_cancel() -> None:
    for end in (lambda x: x.finish(""), lambda x: x.cancel()):
        screen = Screen()
        live = LiveText(FakeAI(), screen)
        live.commit(0, "Hello.")
        end(live)
        sent = len(screen.history)
        live.guess(1, "more words here", True)
        live.commit(1, "more")
        assert len(screen.history) == sent


def test_an_hour_of_text_stays_quick() -> None:
    screen = Screen()
    live = LiveText(FakeAI(), screen, min_words=20)
    live._cleaned = "word " * 10_000
    t0 = time.perf_counter()
    for i in range(20):
        live.guess(0, "word " * (i + 2), True)
    assert (time.perf_counter() - t0) / 20 < 0.05
    assert common_length("abcdef", "abcxyz") == 3 and common_length("", "a") == 0


# -- guessing at the open phrase ------------------------------------------------------------------------------
class SlowASR:
    name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio, **kw):
        self.calls += 1
        return type("T", (), {"text": "one two three"})()


def _frames(ms: float) -> int:
    return round(ms / FRAME_MS)


def test_the_open_phrase_is_transcribed_as_its_spoken_and_not_in_silence() -> None:
    asr, peeks = SlowASR(), []
    s = StreamingSession(
        ASRWorker(asr, threading.Lock()),
        StreamConfig(peek_every_s=0.05),
        on_peek=lambda i, text, paused: peeks.append((i, text, paused)),
    )
    for _ in range(20):
        s.feed(np.full(FRAME, 0.1, np.float32), [0.0])
    time.sleep(0.1)
    assert asr.calls == 0  # silence: nothing to guess at
    for _ in range(10):
        for _ in range(3):
            s.feed(np.full(FRAME, 0.1, np.float32), [0.9])
        time.sleep(0.03)
    wait_for(lambda: len(peeks) >= 2)
    assert all(i == 0 and not paused for i, _, paused in peeks)
    for _ in range(8):  # a short pause: one more guess, with the last word
        s.feed(np.full(FRAME, 0.1, np.float32), [0.0])
        time.sleep(0.02)
    wait_for(lambda: peeks[-1][2])
    calls = asr.calls
    for _ in range(4):  # and no more while it lasts
        s.feed(np.full(FRAME, 0.1, np.float32), [0.0])
        time.sleep(0.06)
    assert asr.calls <= calls + 1


def test_an_unreachable_service_doesnt_stop_the_dictation() -> None:
    class Down:
        def transcribe(self, audio, **kw):
            raise RuntimeError("can't reach it")

    s = StreamingSession(
        ASRWorker(Down(), threading.Lock()), StreamConfig(peek_every_s=0.01), on_peek=lambda *a: None
    )

    def backed_off() -> bool:
        s.feed(np.full(FRAME, 0.1, np.float32), [0.9])
        return not s._peeking and s._next_peek > time.monotonic() + 2

    wait_for(backed_off)  # it tries again later, not all the time


@pytest.mark.parametrize(("soft", "cuts"), [(0.0, 0), (4.0, 1)])
def test_a_long_phrase_ends_at_a_shorter_pause(soft: float, cuts: int) -> None:
    seg = Segmenter(soft_after_s=soft)
    n = 0
    for prob, ms in [(0.9, 5000), (0.0, 300), (0.9, 2000)]:
        for _ in range(_frames(ms)):
            n += seg.push(prob) is not None
    assert n == cuts
