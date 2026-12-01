"""A hands-free dictation is never dropped without asking: Esc, and everything in the menu that ends it.
Also how the client puts the final text in place, with a PC that's up to date and with an older one."""

import queue
import threading
import time
from types import SimpleNamespace

import pytest

from dictate import client as client_module
from dictate import dialogs
from dictate.client import CONTINUE, DISCARD, INSERT, Client
from dictate.config import parse_config
from dictate.hotkeys import Action, GestureRecognizer, HotkeyListener, moves_cursor
from dictate.indicator import label_for


def acts(events) -> list[Action]:
    return [e.action for e in events]


def hands_free(**kw) -> GestureRecognizer:
    g = GestureRecognizer(confirm_after_s=2.0, **kw)
    g.ptt_down(0.0)
    g.ptt_up(0.1)
    assert acts(g.ptt_down(0.2)) == [Action.HANDS_FREE]
    g.ptt_up(0.25)
    return g


# -- the gestures ---------------------------------------------------------------------------------------
def test_esc_asks_first_and_each_answer_does_what_it_says() -> None:
    for choice, action, reason in [
        ("discard", Action.CANCEL, "confirmed"),
        ("insert", Action.STOP, ""),
        ("continue", Action.RESUME, ""),
    ]:
        g = hands_free()
        assert acts(g.cancel_down(60.0)) == [Action.ASK]
        assert not g.recording  # so Esc reaches the question instead of being swallowed
        assert g.cancel_down(61.0) == g.ptt_down(61.0) == g.ptt_up(61.1) == g.other_key_down(62.0) == []
        (event,) = g.answer(choice)
        assert (event.action, event.reason) == (action, reason)
        assert g.answer("discard") == []  # answered already
        if choice == "continue":
            assert g.recording
            g.ptt_down(70.0)
            assert acts(g.ptt_up(70.1)) == [Action.STOP]
        else:
            assert acts(g.ptt_down(70.0)) == [Action.START]


def test_no_question_when_theres_nothing_to_lose_or_its_turned_off_or_held() -> None:
    assert acts(hands_free().cancel_down(1.0)) == [Action.CANCEL]  # it has only just started
    g = hands_free()
    g.confirm_after_s = None
    assert acts(g.cancel_down(60.0)) == [Action.CANCEL]
    g = GestureRecognizer(confirm_after_s=2.0)
    g.ptt_down(0.0)  # holding the key and pressing Esc is on purpose
    assert acts(g.cancel_down(60.0)) == [Action.CANCEL]


def test_only_keys_that_type_or_move_the_cursor_count_as_typing() -> None:
    typed: list[int] = []
    hk = HotkeyListener(GestureRecognizer(), lambda e: None, ptt="ctrl_r", on_typing=lambda: typed.append(1))
    for name in ("ctrl_r", "esc", "shift_l", "ctrl_l", "alt_l", "media_volume_up", "media_play_pause", "caps_lock"):
        hk._handle("down", name, 0.0)
        hk._handle("up", name, 0.1)
    assert typed == []
    for name in ("char:a", "left", "backspace", "enter"):
        hk._handle("down", name, 0.0)
    assert len(typed) == 4
    assert not moves_cursor("tab", {"alt_l", "tab"}) and moves_cursor("tab", {"tab"})


# -- the client -----------------------------------------------------------------------------------------
class FakeInserter:
    def __init__(self) -> None:
        self.pasted: list[str] = []
        self.copied: list[str] = []
        self.screen = ""
        self.back: list[int] = []

    def window(self) -> int:
        return 1

    def clicks(self) -> int:
        return 0

    def can_type(self) -> bool:
        return True

    def type_text(self, text: str) -> None:
        self.screen += text

    def backspace(self, count: int) -> None:
        self.screen = self.screen[:-count]

    def insert(self, text: str, *, live: bool = False) -> None:
        self.pasted.append(text)
        self.screen += text

    def bring_back(self, window: int) -> bool:
        self.back.append(window)
        return True

    def copy(self, text: str) -> None:
        self.copied.append(text)

    def flush(self) -> None:
        pass


class FakeConnection:
    connected, last_error, server = True, "", "ws://x"

    def __init__(self, *_a, **_k) -> None:
        self.results: queue.Queue[dict] = queue.Queue()
        self.sent: list = []
        self.reply = lambda start: {"type": "result", "text": "Hello there.", "id": start["id"], "revise": True}

    def ensure(self) -> bool:
        return True

    def send(self, data) -> bool:
        import json

        m = json.loads(data) if isinstance(data, str) else {"type": "audio"}
        self.sent.append(m)
        if m["type"] == "stop":
            self.results.put(self.reply([x for x in self.sent if x["type"] == "start"][-1]))
        return True

    def close(self) -> None:
        pass


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DICTATE_DATA_DIR", str(tmp_path))
    inserter = FakeInserter()
    monkeypatch.setattr(client_module, "make_inserter", lambda cfg: inserter)
    monkeypatch.setattr(client_module, "Connection", FakeConnection)
    mic = SimpleNamespace(
        system=False, begin=lambda sink: None, end=lambda: None, close=lambda: None, open=lambda: None, name="mic"
    )
    monkeypatch.setattr(client_module, "Mic", lambda *a, **k: mic)
    c = Client(parse_config('[client]\nlive = true\nsounds = false\nindicator = false\nhotkey = "ctrl_r"\n'))
    threading.Thread(target=c._worker, daemon=True).start()
    threading.Thread(target=c.hotkeys._run, daemon=True).start()
    yield c
    c.typer.stop()
    c._work.put(("quit",))
    c.hotkeys._q.put(("quit", "", 0.0))


