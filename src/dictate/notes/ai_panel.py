"""The "Ask AI" side panel of the Notes window: ask about your notes, have them summarized, get a quiz or
flashcards, and keep the answer as a new note. Which services it can use, and how, is in services.py.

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
        self._cancel: threading.Event | None = None
        self._connected = False
        self.frame = ttk.Frame(parent, padding=(14, 14, 14, 10))
        self._build()
        self.frame.after(60, self._run_jobs)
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
        self.frame.after(60, self._run_jobs)

    def _background(self, fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, name="ask-ai", daemon=True).start()

    # -- layout --------------------------------------------------------------------------------------------
    def _build(self) -> None:
        c, f = self.c, self.f
        top = ttk.Frame(self.frame)
        top.pack(fill="x")
        ttk.Label(top, text="Ask AI", font=f["head"]).pack(side="left")
        ttk.Button(top, text="✕", width=3, command=self.w.toggle_ai).pack(side="right")
        self.service_var = tk.StringVar(value=self.service.name)
        pick = ttk.Combobox(
            top, textvariable=self.service_var, values=[s.name for s in self.services], state="readonly", width=10
        )
        pick.pack(side="right", padx=(0, 6))
        pick.bind("<<ComboboxSelected>>", lambda _e: self._pick_service())

        # connecting
        self.account = ttk.Frame(self.frame)
        self.account.pack(fill="x", pady=(10, 0))
        self.status = ttk.Label(self.account, style="Muted.TLabel", wraplength=330, justify="left")
        self.status.pack(fill="x")
        self.account_buttons = ttk.Frame(self.account)
        self.account_buttons.pack(fill="x", pady=(6, 0))

        # about what, and the ready-made requests
        scope_row = ttk.Frame(self.frame)
        scope_row.pack(fill="x", pady=(12, 0))
        ttk.Label(scope_row, text="About", style="Muted.TLabel").pack(side="left")
        self.scope_var = tk.StringVar(value=self.settings.get("scope", SCOPES[0]))
        scope = ttk.Combobox(scope_row, textvariable=self.scope_var, values=SCOPES, state="readonly", width=12)
        scope.pack(side="left", padx=(6, 0))
        scope.bind("<<ComboboxSelected>>", lambda _e: (self.save_settings(scope=self.scope_var.get()), self.refresh()))
        self.scope_info = ttk.Label(scope_row, style="Muted.TLabel")
        self.scope_info.pack(side="left", padx=(8, 0))
        actions = ttk.Frame(self.frame)
        actions.pack(fill="x", pady=(8, 0))
        self.action_buttons = []
        for i, action in enumerate(ask.ACTIONS):
            b = ttk.Button(actions, text=action.label, command=lambda a=action: self.send(a.request, a.label))
            b.grid(row=i // 3, column=i % 3, sticky="we", padx=(0, 4), pady=(0, 4))
            self.action_buttons.append(b)
        for col in range(3):
            actions.columnconfigure(col, weight=1)

        # the conversation
        box = ttk.Frame(self.frame)
        box.pack(fill="both", expand=True, pady=(6, 0))
        self.chat = tk.Text(
            box, wrap="word", relief="flat", bd=0, bg=c["side"], fg=c["text"], insertbackground=c["text"],
            selectbackground=c["select"], selectforeground=c["text"], inactiveselectbackground=c["select"],
            font=f["ui"], padx=10, pady=8, spacing1=1, spacing3=4, highlightthickness=0, height=10, cursor="arrow",
        )  # fmt: skip
        bar = ttk.Scrollbar(box, orient="vertical", command=self.chat.yview, style="Thin.Vertical.TScrollbar")
        self.chat.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.chat.pack(side="left", fill="both", expand=True)
        self.chat.tag_configure("you", font=f["bold"], spacing1=10)
        self.chat.tag_configure("muted", foreground=c["muted"], font=f["small"])
        self.chat.tag_configure("error", foreground=c["error"])
        self.chat.bind("<Key>", self._read_only)
        self._say("Ask about your notes, or pick one of the buttons above.", "muted")

        self.answer_row = ttk.Frame(self.frame)
        ttk.Button(self.answer_row, text="Save as note", command=self.save_as_note).pack(side="left")
        ttk.Button(self.answer_row, text="Add to note", command=self.add_to_note).pack(side="left", padx=(4, 0))
        ttk.Button(self.answer_row, text="Copy", command=self.copy_answer).pack(side="left", padx=(4, 0))

        # asking
        ask_box = ttk.Frame(self.frame)
        ask_box.pack(fill="x", pady=(8, 0))
        self.question = tk.Text(
            ask_box, height=3, wrap="word", relief="flat", bd=0, bg=c["field"], fg=c["text"],
            insertbackground=c["text"], font=f["ui"], padx=8, pady=6, highlightthickness=0, undo=True,
        )  # fmt: skip
        self.question.pack(fill="x")
        self.question.bind("<Return>", lambda _e: (self.send_question(), "break")[1])
        self.question.bind("<Shift-Return>", lambda _e: None)  # a new line
        self.question.bind("<KP_Enter>", lambda _e: (self.send_question(), "break")[1])
        buttons = ttk.Frame(self.frame)
        buttons.pack(fill="x", pady=(6, 0))
        self.ask_btn = ttk.Button(buttons, text="Ask", style="Accent.TButton", width=5, command=self.send_question)
        self.ask_btn.pack(side="right")
        self.stop_btn = ttk.Button(buttons, text="Stop", width=5, command=self.stop)
        ttk.Button(buttons, text="New chat", command=self.new_chat).pack(side="left")
        self.browser_btn = ttk.Button(buttons, text="Open in browser", command=self.open_in_browser)
        self.browser_btn.pack(side="left", padx=(4, 0))
        self.note = ttk.Label(self.frame, style="Muted.TLabel", wraplength=330, justify="left")
        self.note.pack(fill="x", pady=(8, 0))
        self.usage_link = tk.Label(
            self.frame, text="Using ChatGPT plan · Manage usage", fg=c["accent"], bg=c["bg"], cursor="hand2",
            font=self.f["small"],
        )  # fmt: skip
        self.usage_link.bind("<Button-1>", lambda _e: webbrowser.open("https://chatgpt.com/settings/usage"))

    def _read_only(self, e: tk.Event) -> str | None:
        """The conversation can be selected and copied, not typed in."""
        copy = e.keysym.lower() in ("c", "a", "insert") and (e.state & (0x8 if MAC else 0x4))
        return None if copy or e.keysym in ("Left", "Right", "Up", "Down", "Prior", "Next") else "break"

    # -- connecting ----------------------------------------------------------------------------------------
    def _pick_service(self) -> None:
        name = self.service_var.get()
        self.service = next(s for s in self.services if s.name == name)
        self.save_settings(service=self.service.id)
        self.new_chat()
        self.check()

    def check(self) -> None:
        """Find out (in the background) whether the chosen service is ready to use."""
        service = self.service
        self._connected = False
        self._show_account("Checking…", [])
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
        if service is not self.service:
            return
        self._connected = ok
        self.refresh()
        name = service.name
        if ok:
            who = f" as {service.account()}" if service.account() else ""
            other = [("Use a different account", lambda: self.connect(other=True))] if service.id == "chatgpt" else []
            self._show_account(
                f"Connected{who}, using {service.how}.",
                [*other, ("Disconnect", self.disconnect)],
            )
            return
        if service.id == "chatgpt":
            self._show_account(
                "Use your own ChatGPT plan (Go, Plus, Pro or Business): sign in on ChatGPT's page in your browser, "
                "and allow Dictate there. No API key needed.",
                [("Continue with ChatGPT", self.connect)],
            )
        elif service.id == "claude" and not getattr(service, "installed", lambda: True)():
            from dictate.notes import claude_cli

            self._show_account(
                "Claude works with your own Claude plan (Pro or Max) through Claude Code, Anthropic's free "
                "command-line app. Install it once, by running this in a terminal (PowerShell on Windows):\n\n"
                f"{claude_cli.INSTALL_COMMAND}",
                [("Copy the command", lambda: self._copy(claude_cli.INSTALL_COMMAND, "Copied.")),
                 ("Instructions", lambda: webbrowser.open(claude_cli.INSTALL_PAGE)),
                 ("Check again", self.check)],
            )  # fmt: skip
        elif service.id == "claude":
            self._show_account(
                "Sign in with your Claude plan: Claude Code opens Claude's page in your browser. (If it asks for a "
                "code, it's in the terminal window that opens with it.)",
                [("Sign in to Claude", self.connect)],
            )
        else:
            self._show_account(
                f"Google and xAI only let other apps use {name} with an API key (paid per use, often cheap). "
                f"Or use “Open in browser” below with your {name} subscription.",
                [(f"Add {name} API key", self.add_key), ("Get a key", lambda: webbrowser.open(service.key_url))],  # type: ignore[attr-defined]
            )

    def _show_account(self, text: str, buttons: list[tuple[str, Callable[[], None]]]) -> None:
        self.status.configure(text=text)
        for child in self.account_buttons.winfo_children():
            child.destroy()
        for i, (label, command) in enumerate(buttons):
            style = "Accent.TButton" if i == 0 and not self._connected else "TButton"
            ttk.Button(self.account_buttons, text=label, style=style, command=command).pack(
                side="left", padx=(0 if i == 0 else 4, 0)
            )

    def connect(self, other: bool = False) -> None:
        service = self.service
        cancel = threading.Event()
        self._cancel = cancel
        self._show_account(f"Finish signing in in your browser… (Dictate waits for {service.name}.)",
                           [("Cancel", cancel.set)])  # fmt: skip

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
            self._later(lambda: self._connect_done(service, error))

        self._background(work)

    def _connect_done(self, service: Service, error: str) -> None:
        if error:
            messagebox.showwarning(f"Connect {service.name}", error, parent=self.w.root)
        elif service.id == "chatgpt" and not self.settings.get("chatgpt_welcomed"):
            self.save_settings(chatgpt_welcomed=True)
            messagebox.showinfo(
                "You're using your ChatGPT plan",
                "Ask AI now uses your ChatGPT plan's usage, shared with ChatGPT itself. You can set a limit for "
                "Dictate in ChatGPT's settings › Usage.",
                parent=self.w.root,
            )
        if service is self.service:
            self.check()

    def disconnect(self) -> None:
        service = self.service
        if not messagebox.askyesno(f"Disconnect {service.name}", f"Disconnect {service.name} from Dictate?",
                                   parent=self.w.root):  # fmt: skip
            return

        def work() -> None:
            try:
                service.disconnect()
            except Exception:
                log.exception("disconnecting %s", service.name)
            self._later(self.check)

        self._background(work)

    def add_key(self) -> None:
        service = self.service
        assert isinstance(service, WithKey)
        key = _ask_secret(self.w.root, f"{service.name} API key", f"Paste your {service.name} API key. It's kept in "
                          "the system keychain (the same one online dictation uses).")  # fmt: skip
        if not key:
            return
        self._show_account("Checking the key…", [])

        def work() -> None:
            error = ""
            try:
                service.set_key(key)
            except ServiceError as e:
                error = e.message
            except Exception as e:
                error = f"The key couldn't be saved ({e})."
            self._later(lambda: (error and messagebox.showwarning(service.name, error, parent=self.w.root),
                                 self.check()))  # fmt: skip

        self._background(work)

    # -- what it's about -----------------------------------------------------------------------------------
    def _notes(self) -> tuple[list, str, tuple]:
        """The notes to send, what they are (for people), and what the conversation is about."""
        w, store = self.w, self.w.store
        scope = self.scope_var.get()
        if scope == "This note":
            note = store.get(w.note_id) if w.note_id is not None else None
            if note is None or note.deleted is not None:
                return [], "no note open", ("note", None)
            return [note], f"“{note.display_title}”", ("note", note.id)
        if scope == "This folder" and w.view[0] == "folder":
            folder = w.view[1]
            return store.search(folder_id=folder), store.folder_path(folder), ("folder", folder)
        return store.search(), "all notes", ("all",)

    def refresh(self) -> None:
        """After the open note, the folder or the service changed."""
        notes, what, _ = self._notes()
        n = len(notes)
        self.scope_info.configure(text=what if self.scope_var.get() == "This note" else f"{n} note{'s' * (n != 1)}")
        busy = self._cancel is not None and not self._cancel.is_set() and self.stop_btn.winfo_ismapped()
        ready = self._connected and not busy and bool(notes)
        for b in [*self.action_buttons, self.ask_btn]:
            b.configure(state="normal" if ready else "disabled")
        self.browser_btn.configure(state="normal" if notes else "disabled")
        self.note.configure(text=f"Your notes go to {self.service.name} only when you ask, through {self.service.how}.")
        show_usage = self.service.id == "chatgpt" and self._connected
        if show_usage and not self.usage_link.winfo_ismapped():
            self.usage_link.pack(anchor="w", pady=(2, 0))
        elif not show_usage:
            self.usage_link.pack_forget()

    # -- asking --------------------------------------------------------------------------------------------
    def send_question(self) -> None:
        text = self.question.get("1.0", "end-1c").strip()
        if text and str(self.ask_btn.cget("state")) != "disabled":
            self.question.delete("1.0", "end")
            self.send(text, text)

    def send(self, request: str, label: str) -> None:
        self.w.save_now()  # what's in the editor right now
        notes, what, topic = self._notes()
        if not notes:
            return
        if topic != self.topic and self.history:
            self.history = []
            self._say(f"New conversation, about {what}", "muted")
        self.topic = topic
        text, used, total = ask.gather(notes, {n.folder_id: self.w.store.folder_path(n.folder_id) for n in notes})
        turns = ask.build_turns(text, self.history, request)
        self._say(label, "you")
        if used < total:
            self._say(f"(Only the {used} most recently edited of {total} notes fit at once.)", "muted")
        self.chat.mark_set("answer", "end-1c")
        self.chat.mark_gravity("answer", "left")
        self._say("…", "muted")
        cancel = threading.Event()
        self._cancel = cancel
        self.answer_row.pack_forget()
        self.ask_btn.pack_forget()
        self.stop_btn.pack(side="right")
        self.refresh()
        service, pieces = self.service, []
        started = [False]

        def piece(text: str) -> None:
            pieces.append(text)
            self._later(lambda: self._append(text, first=not started[0]) or started.__setitem__(0, True))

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
            self._later(lambda: self._done(cancel, label, request, answer, error))

        self._background(work)

    def _append(self, text: str, first: bool) -> None:
        if first:
            self.chat.delete("answer", "end-1c")
        self.chat.insert("end-1c", text)
        self.chat.see("end")

    def _done(self, cancel: threading.Event, label: str, request: str, answer: str, error: ServiceError | None) -> None:
        stopped = cancel.is_set()
        self._cancel = None
        self.stop_btn.pack_forget()
        self.ask_btn.pack(side="right")
        self.chat.delete("answer", "end-1c")
        if error is not None:
            self._say(error.message, "error")
            if error.link:
                link_label, url = error.link
                self._say(f"{link_label}: {url}", "muted")
            if isinstance(error, NeedsConnecting):
                self.check()
        elif stopped:
            self._say("(Stopped.)", "muted")
        else:
            answer = ask.plain(answer)
            self.chat.insert("end-1c", answer + "\n")
            self.history += [Turn("user", request), Turn("assistant", answer)]
            self.last = (label, answer)
            self.answer_row.pack(fill="x", pady=(6, 0), before=self.question.master)
        self.chat.see("end")
        self.refresh()

    def stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    def new_chat(self) -> None:
        self.stop()
        self.history, self.topic, self.last = [], None, None
        self.answer_row.pack_forget()
        self.chat.delete("1.0", "end")
        self._say("Ask about your notes, or pick one of the buttons above.", "muted")

    def _say(self, text: str, tag: str = "") -> None:
        self.chat.insert("end-1c", text + "\n", (tag,) if tag else ())
        self.chat.see("end")

    # -- the answer ----------------------------------------------------------------------------------------
    def save_as_note(self) -> None:
        if self.last is None:
            return
        label, answer = self.last
        notes, what, _ = self._notes()
        about = notes[0].display_title if len(notes) == 1 else what
        title = f"{label}: {about}" if label in {a.label for a in ask.ACTIONS} else label
        folder = self.w.view[1] if self.w.view[0] == "folder" else (notes[0].folder_id if len(notes) == 1 else None)
        self.w.store.add_note(folder, title[:120], answer)
        self.w.reload_folders()
        self.w.reload_notes()
        self._say(f"Saved as the note “{title[:120]}”.", "muted")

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
        self._say("Added to the end of the open note (Undo takes it back).", "muted")

    def copy_answer(self) -> None:
        if self.last is not None:
            self._copy(self.last[1], "Copied.")

    def _copy(self, text: str, said: str) -> None:
        root = self.w.root
        root.clipboard_clear()
        root.clipboard_append(text)
        self._say(said, "muted")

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
