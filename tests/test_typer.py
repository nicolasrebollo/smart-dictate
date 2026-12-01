"""Typing as you speak, the client's half: what's on screen always ends up as the dictation's text, and
Backspace never reaches anything Dictate didn't type. `Editor` is a pretend computer: some windows, each
with its text and a cursor, that the typer can only change with keys."""

import random
import time

import pytest

from dictate.typer import LiveTyper, find_place


class Editor:
    def __init__(self, before: str = "", after: str = "") -> None:
        self.docs = {"notes": [before, after], "browser": ["", ""]}  # text before / after the cursor
        self.front = "notes"
        self.n_clicks = 0
        self.comes_back = True
        self.typable = True
        self.clipboard = ""
        self.pasted = 0
        self.erased: list[str] = []

    # -- what the typer uses
    def window(self):
        return self.front

    def clicks(self) -> int:
        return self.n_clicks

    def can_type(self) -> bool:
        return self.typable

    def type_text(self, text: str) -> None:
        assert "\n" not in text  # Enter could send a message
        self.docs[self.front][0] += text

    def backspace(self, count: int) -> None:
        doc = self.docs[self.front]
        assert count <= len(doc[0])
        self.erased.append(doc[0][-count:])
        doc[0] = doc[0][:-count]

    def insert(self, text: str, *, live: bool = False):
        self.pasted += 1
        self.docs[self.front][0] += text

    def bring_back(self, window) -> bool:
        if self.comes_back:
            self.front = window
        return self.comes_back

    def copy(self, text: str) -> None:
        self.clipboard = text

    # -- what the person does
    def text(self, window: str = "notes") -> str:
        return "".join(self.docs[window])

    def click_at(self, pos: int, window: str = "notes") -> None:
        self.n_clicks += 1
        self.front = window
        text = self.text(window)
        self.docs[window] = [text[:pos], text[pos:]]


