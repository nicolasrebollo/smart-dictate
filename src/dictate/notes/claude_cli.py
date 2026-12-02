"""Claude with your own Claude plan, through Claude Code (Anthropic's command-line app, `claude`).

Dictate never sees your sign-in: `claude auth login` opens Anthropic's page in the browser and keeps the
result itself. Each question starts `claude -p` in an empty folder with every tool, extension and saved
setting turned off, so it can only answer. It doesn't keep the chat.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from dictate import paths
from dictate.notes.services import Cancelled, NeedsConnecting, ServiceError, Turn

log = logging.getLogger(__name__)

WINDOWS = sys.platform == "win32"
INSTALL_PAGE = "https://code.claude.com/docs/en/setup"
INSTALL_COMMAND = (
    "irm https://claude.ai/install.ps1 | iex" if WINDOWS else "curl -fsSL https://claude.ai/install.sh | bash"
)
# With these set, Claude Code would use (and bill) something other than your plan.
_NOT_YOUR_PLAN = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE",
)  # fmt: skip
SYSTEM_FILE = "system.txt"
ASK = [
    "-p", "--safe-mode", "--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome",
    "--no-session-persistence", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
    "--system-prompt-file", SYSTEM_FILE,
]  # fmt: skip


def search_dirs() -> list[Path]:
    """PATH, plus where the installers put it: an app opened from the Dock or the Start menu may not have
    the terminal's PATH."""
    home = Path.home()
    dirs = [Path(d) for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs += [home / ".local" / "bin", home / ".claude" / "local", home / ".volta" / "bin", home / ".bun" / "bin"]
    if WINDOWS:
        places = (("APPDATA", "npm"), ("LOCALAPPDATA", "Microsoft/WinGet/Links"))
        dirs += [Path(os.environ[v]) / sub for v, sub in places if os.environ.get(v)]
    else:
        dirs += [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".npm-global" / "bin"]
        dirs += sorted((home / ".nvm" / "versions" / "node").glob("*/bin"), reverse=True)
    return [d for d in dirs if d.is_absolute()]  # (never the current folder)


def find_claude() -> str | None:
    names = ("claude.exe", "claude.cmd") if WINDOWS else ("claude",)
    for d in search_dirs():
        for name in names:
            with contextlib.suppress(OSError):
                if (d / name).is_file() and (WINDOWS or os.access(d / name, os.X_OK)):
                    return str(d / name)
    return None


def _environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _NOT_YOUR_PLAN}
    env["PATH"] = os.pathsep.join(str(d) for d in search_dirs())  # an npm install needs to find node
    return env


def start(args: list[str], **kw) -> subprocess.Popen:
    """Start a program without a window, and not with the DLLs that come with the Dictate app."""
    if not WINDOWS:
        return subprocess.Popen(args, env=_environment(), start_new_session=True, **kw)
    import ctypes

    bundled = getattr(sys, "_MEIPASS", None)
    flags = kw.pop("creationflags", subprocess.CREATE_NO_WINDOW)
    if bundled:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen(args, env=_environment(), creationflags=flags, **kw)
    finally:
        if bundled:
            ctypes.windll.kernel32.SetDllDirectoryW(str(bundled))


def stop(proc: subprocess.Popen) -> None:
    """With everything it started (an npm install runs `node` behind a small script)."""
    with contextlib.suppress(Exception):
        if WINDOWS:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
            )  # fmt: skip
        else:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        proc.kill()


def as_prompt(turns: Sequence[Turn]) -> str:
    """`claude -p` takes one message: earlier questions and answers go in front of the new question."""
    if len(turns) == 1:
        return turns[0].text
    who = {"user": "Question", "assistant": "Your answer"}
    earlier = "\n\n".join(f"{who[t.role]}:\n{t.text}" for t in turns[:-1])
    return f"Our conversation so far:\n\n{earlier}\n\nNow answer this:\n{turns[-1].text}"