def wait_for(check, timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "took too long"
        time.sleep(0.01)


def start_hands_free(c: Client, words: str = "hello there") -> None:
    for kind in ("down", "up", "down", "up"):
        c.hotkeys._q.put((kind, "ctrl_r", time.perf_counter()))
    wait_for(lambda: c._hands_free and c.typer.active)
    c.recognizer._t_down -= 90  # it started a minute and a half ago
    c._started -= 90
    c.conn.results.put({"type": "live", "id": c._dictation, "at": 0, "text": words})
    c._on_audio(b"\0\0")  # updates are passed on as audio comes in
    wait_for(lambda: c.inserter.screen == words)


def answer_with(monkeypatch, *answers: str | None) -> list[str]:
    asked: list[str] = []
    left = list(answers)

    def message(title, text, buttons=("OK",), default=""):
        asked.append(text)
        assert buttons[-1] == CONTINUE  # Enter keeps the dictation
        return left.pop(0)

    monkeypatch.setattr(dialogs, "message", message)
    return asked


def esc(c: Client) -> None:
    c.hotkeys._q.put(("down", "esc", time.perf_counter()))
    c.hotkeys._q.put(("up", "esc", time.perf_counter()))


def test_esc_then_throw_it_away_also_removes_the_typed_words(client, monkeypatch) -> None:
    asked = answer_with(monkeypatch, DISCARD)
    start_hands_free(client)
    esc(client)
    wait_for(lambda: client._idle.is_set())
    assert "1 min" in asked[0] and "removes the words" in asked[0]
    assert client.inserter.screen == "" and client.conn.sent[-1] == {"type": "cancel"}
    assert client.inserter.back == [1]  # the focus went back to your window


def test_esc_then_keep_it_finishes_normally(client, monkeypatch) -> None:
    answer_with(monkeypatch, INSERT)
    start_hands_free(client)
    esc(client)
    wait_for(lambda: client._idle.is_set())
    assert client.inserter.screen == "Hello there."


@pytest.mark.parametrize("answer", [CONTINUE, None])  # None: the question was closed, or Esc pressed again
def test_esc_then_keep_dictating_changes_nothing(client, monkeypatch, answer) -> None:
    answer_with(monkeypatch, answer)
    start_hands_free(client)
    esc(client)
    wait_for(lambda: client._resumed.is_set())
    assert client._hands_free and client.recognizer.recording and client.inserter.screen == "hello there"
    assert all(m["type"] != "cancel" for m in client.conn.sent)


def test_a_question_that_cant_be_shown_keeps_the_dictation(client, monkeypatch) -> None:
    def broken(*a, **k):
        raise RuntimeError("no screen")

    monkeypatch.setattr(dialogs, "message", broken)
    start_hands_free(client)
    esc(client)
    wait_for(lambda: client._resumed.is_set())
    assert client.recognizer.recording


def test_the_menu_asks_too_and_waits_for_the_text(client, monkeypatch) -> None:
    quits: list[int] = []
    monkeypatch.setattr(client, "quit", lambda: quits.append(1))
    asked = answer_with(monkeypatch, CONTINUE, CONTINUE, CONTINUE, INSERT)
    start_hands_free(client)
    client.set_enabled(False)
    assert client.enabled
    client.set_hotkey("alt_r")
    assert client.hotkey == "ctrl_r"
    client.quit_from_menu()
    assert quits == [] and client.recognizer.recording
    client.quit_from_menu()
    assert quits == [1] and client.inserter.screen == "Hello there." and len(asked) == 4
    client.set_enabled(False)  # nothing is going on now: no question
    assert not client.enabled and len(asked) == 4


# -- the final text ---------------------------------------------------------------------------------------
def stop(c: Client) -> None:
    for kind in ("down", "up"):
        c.hotkeys._q.put((kind, "ctrl_r", time.perf_counter()))
    wait_for(lambda: c._idle.is_set())


def test_the_final_text_replaces_the_live_words(client) -> None:
    start_hands_free(client)
    stale = {"type": "result", "text": "Old.", "id": client._dictation - 1, "revise": True}
    client.conn.results.put({"type": "live", "id": client._dictation - 1, "at": 0, "text": "old words"})
    reply = client.conn.reply
    client.conn.reply = lambda start: (client.conn.results.put(stale), reply(start))[1]
    stop(client)
    assert client.inserter.screen == "Hello there."  # nothing from an earlier dictation got in


def test_with_a_pc_that_still_has_the_old_version(client) -> None:
    start_hands_free(client, "")
    client.conn.results.put({"type": "partial", "text": "First sentence."})
    client._on_audio(b"\0\0")
    wait_for(lambda: client.inserter.screen == "First sentence.")
    client.conn.reply = lambda start: {"type": "result", "text": " The rest.", "live": True}
    stop(client)
    assert client.inserter.screen == "First sentence. The rest."


def test_when_typing_breaks_the_whole_text_is_on_the_clipboard(client, monkeypatch) -> None:
    start_hands_free(client)

    def blocked(text: str) -> None:
        raise OSError("blocked")

    monkeypatch.setattr(client.inserter, "type_text", blocked)
    client.conn.reply = lambda start: {
        "type": "result", "text": "Hello there, friend.", "id": start["id"], "revise": True,
    }  # fmt: skip
    stop(client)
    assert client.inserter.copied == ["Hello there, friend."]
    wait_for(lambda: "clipboard" in client._state[1])


def test_the_badge_says_when_typing_waits() -> None:
    assert label_for("listening") == "Recording"
    assert "waits" in label_for("listening", computer_audio=True, waiting=True)
    assert label_for("working", waiting=True) == "Transcribing…"