def wait_for(check, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "took too long"
        time.sleep(0.005)


def start(editor: Editor, **kw) -> LiveTyper:
    t = LiveTyper(editor, **kw)
    t.begin(editor.front)
    return t


def test_words_appear_and_are_changed_in_place() -> None:
    e = Editor(before="Agenda: ", after=" (end)")
    t = start(e)
    t.update(0, "so the plan")
    wait_for(lambda: e.text() == "Agenda: so the plan (end)")
    t.update(0, "So, the plan is")
    wait_for(lambda: e.text() == "Agenda: So, the plan is (end)")
    assert t.finish("The plan is simple.") == "done"
    assert e.text() == "Agenda: The plan is simple. (end)"


def test_line_breaks_are_pasted_never_typed() -> None:
    e = Editor()
    t = start(e)
    assert t.finish("Hi Sam,\n\nThe plan is simple.") == "done"
    assert e.text() == "Hi Sam,\n\nThe plan is simple." and e.pasted == 1


def test_it_waits_while_another_window_is_in_front() -> None:
    e = Editor()
    waiting: list[bool] = []
    t = start(e, on_waiting=waiting.append)
    t.update(0, "one")
    wait_for(lambda: e.text() == "one")
    e.click_at(0, "browser")  # to press play
    t.update(0, "One two three")
    wait_for(lambda: waiting == [True])
    assert e.text("browser") == "" and e.text() == "one"
    e.front = "notes"  # back with Alt+Tab: the cursor hasn't moved, so it's all still changeable
    wait_for(lambda: e.text() == "One two three")
    wait_for(lambda: waiting == [True, False])


def test_stopping_in_another_window_goes_back_to_finish() -> None:
    e = Editor()
    t = start(e)
    t.update(0, "one")
    wait_for(lambda: e.text() == "one")
    e.click_at(0, "browser")
    assert t.finish("One two.") == "done"
    assert e.text() == "One two." and e.text("browser") == "" and e.front == "notes"


def test_when_the_window_wont_come_back_the_rest_is_on_the_clipboard() -> None:
    e = Editor()
    t = start(e)
    t.update(0, "One")
    wait_for(lambda: e.text() == "One")
    e.front, e.comes_back = "browser", False
    assert t.finish("One two three.") == "clipboard"
    assert e.clipboard == "two three." and e.text("browser") == ""


def test_a_click_in_the_window_leaves_whats_typed_and_goes_on_at_the_cursor() -> None:
    e = Editor(before="My own text. ")
    t = start(e)
    t.update(0, "we met at five and")
    wait_for(lambda: e.text() == "My own text. we met at five and")
    e.click_at(3)
    time.sleep(0.4)
    t.update(0, "We met at 5:00 PM and then")  # the cleanup changed what's on screen for good
    wait_for(lambda: " then" in e.text())
    assert e.text() == "My  thenown text. we met at five and"
    assert e.erased == []
    t.update(0, "We met at 5:00 PM and they left")  # the new words can still be changed
    assert t.finish("We met at 5:00 PM and they left.") == "done"
    assert e.text() == "My  they left.own text. we met at five and"


def test_when_its_unsure_a_word_is_repeated_never_lost() -> None:
    old, new = "we met at five", "We met at 5:00 PM. And then"
    assert new[find_place(old, new, len(old)) :].endswith("And then")


def test_your_own_typing_is_never_erased() -> None:
    e = Editor()
    t = start(e)
    t.update(0, "one two")
    wait_for(lambda: e.text() == "one two")
    e.docs["notes"][0] += " MINE"
    t.touched()
    t.update(0, "One, two three")
    time.sleep(0.2)
    assert e.text() == "one two MINE"  # it waits until you've stopped typing
    assert t.finish("One, two three.") == "done"
    assert e.text() == "one two MINE three." and e.erased == []


def test_keys_pressed_in_another_window_change_nothing() -> None:
    e = Editor()
    t = start(e)
    t.update(0, "one")
    wait_for(lambda: e.text() == "one")
    e.front = "browser"
    t.touched()
    e.front = "notes"
    assert t.finish("One.") == "done"
    assert e.text() == "One."


def test_discarding_takes_back_only_what_was_typed() -> None:
    e = Editor(before="Keep me. ", after=" And me.")
    t = start(e)
    t.update(0, "Throw this away. " * 8)
    wait_for(lambda: e.text().count("Throw") == 8)
    t.erase()
    assert e.text() == "Keep me.  And me."


def test_stop_leaves_the_screen_alone_and_the_next_dictation_starts_fresh() -> None:
    e = Editor()
    t = start(e)
    t.update(0, "one")
    wait_for(lambda: e.text() == "one")
    t.stop()
    t.update(0, "changed")
    t.begin("notes")
    t.update(0, " two")
    assert t.finish(" two.") == "done"
    assert e.text() == "one two."


def test_windows_that_dont_take_keys_are_left_alone() -> None:
    e = Editor()
    e.typable = False
    t = start(e)
    t.update(0, "one")
    assert not t.active and t.finish("One.") == "stopped" and e.text() == ""


@pytest.mark.parametrize("seed", range(6))
def test_any_series_of_changes_ends_with_the_right_text(seed: int) -> None:
    rng = random.Random(seed)
    e = Editor(before="[", after="]")
    t = start(e)
    text = ""
    for _ in range(60):
        at = rng.randint(max(0, len(text) - 60), len(text))
        words = " ".join(rng.choice(["alpha", "béta", "5:30 PM.", "😀", "they're", "to\ngo"]) for _ in range(3))
        new = words[: rng.randint(0, len(words))]
        t.update(at, new)
        text = text[:at] + new
        if rng.random() < 0.3:
            e.front = rng.choice(["notes", "browser"])  # Alt+Tab around
        time.sleep(0.002)
    assert t.finish(text + " end.") == "done"
    assert e.text() == f"[{text} end.]" and e.text("browser") == ""


@pytest.mark.parametrize(
    ("old", "new", "place"),
    [
        ("one two", "one two three", "one two"),
        ("we met at five and", "We met at 5:00 PM and then", "We met at 5:00 PM and"),
        ("um so we left", "So we left. And then", "So we left."),
        ("we went home", "We went home yesterday evening", "We went home"),
        ("the cat sat", "", ""),
        ("", "new words", ""),
    ],
)
def test_the_same_place_is_found_in_the_edited_text(old: str, new: str, place: str) -> None:
    assert new[: find_place(old, new, len(old))] == place


def test_the_same_place_is_found_in_the_middle() -> None:
    old, new = "um so we met at five and left early today", "So we met at 5 PM and left early today."
    pos = old.index(" and left")
    assert new[find_place(old, new, pos) :] == " and left early today."
