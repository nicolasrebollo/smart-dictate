"""The "Ask AI" side panel of the Notes window: ask about your notes, have them summarized, get a quiz or
flashcards, and keep an answer as a new note. Which services it can use, and how, is in services.py.

  header        Ask AI · which AI · ✕
  account       one quiet line when connected; a card with one main button when not
  about         this note / this folder / all notes
  conversation  your questions as tinted blocks, the answers as text, with what to do with the last one;
                typing there goes to the question box
  shortcuts     Summary, Study guide, Quiz…
  question box  with its own Ask button: Enter sends, Shift+Enter is a new line, Esc stops an answer

Everything that waits on the network runs on a thread of its own; Tk is only touched from the window's
thread, through `_later`.
"""

from __future__ import annotations

import json
import logging
import queue
import sys
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any

from dictate.notes import ask
from dictate.notes.services import Cancelled, NeedsConnecting, Service, ServiceError, Turn, WithKey, all_services
from dictate.notes.store import notes_path

if TYPE_CHECKING:
    from dictate.notes.window import NotesWindow

log = logging.getLogger(__name__)

MAC = sys.platform == "darwin"
PASTE = "⌘V" if MAC else "Ctrl+V"
SCOPES = ("This note", "This folder", "All notes")
MANAGE_USAGE = "https://chatgpt.com/settings/usage"
_COPY_KEYS = {"c", "a", "insert"}
_MOVE_KEYS = {"Left", "Right", "Up", "Down", "Prior", "Next", "Home", "End"}


def settings_path():
    return notes_path().with_name("ask-ai.json")