class Claude:
    id = "claude"
    name = "Claude"
    how = "your Claude plan, through Claude Code"
    web = "https://claude.ai/new"
    QUIET_S = 180.0  # give up when nothing has come for this long

    def __init__(self, find: Callable[[], str | None] = find_claude) -> None:
        self._find = find
        self._account = ""

    def installed(self) -> bool:
        return self._find() is not None

    def _status(self) -> dict:
        exe = self._find()
        if exe is None:
            return {}
        try:
            proc = start([exe, "auth", "status"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, cwd=self._folder())  # fmt: skip
            try:
                out, _ = proc.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                stop(proc)
                return {}
            data = json.loads(out.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            log.warning("couldn't ask Claude Code whether it's signed in", exc_info=True)
            return {}

    def connected(self) -> bool:
        """Signed in with a Claude plan (an API key set up in Claude Code would be billed per use)."""
        s = self._status()
        self._account = str(s.get("email") or "")
        return bool(s.get("loggedIn")) and s.get("authMethod") in ("claude.ai", "oauth_token")

    def account(self) -> str:
        return self._account

    @staticmethod
    def _folder() -> str:
        """An empty folder of its own to run in: nothing in it to read."""
        d = paths.data_dir() / "notes" / "claude"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def connect(self, cancel: threading.Event, *, other_account: bool = False) -> None:
        """Claude Code's own sign-in, in a terminal window: it opens the browser, and the terminal is there
        in case it asks for a code."""
        exe = self._find()
        if exe is None:
            raise NeedsConnecting("Claude Code isn't installed yet.")
        before = None
        if other_account:
            self.disconnect()
        if WINDOWS:
            before = start([exe, "auth", "login"], creationflags=subprocess.CREATE_NEW_CONSOLE, cwd=self._folder())
        else:
            import shlex

            script = Path(tempfile.mkdtemp(prefix="dictate-")) / "Sign in to Claude.command"
            script.write_text(f'#!/bin/sh\nexport PATH={shlex.quote(_environment()["PATH"])}\n'
                              f'{shlex.quote(exe)} auth login\n', encoding="utf-8")  # fmt: skip
            script.chmod(0o700)
            subprocess.Popen(["open", str(script)])
        deadline = time.monotonic() + 300
        while not cancel.wait(2):
            if self.connected():
                return
            if before is not None and before.poll() is not None:  # the window closed: one last look
                if self.connected():
                    return
                raise ServiceError("The Claude sign-in was closed before it finished.")
            if time.monotonic() > deadline:
                raise ServiceError("The Claude sign-in wasn't finished. Try again.")
        raise Cancelled

    def disconnect(self) -> None:
        if (exe := self._find()) is not None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc = start([exe, "auth", "logout"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd=self._folder())  # fmt: skip
                proc.wait(timeout=20)

    def ask(
        self, system: str, turns: Sequence[Turn], on_text: Callable[[str], None], cancel: threading.Event
    ) -> str:
        exe = self._find()
        if exe is None:
            raise NeedsConnecting("Claude Code isn't installed yet.")
        folder = self._folder()
        (Path(folder) / SYSTEM_FILE).write_text(system, encoding="utf-8")
        try:
            proc = start([exe, *ASK], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=folder)  # fmt: skip
        except OSError as e:
            raise ServiceError(f"Claude Code couldn't be started ({e}).") from None
        assert proc.stdin and proc.stdout and proc.stderr
        stdin, stderr, problems = proc.stdin, proc.stderr, []
        heard = [time.monotonic()]
        timed_out = threading.Event()
        done = threading.Event()

        def send() -> None:  # on its own thread: with a lot of notes, both sides could wait for each other
            with contextlib.suppress(OSError), stdin:
                stdin.write(as_prompt(turns).encode("utf-8"))

        def watch() -> None:
            while not done.wait(0.1):
                if time.monotonic() - heard[0] > self.QUIET_S:
                    timed_out.set()
                if cancel.is_set() or timed_out.is_set():
                    stop(proc)
                    return

        helpers = (send, watch, lambda: problems.append(stderr.read().decode("utf-8", "replace")))
        threads = [threading.Thread(target=f, daemon=True) for f in helpers]
        for t in threads:
            t.start()
        text: list[str] = []
        result: dict = {}
        try:
            for raw in proc.stdout:
                heard[0] = time.monotonic()
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                if m.get("type") == "stream_event":
                    delta = (m.get("event") or {}).get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        text.append(str(delta["text"]))
                        if not cancel.is_set():
                            on_text(text[-1])
                elif m.get("type") == "result":
                    result = m
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass  # it answered, but doesn't exit
        finally:
            done.set()
            stop(proc) if proc.poll() is None else None
            threads[2].join(2)
        if cancel.is_set():
            raise Cancelled
        if timed_out.is_set():
            raise ServiceError("Claude took too long to answer. Try again.")
        if result.get("subtype") == "success" and not result.get("is_error"):
            whole = "".join(text) or str(result.get("result") or "")
            if not text and whole:
                on_text(whole)
            return whole
        said = str(result.get("result") or " ".join(map(str, result.get("errors") or [])) or "".join(problems)).strip()
        log.warning("Claude Code (exit %s): %s", proc.returncode, said[:500])
        low = said.lower()
        if "unknown option" in low:
            raise ServiceError("Your Claude Code is too old for this. Run `claude update` in a terminal, then retry.")
        if "/login" in low or "not logged in" in low or "authenticat" in low or "oauth" in low:
            raise NeedsConnecting("Claude needs you to sign in again.")
        if "prompt is too long" in low:
            raise ServiceError("That's too much text at once for Claude. Ask about fewer notes.")
        raise ServiceError(f"Claude couldn't answer: {said[:300] or 'Claude Code stopped unexpectedly'}")
