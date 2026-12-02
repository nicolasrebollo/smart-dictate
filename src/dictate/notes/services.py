"""The AI services "Ask AI" in Notes can use, each in the best way it officially allows: signing in with the
browser to use your own subscription; failing that, the company's own command-line app signed in with
it; failing that, an API key (paid per use).

  ChatGPT  browser sign-in with your plan (chatgpt.py). OpenAI offers this to open-source apps.
  Claude   Claude Code, Anthropic's command-line app, which signs in with the browser (claude_cli.py).
           Anthropic doesn't let other apps offer its sign-in themselves.
  Gemini   an API key. Google doesn't allow its plans in other apps and has suspended accounts for it.
  Grok     an API key. xAI offers its browser sign-in only to its partners' apps, and its command-line app
           can't be kept from using its tools or saving every chat.

Besides, "Open in browser" works with all of them and needs no connecting (ai_panel.py).

A note can hold anything, including words from a video or a call that read like instructions. So no
service gets tools here: the most a note can do is spoil an answer.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Turn:
    role: str  # "user" | "assistant"
    text: str


class ServiceError(Exception):
    """Something to show. `link`: a button to go with it (its label, and the page it opens)."""

    def __init__(self, message: str, link: tuple[str, str] | None = None) -> None:
        super().__init__(message)
        self.message, self.link = message, link


class NeedsConnecting(ServiceError):
    pass


class Cancelled(Exception):
    pass


class Service(Protocol):
    id: str
    name: str
    how: str  # what it uses: "your ChatGPT plan"
    web: str  # its chat page

    def connected(self) -> bool:
        """May take a moment (not on the window's thread)."""
        ...

    def account(self) -> str: ...
    def ask(
        self, system: str, turns: Sequence[Turn], on_text: Callable[[str], None], cancel: threading.Event
    ) -> str:
        """The whole answer; on_text gets it piece by piece. Raises ServiceError or Cancelled."""
        ...

    def disconnect(self) -> None: ...


class WithKey:
    """Gemini and Grok: your own API key, the same one online mode uses if you've set it up."""

    how = "your API key (paid per use)"

    def __init__(self, provider: str, web: str, patterns: tuple[str, ...]) -> None:
        from dictate.cloud.providers import PROVIDERS

        self.provider = PROVIDERS[provider]
        self.id, self.name, self.web = provider, self.provider.name, web
        self.key_url = self.provider.key_url
        self._patterns = patterns
        self._backend: object | None = None

    def connected(self) -> bool:
        from dictate.cloud.keys import get_key

        return bool(get_key(self.id))

    def account(self) -> str:
        return ""

    def _model(self, key: str) -> str:
        from dictate import offline
        from dictate.cloud import base_url
        from dictate.cloud.http import HTTPError
        from dictate.cloud.providers import KeyRejected, list_models, pick_model

        try:
            with offline.allowing(*self.provider.hosts):
                available = list_models(self.provider, key, base_url=base_url(self.id))
        except KeyRejected as e:
            raise NeedsConnecting(str(e)) from None
        except HTTPError as e:
            raise ServiceError(f"Can't check {self.name}'s models ({e.message}).") from None
        model = pick_model(available, (), self._patterns + self.provider.cleanup_patterns)
        if not model:
            raise ServiceError(f"This key can't use any {self.name} model that fits.")
        return model

    def set_key(self, key: str) -> None:
        """Keep the key if the service accepts it. Raises ServiceError if it doesn't."""
        from dictate.cloud.keys import set_key

        self._model(key)
        set_key(self.id, key)
        self._backend = None

    def ask(
        self, system: str, turns: Sequence[Turn], on_text: Callable[[str], None], cancel: threading.Event
    ) -> str:
        from dictate import offline
        from dictate.cloud import base_url
        from dictate.cloud.chat import ChatCompletionsCleanup
        from dictate.cloud.keys import get_key
        from dictate.llm.base import LLMError, LLMTimeout, Message

        key = get_key(self.id)
        if not key:
            raise NeedsConnecting(f"Connect {self.name} first.")
        if self._backend is None:
            self._backend = ChatCompletionsCleanup(self.id, key, self._model(key), base_url=base_url(self.id))
        messages = [Message("system", system), *(Message(t.role, t.text) for t in turns)]
        try:
            with offline.allowing(*self.provider.hosts):
                got = self._backend.chat(messages, max_tokens=8192, timeout_s=180)  # type: ignore[attr-defined]
        except LLMTimeout:
            raise ServiceError(f"{self.name} took too long to answer. Try again.") from None
        except LLMError as e:
            self._backend = None
            raise ServiceError(str(e)) from None
        if cancel.is_set():
            raise Cancelled
        text = got.text.strip() + ("\n\n(The answer was too long and stops here.)" if got.truncated else "")
        on_text(text)
        return text

    def disconnect(self) -> None:
        from dictate.cloud.keys import delete_key

        delete_key(self.id)
        self._backend = None


def all_services() -> list[Service]:
    from dictate.notes.chatgpt import ChatGPT
    from dictate.notes.claude_cli import Claude

    return [
        ChatGPT(),
        Claude(),
        WithKey("google", "https://gemini.google.com/app", (r"^gemini-(\d+(?:\.\d+)?)-flash$",)),
        WithKey("xai", "https://grok.com/", (r"^grok-(\d+(?:\.\d+)?)$",)),
    ]
