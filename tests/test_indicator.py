"""The recording badge: its waveform follows the sound, it's only drawn again when something changed, and
each state draws properly (no screen needed)."""

import array
import math
import time

from dictate.indicator import (
    BARS,
    Animator,
    BadgeArt,
    Indicator,
    Levels,
    bar_heights,
    label_for,
    read_state,
    shown_text,
)


def tone(amplitude: float, n: int = 640) -> bytes:
    return array.array("h", (round(amplitude * 32767 * math.sin(i / 3)) for i in range(n))).tobytes()


def test_the_waveform_follows_the_sound() -> None:
    levels = Levels()
    assert levels.bars() == [0.0] * BARS
    for _ in range(BARS):
        levels.push(tone(0.0005))  # a quiet room
    quiet = max(levels.bars())
    for _ in range(3):
        levels.push(tone(0.3))  # speaking
    loud = levels.bars()
    assert quiet < 0.2 < loud[-1] and loud[-1] > loud[-4]  # the newest is on the right
    levels.push(tone(0.0))
    assert 0 < levels.bars()[-1] < loud[-1]  # it settles gently, not at once
    levels.reset()
    assert levels.bars() == [0.0] * BARS
    levels.push(b"")  # nothing: nothing changes
    levels.push(b"\x01")  # half a sample: ignored
    assert levels.bars() == [0.0] * BARS


def test_bar_heights_stay_in_range() -> None:
    for state, levels in (("listening", [0.0] * BARS), ("listening", [1.0] * BARS), ("working", [0.0] * BARS)):
        for t in (0.0, 0.37, 5.2):
            heights = bar_heights(state, levels, t)
            assert len(heights) == BARS and all(0.1 <= h <= 1.0 for h in heights)
    speaking = bar_heights("listening", [1.0] * BARS, 0)
    assert speaking[BARS // 2] > speaking[0]  # taller in the middle
    assert bar_heights("working", [0] * BARS, 0) != bar_heights("working", [0] * BARS, 0.3)  # the wave moves


def test_a_picture_is_only_drawn_when_something_changed() -> None:
    levels = Levels()
    anim = Animator(levels, BadgeArt(1.5))
    assert anim.next(0) is None  # hidden
    anim.set("listening", "", False)
    first = anim.next(0)
    assert first is not None and first.mode == "RGBA"
    assert anim.next(0.05) is None  # silence: the same picture
    levels.push(tone(0.3))
    assert anim.next(0.1) is not None
    anim.set("working", "Transcribing…", False)
    a, b = anim.next(0.2), anim.next(0.4)
    assert a is not None and b is not None and a.size == b.size  # the amber wave keeps moving
    assert a.size[0] > first.size[0]  # (room for the words)


def test_every_state_draws_and_drawing_is_cheap() -> None:
    art = BadgeArt(2.0)
    for state, text, speaker in (("listening", "", False), ("listening", "", True), ("working", "Transcribing…", False),
                                 ("listening", shown_text("listening", waiting=True), False)):  # fmt: skip
        img = art.frame(state, text, speaker, [0.5] * BARS)
        w, h = img.size
        assert h == round((BadgeArt.H + 2 * BadgeArt.SHADOW) * 2.0) and w > h
        assert img.getpixel((w // 2, h // 2))[3] > 200  # the badge itself is solid
        assert img.getpixel((0, 0))[3] < 10  # its corners are see-through
    art.frame("listening", "", False, [0.5] * BARS)
    t0 = time.perf_counter()
    for i in range(40):
        art.frame("listening", "", False, [(i % 10) / 10] * BARS)
    assert (time.perf_counter() - t0) / 40 < 0.012  # a frame costs a few milliseconds at most


def test_words_only_when_theres_news() -> None:
    assert shown_text("listening") == ""
    assert shown_text("working") == "Transcribing…"
    assert "waits" in shown_text("listening", waiting=True)
    assert label_for("listening", computer_audio=True) == "Recording computer audio"


def test_the_notes_window_still_sees_the_state(tmp_path) -> None:
    ind = Indicator(enabled=False, path=tmp_path / "recording.json")
    ind.show("listening")
    ind.level(tone(0.3))
    assert read_state(tmp_path / "recording.json") == "listening"
    assert max(ind.levels.bars()) == 0  # with the badge turned off, the sound isn't even measured
    ind.show("working")
    ind.level(tone(0.3))  # (only while listening)
    assert read_state(tmp_path / "recording.json") == "working"
    ind.show("")
    assert read_state(tmp_path / "recording.json") is None