class AskPanel:
    def __init__(self, window: NotesWindow, parent: tk.Widget, services: list[Service] | None = None) -> None:
        self.w = window
        self.c = window.c
        self.f = window.f
        self.services = services if services is not None else all_services()
        self.settings = self._read_settings()
        self.service = next((s for s in self.services if s.id == self.settings.get("service")), self.services[0])
        self.history: list[Turn] = []
        self.topic: tuple | None = None  # what the conversation is about; another subject starts a new one
        self.last: tuple[str, str] | None = None  # the last answer: (what it's called, its text)
        self._jobs: queue.Queue[Callable[[], None]] = queue.Queue()
        self._asking: threading.Event | None = None  # set to stop the answer being written
        self._connecting: threading.Event | None = None  # set to stop waiting for a sign-in
        self._round = 0  # a new chat or another AI: answers still on their way are for an old round
        self._known: dict[str, bool] = {}  # which services were found connected (asked once per window)
        self._connected = False
        self._thinking: str | None = None  # the "Thinking…" animation, while it runs
        self._wrapping: list[tk.Widget] = []  # labels that wrap to the panel's width
        self._styles()
        self.frame = ttk.Frame(parent, style="Panel.TFrame", padding=(16, 14, 16, 12))
        self._build()
        self.frame.bind("<Configure>", self._rewrap)
        self.frame.after(50, self._run_jobs)
        self.check()

    # -- settings -----------------------------------------------------------------------------------------
    def _read_settings(self) -> dict[str, Any]:
        try:
            data = json.loads(settings_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_settings(self, **changes: Any) -> None:
        self.settings.update(changes)
        try:
            settings_path().write_text(json.dumps(self.settings), encoding="utf-8")
        except OSError:
            log.debug("couldn't save the Ask AI settings", exc_info=True)

    # -- threads -------------------------------------------------------------------------------------------
    def _later(self, fn: Callable[[], None]) -> None:
        """Run `fn` on the window's thread."""
        self._jobs.put(fn)

    def _run_jobs(self) -> None:
        while True:
            try:
                fn = self._jobs.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("Ask AI")
        self.frame.after(50, self._run_jobs)

    @staticmethod
    def _background(fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, name="ask-ai", daemon=True).start()

    # -- the look ------------------------------------------------------------------------------------------
    def _styles(self) -> None:
        c, f = self.c, self.f
        s = ttk.Style(self.w.root)
        s.configure("Panel.TFrame", background=c["side"])
        s.configure("Card.TFrame", background=c["bg"])
        s.configure("Panel.TLabel", background=c["side"], foreground=c["text"])
        s.configure("PanelHead.TLabel", background=c["side"], foreground=c["text"], font=f["head"])
        s.configure("PanelMuted.TLabel", background=c["side"], foreground=c["muted"], font=f["small"])
        s.configure("Card.TLabel", background=c["bg"], foreground=c["text"])
        s.configure("CardHead.TLabel", background=c["bg"], foreground=c["text"], font=f["bold"])
        s.configure("Chip.TButton", background=c["bg"], foreground=c["text"], font=f["small"], padding=(9, 3),
                    relief="flat", borderwidth=0)  # fmt: skip
        s.map("Chip.TButton", background=[("disabled", c["side"]), ("active", c["hover"])],
              foreground=[("disabled", c["muted"])])  # fmt: skip
        s.configure("Close.TButton", background=c["side"], foreground=c["muted"], font=f["head"], padding=(6, 0),
                    relief="flat", borderwidth=0)  # fmt: skip
        s.map("Close.TButton", background=[("active", c["hover"])], foreground=[("active", c["text"])])
        s.map("Accent.TButton", background=[("disabled", c["line"]), ("active", c["accent"])],
              foreground=[("disabled", c["muted"])])  # fmt: skip

    def _link(self, parent: tk.Widget, text: str, command: Callable[[], None], bg: str | None = None) -> tk.Label:
        """A small text button."""
        c = self.c
        label = tk.Label(parent, text=text, fg=c["accent"], bg=bg or c["side"], font=self.f["small"], cursor="hand2",
                         padx=0, pady=0)  # fmt: skip

        def click(_e: tk.Event) -> None:
            if str(label.cget("cursor")) == "hand2":
                command()

        label.bind("<Button-1>", click)
        label.bind("<Enter>", lambda _e: label.configure(font=self._underlined))
        label.bind("<Leave>", lambda _e: label.configure(font=self.f["small"]))
        return label

    @property
    def _underlined(self) -> Any:
        if not hasattr(self, "_underline_font"):
            from tkinter import font as tkfont

            self._underline_font = tkfont.Font(**{**self.f["small"].actual(), "underline": True})
        return self._underline_font

    def _rewrap(self, _e: Any = None) -> None:
        width = max(200, self.frame.winfo_width() - 40)
        for label in self._wrapping:
            if label.winfo_exists():
                label.configure(wraplength=width)

    def _wrapped(self, label: tk.Widget) -> tk.Widget:
        self._wrapping.append(label)
        label.configure(wraplength=max(200, self.frame.winfo_width() - 40))
        return label

    # -- layout --------------------------------------------------------------------------------------------
    def _build(self) -> None:
        c, f = self.c, self.f
        top = ttk.Frame(self.frame, style="Panel.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="✦  Ask AI", style="PanelHead.TLabel").pack(side="left")
        ttk.Button(top, text="✕", style="Close.TButton", width=2, command=self.w.toggle_ai).pack(side="right")
        self.service_var = tk.StringVar(value=self.service.name)
        pick = ttk.Combobox(
            top, textvariable=self.service_var, values=[s.name for s in self.services], state="readonly", width=9
        )
        pick.pack(side="right", padx=(0, 8))
        pick.bind("<<ComboboxSelected>>", lambda _e: (self.frame.focus_set(), self._pick_service()))

        self.account = ttk.Frame(self.frame, style="Panel.TFrame")
        self.account.pack(fill="x", pady=(10, 0))

        about = ttk.Frame(self.frame, style="Panel.TFrame")
        about.pack(fill="x", pady=(12, 0))
        ttk.Label(about, text="About", style="PanelMuted.TLabel").pack(side="left")
        self.scope_var = tk.StringVar(value=self.settings.get("scope", SCOPES[0]))
        scope = ttk.Combobox(about, textvariable=self.scope_var, values=SCOPES, state="readonly", width=11)
        scope.pack(side="left", padx=(8, 0))
        scope.bind("<<ComboboxSelected>>", lambda _e: (self.frame.focus_set(), self._scope_changed()))
        self.scope_info = ttk.Label(about, style="PanelMuted.TLabel")
        self.scope_info.pack(side="left", padx=(8, 0), fill="x", expand=True)

        # the conversation (it fills what's left, between "about" and the question box below)
        bottom = ttk.Frame(self.frame, style="Panel.TFrame")
        bottom.pack(side="bottom", fill="x")
        talk = ttk.Frame(self.frame, style="Panel.TFrame")
        talk.pack(fill="both", expand=True, pady=(10, 8))
        self.chat = tk.Text(
            talk, wrap="word", relief="flat", bd=0, bg=c["side"], fg=c["text"], insertbackground=c["side"],
            selectbackground=c["select"], selectforeground=c["text"], inactiveselectbackground=c["select"],
            font=f["ui"], padx=0, pady=4, spacing1=2, spacing3=2, highlightthickness=0, height=8, cursor="arrow",
            takefocus=0,
        )  # fmt: skip
        from dictate.notes.window import _autohide

        bar = ttk.Scrollbar(talk, orient="vertical", command=self.chat.yview, style="Thin.Vertical.TScrollbar")
        self.chat.configure(yscrollcommand=_autohide(bar, side="right", fill="y", padx=(4, 0)))
        self.chat.pack(side="left", fill="both", expand=True)
        block = c["select"]
        self.chat.tag_configure("you", background=block, lmargin1=10, lmargin2=10, rmargin=10,
                                lmargincolor=block, rmargincolor=block, spacing1=0, spacing3=0)  # fmt: skip
        self.chat.tag_configure("pad", font=(f["small"].actual()["family"], 3))
        self.chat.tag_configure("who", foreground=c["muted"], font=f["small"], spacing1=10)
        self.chat.tag_configure("muted", foreground=c["muted"], font=f["small"], spacing1=6)
        self.chat.tag_configure("error", foreground=c["error"], spacing1=6)
        self.chat.bind("<Key>", self._typed_in_chat)
        self.chat.bind("<Button-1>", lambda _e: self.chat.focus_set(), add=True)  # (so Ctrl+C copies)
        self.empty = ttk.Frame(talk, style="Panel.TFrame")
        ttk.Label(self.empty, text="✦", style="PanelHead.TLabel", foreground=c["accent"]).pack()
        ttk.Label(self.empty, text="Ask about your notes", style="Panel.TLabel", font=f["bold"]).pack(pady=(4, 2))
        self.empty_hint = ttk.Label(self.empty, style="PanelMuted.TLabel", justify="center")
        self.empty_hint.pack()
        self.empty.place(relx=0.5, rely=0.45, anchor="center")

        # the shortcuts, the question box and what's under it
        self.chips = ttk.Frame(bottom, style="Panel.TFrame")
        self.chips.pack(fill="x")
        self.action_buttons = [
            ttk.Button(self.chips, text=action.label, style="Chip.TButton",
                       command=lambda a=action: self.send(a.request, a.label))
            for action in ask.ACTIONS
        ]  # fmt: skip
        self._chip_rows: list[int] = []
        self.chips.bind("<Configure>", self._flow_chips)
        self.box = tk.Frame(bottom, bg=c["bg"], highlightthickness=1, highlightbackground=c["line"],
                            highlightcolor=c["accent"])  # fmt: skip
        self.box.pack(fill="x", pady=(8, 0))
        self.question = tk.Text(
            self.box, height=3, wrap="word", relief="flat", bd=0, bg=c["bg"], fg=c["text"],
            insertbackground=c["text"], selectbackground=c["select"], selectforeground=c["text"], font=f["ui"],
            padx=10, pady=8, highlightthickness=0, undo=True,
        )  # fmt: skip
        self.question.pack(fill="x")
        self.placeholder = tk.Label(self.question, bg=c["bg"], fg=c["muted"], font=f["ui"], cursor="xterm", anchor="w")
        self.placeholder.bind("<Button-1>", lambda _e: self.question.focus_set())
        inside = tk.Frame(self.box, bg=c["bg"])
        inside.pack(fill="x", padx=(10, 6), pady=(0, 6))
        self.keys_hint = tk.Label(inside, text="Enter to send · Shift+Enter for a new line", bg=c["bg"],
                                  fg=c["muted"], font=f["small"])  # fmt: skip
        self.keys_hint.pack(side="left")
        self.ask_btn = ttk.Button(inside, text="Ask", style="Accent.TButton", width=5, command=self.send_question)
        self.ask_btn.pack(side="right")
        self.stop_btn = ttk.Button(inside, text="Stop", width=5, command=self.stop)
        for seq in ("<Return>", "<KP_Enter>"):
            self.question.bind(seq, lambda _e: (self.send_question(), "break")[1])
        self.question.bind("<Shift-Return>", lambda _e: None)  # (Tk's own: a new line)
        self.question.bind("<Escape>", lambda _e: self.stop())
        for seq in ("<<Modified>>", "<FocusIn>", "<FocusOut>"):
            self.question.bind(seq, lambda _e: self._placeholder(), add=True)
        self.question.bind("<KeyRelease>", lambda _e: self._update_ask(), add=True)

        under = ttk.Frame(bottom, style="Panel.TFrame")
        under.pack(fill="x", pady=(8, 0))
        self._link(under, "New chat", self.new_chat).pack(side="left")
        self.browser_link = self._link(under, "Open in browser instead", self.open_in_browser)
        self.browser_link.pack(side="left", padx=(14, 0))
        self.privacy = self._wrapped(ttk.Label(bottom, style="PanelMuted.TLabel", justify="left"))
        self.privacy.pack(fill="x", pady=(6, 0))

    # -- small pieces of the look ----------------------------------------------------------------------------
    def _flow_chips(self, e: tk.Event) -> None:
        """The shortcuts side by side, on as many lines as the panel's width needs."""
        rows, used, row = [], 0, 0
        for b in self.action_buttons:
            need = b.winfo_reqwidth() + 6
            if used and used + need > e.width:
                row, used = row + 1, 0
            rows.append(row)
            used += need
        if rows == self._chip_rows:
            return  # (laying them out again would only bring the same event back)
        self._chip_rows = rows
        column = 0
        for i, (b, r) in enumerate(zip(self.action_buttons, rows, strict=True)):
            column = 0 if i == 0 or rows[i - 1] != r else column + 1
            b.grid(row=r, column=column, sticky="w", padx=(0, 6), pady=(0, 6))

    def _wrap_in(self, label: tk.Widget, container: tk.Widget, spare: int = 2) -> None:
        """`label` wraps at its container's width, whatever that turns out to be."""
        container.bind("<Configure>", lambda e: label.configure(wraplength=max(120, e.width - spare)), add=True)

    def _placeholder(self) -> None:
        q = self.question
        q.edit_modified(False)
        empty = not q.get("1.0", "end-1c")
        if empty and not self._thinking:
            if self._connected:
                text = "Ask a question about your notes…"
            else:
                text = f"Connect {self.service.name} above to ask…"
            self.placeholder.configure(text=text)
            self.placeholder.place(x=10, y=8)
        else:
            self.placeholder.place_forget()
        self._update_ask()

    def _typed_in_chat(self, e: tk.Event) -> str | None:
        """The conversation can be selected and copied. Anything typed there goes into the question box."""
        command = e.state & (0x8 if MAC else 0x4)
        if command and e.keysym.lower() in _COPY_KEYS:
            return None
        if e.keysym in _MOVE_KEYS:
            return None
        if e.char and e.char.isprintable() and not command:
            self.question.focus_set()
            self.question.insert("end", e.char)
            self._placeholder()
        return "break"

    def _set_empty(self) -> None:
        if self.chat.get("1.0", "end-1c").strip():
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.45, anchor="center")

    def _at_bottom(self) -> bool:
        return self.chat.yview()[1] > 0.98

    def _write(self, text: str, *tags: str) -> None:
        follow = self._at_bottom()
        self.chat.insert("end-1c", text, tags)
        if follow:
            self.chat.see("end")
        self._set_empty()

    def _say(self, text: str, tag: str = "muted") -> None:
        self._write(text + "\n", tag)

    def _you(self, text: str) -> None:
        self._write("\n", "you", "pad")
        self._write(text.strip() + "\n", "you")
        self._write("\n", "you", "pad")
        self.chat.see("end")

    def _drop_actions(self) -> None:
        if "actions" in self.chat.mark_names():
            self.chat.delete("actions", "actions_end")
            self.chat.mark_unset("actions", "actions_end")

    def _show_actions(self) -> None:
        """What to do with the last answer, right under it."""
        self._drop_actions()
        row = tk.Frame(self.chat, bg=self.c["side"])
        for i, (label, command) in enumerate(
            (("Save as note", self.save_as_note), ("Add to note", self.add_to_note), ("Copy", self.copy_answer))
        ):
            self._link(row, label, command).pack(side="left", padx=(0 if i == 0 else 14, 0))
        self.chat.mark_set("actions", "end-1c")
        self.chat.mark_gravity("actions", "left")
        self.chat.window_create("end-1c", window=row, pady=4)
        self.chat.insert("end-1c", "\n")
        self.chat.mark_set("actions_end", "end-1c")
        self.chat.mark_gravity("actions_end", "left")
        self.chat.see("end")

    def _think(self, step: int = 0) -> None:
        """"Thinking…" with its dots going, until the first words come."""
        if self._thinking is None:
            return
        dots = "." * (step % 3 + 1)
        self.chat.delete("thinking", "thinking_end")
        self.chat.insert("thinking", f"Thinking{dots}", ("muted",))
        self._thinking = self.chat.after(450, lambda: self._think(step + 1))

    def _start_thinking(self) -> None:
        self.chat.mark_set("thinking", "end-1c")
        self.chat.mark_gravity("thinking", "left")
        self.chat.insert("end-1c", "\n")
        self.chat.mark_set("thinking_end", "end-2c")
        self.chat.mark_gravity("thinking_end", "right")
        self._thinking = "starting"
        self._think()
        self.chat.see("end")

    def _stop_thinking(self) -> None:
        if self._thinking is not None:
            if self._thinking != "starting":
                self.chat.after_cancel(self._thinking)
            self._thinking = None
            self.chat.delete("thinking", "thinking_end")

    # -- connecting ----------------------------------------------------------------------------------------
    def _pick_service(self) -> None:
        name = self.service_var.get()
        self.service = next(s for s in self.services if s.name == name)
        self.save_settings(service=self.service.id)
        if self._connecting is not None:
            self._connecting.set()
        self.new_chat()
        self.check()

    def check(self, *, again: bool = False) -> None:
        """Is the chosen service ready to use? Found out once per window (in the background), unless `again`."""
        service = self.service
        if not again and service.id in self._known:
            self._checked(service, self._known[service.id])
            return
        self._connected = False
        self._show_account(f"Checking {service.name}…")
        self.refresh()

        def work() -> None:
            try:
                ok = service.connected()
            except Exception:
                log.exception("checking %s", service.name)
                ok = False
            self._later(lambda: self._checked(service, ok))

        self._background(work)

    def _checked(self, service: Service, ok: bool) -> None:
        self._known[service.id] = ok
        if service is not self.service:
            return
        self._connected = ok
        self.refresh()
        name = service.name
        if ok:
            who = f" as {service.account()}" if service.account() else ""
            links: list[tuple[str, Callable[[], None]]] = []
            if service.id == "chatgpt":  # (OpenAI asks apps to show this while your plan is used)
                links += [("Manage usage", lambda: webbrowser.open(MANAGE_USAGE)),
                          ("Switch account", lambda: self.connect(other=True))]  # fmt: skip
            links.append(("Disconnect", self.disconnect))
            self._show_account(f"Connected{who}, using {service.how}", links=links, ok=True)
            return
        if service.id == "chatgpt":
            self._card(
                "Connect ChatGPT",
                "Use your own ChatGPT plan (Go, Plus, Pro or Business). You sign in on ChatGPT's page in your "
                "browser and allow Dictate there. No API key needed.",
                [("Continue with ChatGPT", self.connect)],
            )
        elif service.id == "claude" and not getattr(service, "installed", lambda: True)():
            from dictate.notes import claude_cli

            self._card(
                "Install Claude Code first",
                "Claude works with your own Claude plan (Pro or Max) through Claude Code, Anthropic's free app. "
                "Install it once: paste this in a terminal (PowerShell on Windows), then come back.\n\n"
                f"{claude_cli.INSTALL_COMMAND}",
                [("Copy the command", lambda: self._copy(claude_cli.INSTALL_COMMAND, "Copied the command.")),
                 ("I've installed it", lambda: self.check(again=True))],
                [("Instructions", lambda: webbrowser.open(claude_cli.INSTALL_PAGE))],
            )  # fmt: skip
        elif service.id == "claude":
            self._card(
                "Connect Claude",
                "Use your own Claude plan. Claude Code opens Claude's sign-in page in your browser (if it asks "
                "for a code, it's in the small window that opens with it).",
                [("Sign in to Claude", self.connect)],
            )
        else:
            key_url = getattr(service, "key_url", "")
            self._card(
                f"Connect {name}",
                f"{name} works in other apps with an API key only (paid per use, often cheap). Or use “Open in "
                f"browser instead” below, with your {name} subscription.",
                [("Add an API key", self.add_key)],
                [("Get a key", lambda: webbrowser.open(key_url))] if key_url else [],
            )

    def _clear_account(self) -> None:
        for child in self.account.winfo_children():
            if child in self._wrapping:
                self._wrapping.remove(child)
            child.destroy()

    def _show_account(
        self, text: str, links: list[tuple[str, Callable[[], None]]] | None = None, *, ok: bool = False
    ) -> None:
        """One quiet line, with small links under it."""
        self._clear_account()
        line = ttk.Frame(self.account, style="Panel.TFrame")
        line.pack(fill="x")
        if ok:
            dark = self.c.get("bg", "#fff").lower() < "#80"
            ttk.Label(line, text="●", style="PanelMuted.TLabel", foreground="#3fb950" if dark else "#1f9d55").pack(
                side="left", anchor="n", padx=(0, 6)
            )
        label = ttk.Label(line, text=text, style="PanelMuted.TLabel", justify="left")
        label.pack(side="left", fill="x", expand=True)
        self._wrap_in(label, line, spare=22 if ok else 2)
        if links:
            row = ttk.Frame(self.account, style="Panel.TFrame")
            row.pack(fill="x", pady=(2, 0))
            for i, (label, command) in enumerate(links):
                self._link(row, label, command).pack(side="left", padx=(0 if i == 0 else 14, 0))

    def _card(
        self,
        title: str,
        text: str,
        buttons: list[tuple[str, Callable[[], None]]],
        links: list[tuple[str, Callable[[], None]]] | None = None,
    ) -> None:
        """What to do to connect: a few words and one main button."""
        self._clear_account()
        card = tk.Frame(self.account, bg=self.c["bg"], highlightthickness=1, highlightbackground=self.c["line"])
        card.pack(fill="x")
        inner = ttk.Frame(card, style="Card.TFrame", padding=(12, 10, 12, 12))
        inner.pack(fill="x")
        ttk.Label(inner, text=title, style="CardHead.TLabel").pack(anchor="w")
        body = ttk.Label(inner, text=text, style="Card.TLabel", justify="left", font=self.f["small"])
        body.pack(fill="x", pady=(4, 10))
        self._wrap_in(body, inner, spare=26)
        row = ttk.Frame(inner, style="Card.TFrame")
        row.pack(fill="x")
        for i, (label, command) in enumerate(buttons):
            ttk.Button(row, text=label, style="Accent.TButton" if i == 0 else "TButton", command=command).pack(
                side="left", padx=(0 if i == 0 else 6, 0)
            )
        for label, command in links or []:
            self._link(row, label, command, bg=self.c["bg"]).pack(side="right")

    def connect(self, other: bool = False) -> None:
        service = self.service
        cancel = threading.Event()
        self._connecting = cancel
        self._card(
            f"Waiting for {service.name}…",
            "Finish signing in in your browser, then come back here.",
            [("Cancel", cancel.set)],
        )

        def work() -> None:
            error = ""
            try:
                service.connect(cancel, other_account=other)  # type: ignore[attr-defined]
            except Cancelled:
                pass
            except ServiceError as e:
                error = e.message
            except Exception as e:
                log.exception("connecting %s", service.name)
                error = f"Something went wrong ({e})."
            self._later(lambda: self._connect_done(service, cancel, error))

        self._background(work)

    def _connect_done(self, service: Service, cancel: threading.Event, error: str) -> None:
        if self._connecting is cancel:
            self._connecting = None
        if error and not cancel.is_set():
            messagebox.showwarning(f"Connect {service.name}", error, parent=self.w.root)
        elif not error and not cancel.is_set() and service.id == "chatgpt" and not self.settings.get("chatgpt_hello"):
            self.save_settings(chatgpt_hello=True)
            messagebox.showinfo(
                "You're using your ChatGPT plan",
                "Ask AI now uses your ChatGPT plan's usage, shared with ChatGPT itself. You can set a limit for "
                "Dictate in ChatGPT's settings › Usage.",
                parent=self.w.root,
            )
        self._known.pop(service.id, None)
        if service is self.service:
            self.check(again=True)
            self.question.focus_set()

    def disconnect(self) -> None:
        service = self.service
        if not messagebox.askyesno(f"Disconnect {service.name}", f"Disconnect {service.name} from Dictate?",
                                   parent=self.w.root):  # fmt: skip
            return
        self._show_account(f"Disconnecting {service.name}…")

        def work() -> None:
            try:
                service.disconnect()
            except Exception:
                log.exception("disconnecting %s", service.name)
            self._later(lambda: self.check(again=True))

        self._background(work)

    def add_key(self) -> None:
        service = self.service
        assert isinstance(service, WithKey)
        key = _ask_secret(self.w.root, f"{service.name} API key", f"Paste your {service.name} API key. It's kept in "
                          "the system keychain (the same one online dictation uses).")  # fmt: skip
        if not key:
            return
        self._show_account("Checking the key…")

        def work() -> None:
            error = ""
            try:
                service.set_key(key)
            except ServiceError as e:
                error = e.message
            except Exception as e:
                error = f"The key couldn't be saved ({e})."
            self._later(lambda: self._key_done(service, error))

        self._background(work)

    def _key_done(self, service: Service, error: str) -> None:
        if error:
            messagebox.showwarning(service.name, error, parent=self.w.root)
        self.check(again=True)

    # -- what it's about -----------------------------------------------------------------------------------
    def _scope(self) -> tuple[str, int, tuple]:
        """What the questions are about, for people; how many notes; and what the conversation is about. Quick:
        only counts, no note's text."""
        w, store = self.w, self.w.store
        scope = self.scope_var.get()
        if scope == "This note":
            note = store.get(w.note_id) if w.note_id is not None else None
            if note is None or note.deleted is not None:
                return "Open a note first", 0, ("note", None)
            return note.display_title, 1, ("note", note.id)
        counts = store.counts()
        if scope == "This folder":
            if w.view[0] != "folder":
                return "Pick a folder on the left", 0, ("folder", None)
            folder = w.view[1]
            n = sum(counts.get(i, 0) for i in store.subtree(folder or 0))
            return f"{store.folder_path(folder)} · {n} note{'s' * (n != 1)}", n, ("folder", folder)
        n = sum(counts.values())
        return f"{n} note{'s' * (n != 1)}", n, ("all",)

    def _notes(self) -> tuple[list, str, tuple]:
        """The notes themselves (only when they're sent)."""
        store = self.w.store
        what, _, topic = self._scope()
        if topic[0] == "note":
            note = store.get(topic[1]) if topic[1] is not None else None
            return ([note] if note else []), f"“{what}”", topic
        if topic[0] == "folder":
            return (store.search(folder_id=topic[1]) if topic[1] is not None else []), what, topic
        return store.search(), "all notes", topic

    def _scope_changed(self) -> None:
        self.save_settings(scope=self.scope_var.get())
        self.refresh()

    def refresh(self) -> None:
        """After the open note, the folder or the service changed."""
        what, n, _ = self._scope()
        self.scope_info.configure(text=what)
        self._ready = self._connected and self._asking is None and n > 0
        for b in self.action_buttons:
            b.configure(state="normal" if self._ready else "disabled")
        self.browser_link.configure(fg=self.c["accent"] if n else self.c["muted"], cursor="hand2" if n else "arrow")
        self.privacy.configure(text=f"Your notes go to {self.service.name} only when you ask.")
        if self._asking is None:
            self.empty_hint.configure(
                text="Type a question below, or start with a shortcut." if self._connected
                else f"Connect {self.service.name} above to start."
            )
        self._placeholder()

    def _update_ask(self) -> None:
        if self._asking is not None:
            return
        typed = bool(self.question.get("1.0", "end-1c").strip())
        self.ask_btn.configure(state="normal" if getattr(self, "_ready", False) and typed else "disabled")

    # -- asking --------------------------------------------------------------------------------------------
    def send_question(self) -> None:
        text = self.question.get("1.0", "end-1c").strip()
        if text and getattr(self, "_ready", False):
            self.question.delete("1.0", "end")
            self.send(text, text)

    def send(self, request: str, label: str) -> None:
        if self._asking is not None:
            return
        self.w.save_now()  # what's in the editor right now
        notes, what, topic = self._notes()
        if not notes:
            return
        if topic != self.topic and self.history:
            self.history = []
            self._say(f"New conversation, about {what}")
        self.topic = topic
        text, used, total = ask.gather(notes, {n.folder_id: self.w.store.folder_path(n.folder_id) for n in notes})
        turns = ask.build_turns(text, self.history, request)
        self._drop_actions()
        self._you(label)
        if used < total:
            self._say(f"Only the {used} most recently edited of {total} notes fit at once.")
        self._write(f"{self.service.name}\n", "who")
        self.chat.mark_set("answer", "end-1c")
        self.chat.mark_gravity("answer", "left")
        self._start_thinking()
        cancel = threading.Event()
        self._asking = cancel
        self.ask_btn.pack_forget()
        self.stop_btn.pack(side="right")
        self.keys_hint.configure(text="Esc to stop")
        self.refresh()
        service, round_ = self.service, self._round

        def piece(text: str) -> None:
            self._later(lambda: self._append(text, round_))

        def work() -> None:
            error: ServiceError | None = None
            answer = ""
            try:
                answer = service.ask(ask.SYSTEM, turns, piece, cancel)
            except Cancelled:
                pass
            except ServiceError as e:
                error = e
            except Exception as e:
                log.exception("asking %s", service.name)
                error = ServiceError(f"Something went wrong ({e}).")
            self._later(lambda: self._done(cancel, round_, label, request, answer, error))

        self._background(work)

    def _append(self, text: str, round_: int) -> None:
        if round_ != self._round:
            return  # for a conversation that's been cleared
        if self._thinking is not None:  # the first words: they take the place of "Thinking…"
            self._stop_thinking()
            self.chat.delete("answer", "end-1c")
        self._write(text)

    def _done(
        self, cancel: threading.Event, round_: int, label: str, request: str, answer: str, error: ServiceError | None
    ) -> None:
        if self._asking is cancel:
            self._asking = None
            self.stop_btn.pack_forget()
            self.ask_btn.pack(side="right")
            self.keys_hint.configure(text="Enter to send · Shift+Enter for a new line")
        if round_ != self._round:
            self.refresh()
            return
        self._stop_thinking()
        self.chat.delete("answer", "end-1c")
        if error is not None:
            self._write(error.message + "\n", "error")
            if error.link:
                link_label, url = error.link
                row = tk.Frame(self.chat, bg=self.c["side"])
                self._link(row, link_label, lambda: webbrowser.open(url)).pack(side="left")
                self.chat.window_create("end-1c", window=row)
                self.chat.insert("end-1c", "\n")
            if isinstance(error, NeedsConnecting):
                self._known.pop(self.service.id, None)
                self.check(again=True)
        elif cancel.is_set():
            self._say("Stopped.")
        else:
            answer = ask.plain(answer)
            self._write(answer + "\n")
            self.history += [Turn("user", request), Turn("assistant", answer)]
            self.last = (label, answer)
            self._show_actions()
        self.chat.see("end")
        self.refresh()
        if self.w.root.focus_get() is None or str(self.w.root.focus_get()).startswith(str(self.frame)):
            self.question.focus_set()

    def stop(self) -> None:
        if self._asking is not None:
            self._asking.set()

    def new_chat(self) -> None:
        self.stop()
        self._round += 1
        self._stop_thinking()
        self.history, self.topic, self.last = [], None, None
        self.chat.delete("1.0", "end")
        for mark in ("actions", "actions_end", "answer", "thinking", "thinking_end"):
            if mark in self.chat.mark_names():
                self.chat.mark_unset(mark)
        self._set_empty()
        self.refresh()

    # -- the answer ----------------------------------------------------------------------------------------
    def save_as_note(self) -> None:
        if self.last is None:
            return
        label, answer = self.last
        notes, what, _ = self._notes()
        about = notes[0].display_title if len(notes) == 1 else what
        title = (f"{label}: {about}" if label in {a.label for a in ask.ACTIONS} else label)[:120]
        folder = self.w.view[1] if self.w.view[0] == "folder" else (notes[0].folder_id if len(notes) == 1 else None)
        note_id = self.w.store.add_note(folder, title, answer)
        self.w.reload_folders()
        self.w.reload_notes()
        self._drop_actions()
        row = tk.Frame(self.chat, bg=self.c["side"])
        ttk.Label(row, text=f"Saved as “{title}”", style="PanelMuted.TLabel").pack(side="left")
        self._link(row, "Open it", lambda: self._open_note(note_id)).pack(side="left", padx=(10, 0))
        self.chat.window_create("end-1c", window=row)
        self.chat.insert("end-1c", "\n")
        self.chat.see("end")

    def _open_note(self, note_id: int) -> None:
        w = self.w
        if w.notes.exists(f"n{note_id}"):
            w.notes.selection_set(f"n{note_id}")
            w.notes.see(f"n{note_id}")
        w.open_note(note_id)

    def add_to_note(self) -> None:
        if self.last is None or self.w.note_id is None:
            return
        body = self.w.body
        if str(body.cget("state")) == "disabled":
            return
        end = body.get("1.0", "end-1c")
        body.insert("end-1c", ("\n\n" if end.strip() and not end.endswith("\n\n") else "") + self.last[1])
        body.see("end")
        self.w.save_now()
        self._say("Added to the end of the open note (Undo there takes it back).")

    def copy_answer(self) -> None:
        if self.last is not None:
            self._copy(self.last[1], "Copied.")

    def _copy(self, text: str, said: str) -> None:
        root = self.w.root
        root.clipboard_clear()
        root.clipboard_append(text)
        self._say(said)

    def open_in_browser(self) -> None:
        """No connecting needed: the request and the notes go on the clipboard, for the service's own page."""
        self.w.save_now()
        notes, _, _ = self._notes()
        if not notes:
            return
        request = self.question.get("1.0", "end-1c").strip() or "Help me with these notes."
        text, used, total = ask.gather(notes, {n.folder_id: self.w.store.folder_path(n.folder_id) for n in notes},
                                       limit=100_000)  # fmt: skip
        self._copy(f"{request}\n\n{text}", f"Copied your request and {used} note{'s' * (used != 1)}"
                   f"{f' (of {total})' if used < total else ''}. Paste them ({PASTE}) in the {self.service.name} "
                   "page that opened.")  # fmt: skip
        webbrowser.open(self.service.web)


def _ask_secret(root: tk.Tk, title: str, text: str) -> str:
    """A small window for an API key (shown as dots)."""
    win = tk.Toplevel(root)
    win.title(title)
    win.transient(root)
    win.resizable(False, False)
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=text, wraplength=380, justify="left").pack(anchor="w")
    var = tk.StringVar()
    entry = ttk.Entry(frame, textvariable=var, show="•", width=48)
    entry.pack(fill="x", pady=(10, 0))
    result = [""]

    def done(keep: bool) -> None:
        result[0] = var.get().strip() if keep else ""
        win.destroy()

    row = ttk.Frame(frame)
    row.pack(anchor="e", pady=(12, 0))
    ttk.Button(row, text="Cancel", command=lambda: done(False)).pack(side="left")
    ttk.Button(row, text="Save", style="Accent.TButton", command=lambda: done(True)).pack(side="left", padx=(6, 0))
    win.bind("<Return>", lambda _e: done(True))
    win.bind("<Escape>", lambda _e: done(False))
    entry.focus_set()
    win.grab_set()
    root.wait_window(win)
    return result[0]
