"""API keys for the online services: kept in the system keychain (Windows Credential Manager, macOS
Keychain), never in the settings file. Source checkouts can also use environment variables
(DICTATE_OPENAI_KEY, DICTATE_ANTHROPIC_KEY, DICTATE_GOOGLE_KEY, DICTATE_XAI_KEY)."""

from __future__ import annotations

import logging
import os
import secrets
import sys

log = logging.getLogger(__name__)

SERVICE = "Dictate"


def _env(provider: str) -> str:
    return os.environ.get(f"DICTATE_{provider.upper()}_KEY", "").strip()


def get_key(provider: str) -> str:
    if env := _env(provider):
        return env
    try:
        import keyring

        return keyring.get_password(SERVICE, provider) or ""
    except Exception:
        log.exception("couldn't read the %s key from the system keychain", provider)
        return ""


def set_key(provider: str, key: str) -> None:
    import keyring

    keyring.set_password(SERVICE, provider, key.strip())


# Windows keeps at most 2560 bytes (1280 characters) per entry, less than a sign-in needs: a longer secret
# is split over several, and its main entry says which. They're written before the main entry changes, so
# a crash half-way leaves the old secret working.
_PART = 1200
_PARTS = "dictate-parts:"


def get_secret(name: str) -> str:
    """A secret saved with set_secret ("" if there's none)."""
    try:
        import keyring

        value = keyring.get_password(SERVICE, name) or ""
        if not value.startswith(_PARTS):
            return value
        parts = [keyring.get_password(SERVICE, part) for part in _part_names(name, value)]
        return "" if None in parts else "".join(p or "" for p in parts)
    except Exception:
        log.exception("couldn't read %s from the system keychain", name)
        return ""


def set_secret(name: str, value: str) -> None:
    """Raises if the keychain refuses it."""
    import keyring

    old = keyring.get_password(SERVICE, name) or ""
    if sys.platform == "win32" and len(value) > _PART:
        pieces = [value[i : i + _PART] for i in range(0, len(value), _PART)]
        main = f"{_PARTS}{secrets.token_hex(4)}:{len(pieces)}"
        for part, piece in zip(_part_names(name, main), pieces, strict=True):
            keyring.set_password(SERVICE, part, piece)
    else:
        main = value
    keyring.set_password(SERVICE, name, main)
    for part in _part_names(name, old):
        delete_key(part)


def _part_names(name: str, main: str) -> list[str]:
    if not main.startswith(_PARTS):
        return []
    tag, count = main.removeprefix(_PARTS).split(":")
    return [f"{name}.{tag}.{i}" for i in range(int(count))]


def delete_key(provider: str) -> None:
    try:
        import keyring

        keyring.delete_password(SERVICE, provider)
    except Exception:
        log.debug("no %s key to delete", provider, exc_info=True)
