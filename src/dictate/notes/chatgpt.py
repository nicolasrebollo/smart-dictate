"""ChatGPT with your own ChatGPT plan: "Sign in with ChatGPT" in the browser, no API key and no extra app.

This is OpenAI's own way for open-source apps that run on your computer to use your plan
(developers.openai.com/siwc/token-sharing-open-source):

  - You sign in on OpenAI's page, in your browser, and choose there whether Dictate may use your plan.
    The browser then hands a one-time code to Dictate, at an address only this computer can reach.
  - The first sign-in registers this copy of Dictate with your account (OpenAI gives it an ID).
  - The sign-in is kept in the system keychain. Access lasts an hour and is renewed as needed. Every
    renewal replaces the refresh token, so only one may happen at a time, and it's saved right away.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from collections.abc import Callable, Iterator, Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from dictate import offline
from dictate.cloud import keys
from dictate.cloud.http import _tls
from dictate.notes.services import Cancelled, NeedsConnecting, ServiceError, Turn

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
REVOKE = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS = f"{ISSUER}/.well-known/jwks.json"
API = "https://api.openai.com/v1"  # where the models are, and the "resource" the sign-in is for
HOSTS = ("auth.openai.com", "api.openai.com")
REGISTER = "dynamic_agent_client"  # instead of an ID, the first time: OpenAI answers with ours
PLAN = "chatgpt.tokens.use.direct"  # the permission to use your plan
SCOPES = f"openid profile email offline_access resource.invoke {PLAN}"
CALLBACK = "/auth/callback"
MANAGE_USAGE = "https://chatgpt.com/settings/usage"
SECRET = "chatgpt-sign-in"

_SIGN_IN_AGAIN = {
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused", "subscription_sharing_invalid_user",
}  # fmt: skip
_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded": "You've reached your ChatGPT plan's limit for now (or the limit "
    "you set for Dictate).",
    "subscription_sharing_usage_unavailable": "ChatGPT can't check your plan's usage right now. Try again shortly.",
    "subscription_sharing_user_unavailable": "ChatGPT isn't available right now. Try again shortly.",
    "subscription_sharing_user_not_eligible": "This ChatGPT account can't be used in other apps (a work account "
    "may need its admin to allow it).",
}


class APIError(Exception):
    """OpenAI's answer to a request that didn't work (status 0: it couldn't be reached)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


def _open(req: urllib.request.Request, timeout: float) -> Any:
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_tls())
    except urllib.error.HTTPError as e:
        code = message = ""
        with contextlib.suppress(ValueError, AttributeError):
            data = json.loads(e.read())
            err = data.get("error", data)
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "")
                message = str(err.get("message") or err.get("detail") or "")
            else:  # OAuth: {"error": "invalid_grant", "error_description": "..."}
                code, message = str(err), str(data.get("error_description") or "")
        raise APIError(e.code, code, message[:300]) from None
    except OSError as e:  # (URLError and timeouts too)
        raise APIError(0, "unreachable", str(getattr(e, "reason", e))) from None


def _fetch(url: str, *, form: dict[str, str] | None = None, bearer: str = "", timeout: float = 30) -> Any:
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    data = urlencode(form).encode() if form is not None else None
    with offline.allowing(*HOSTS), _open(urllib.request.Request(url, data=data, headers=headers), timeout) as r:
        raw = r.read()
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise APIError(0, "unexpected", "ChatGPT sent an unexpected reply") from None


# -- checking who signed in -----------------------------------------------------------------------------
def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _signed_by(signed: bytes, signature: bytes, n: int, e: int) -> bool:
    """RSA PKCS#1 v1.5 with SHA-256: builds the one padded message that's right and compares all of it."""
    size = (n.bit_length() + 7) // 8
    if size < 256 or len(signature) != size or int.from_bytes(signature) >= n:
        return False
    digest = _SHA256_PREFIX + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(pow(int.from_bytes(signature), e, n).to_bytes(size), expected)


def verify_id_token(
    token: str, jwks: dict, *, client_id: str, nonce: str | None, now: float | None = None
) -> dict[str, Any]:
    """The claims of an ID token, once its signature, issuer, audience, expiry and nonce are right. Raises
    ValueError otherwise. (nonce None: a renewal, which may not repeat it.)"""
    now = time.time() if now is None else now
    try:
        head, body, sig = token.split(".")
        header, claims, signature = json.loads(_unb64(head)), json.loads(_unb64(body)), _unb64(sig)
        if header.get("alg") != "RS256":
            raise ValueError("unexpected signature type")
        key = next(
            k for k in jwks["keys"]
            if k.get("kty") == "RSA" and k.get("kid") == header.get("kid") and k.get("use", "sig") == "sig"
        )  # fmt: skip
        n, e = int.from_bytes(_unb64(key["n"])), int.from_bytes(_unb64(key["e"]))
        signed = _signed_by(f"{head}.{body}".encode(), signature, n, e)
        audience, expires = claims.get("aud"), float(claims["exp"])
    except (KeyError, TypeError, StopIteration, AttributeError, ValueError) as e:
        raise ValueError(f"the sign-in can't be read or checked ({e.__class__.__name__})") from None
    if not signed:
        raise ValueError("the sign-in's signature is wrong")
    if claims.get("iss") != ISSUER or not claims.get("sub"):
        raise ValueError("the sign-in isn't from OpenAI")
    audiences = audience if isinstance(audience, list) else [audience]
    if client_id not in audiences or (len(audiences) > 1 and claims.get("azp") != client_id):
        raise ValueError("the sign-in is for another app")
    if expires < now - 60:
        raise ValueError("the sign-in has expired")
    if nonce is not None and not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise ValueError("the sign-in doesn't belong to this attempt")
    return claims


# -- the browser's way back -------------------------------------------------------------------------------
_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Dictate</title>
<body style="font:17px system-ui;margin:15vh auto;max-width:28em;padding:0 1em;text-align:center">
<h1 style="font-size:1.3em">{title}</h1><p>You can close this tab and go back to Dictate.</p></body></html>"""


class _Callback:
    """Listens on this computer only (127.0.0.1) for the browser to come back from OpenAI's page."""

    def __init__(self, state: str) -> None:
        self.answer: dict[str, str] | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 5  # a connection that never sends anything doesn't hold things up

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                got = {k: v[0] for k, v in parse_qs(url.query).items()}
                ours = url.path == CALLBACK and hmac.compare_digest(got.get("state", "").encode(), state.encode())
                if not ours or outer.answer is not None:  # not from this sign-in: ignore it and keep waiting
                    self.send_error(404)
                    return
                outer.answer = got
                title = "Not signed in" if "error" in got else "Almost done: finishing the sign-in"
                page = _PAGE.format(title=title).encode()
                self.send_response(200)
                for name, value in (
                    ("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(page))),
                    ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                    ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'"),
                ):  # fmt: skip
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *_: Any) -> None:
                pass  # its address holds the one-time code

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = 0.3
        self.redirect_uri = f"http://127.0.0.1:{self.server.server_port}{CALLBACK}"

    def wait(self, cancel: threading.Event, timeout_s: float) -> dict[str, str]:
        deadline = time.monotonic() + timeout_s
        while self.answer is None:
            if cancel.is_set():
                raise Cancelled
            if time.monotonic() > deadline:
                raise ServiceError("The sign-in wasn't finished in the browser. Try again.")
            self.server.handle_request()
        return self.answer

    def close(self) -> None:
        self.server.server_close()


class ChatGPT:
    id = "chatgpt"
    name = "ChatGPT"
    how = "your ChatGPT plan"
    web = "https://chatgpt.com/"

    def __init__(self, open_browser: Callable[[str], Any] = webbrowser.open) -> None:
        self._browser = open_browser
        self._lock = threading.RLock()  # one renewal at a time
        self._saved: dict[str, Any] | None = None
        self._jwks: dict | None = None
        self._model = ""

    # -- what's kept in the keychain --------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        with self._lock:
            if self._saved is None:
                try:
                    data = json.loads(keys.get_secret(SECRET) or "{}")
                except ValueError:
                    data = {}
                self._saved = data if isinstance(data, dict) else {}
            return self._saved

    def _store(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._saved = record  # in use from now on, even if the keychain refuses it
            keys.set_secret(SECRET, json.dumps(record))

    def connected(self) -> bool:
        r = self._load()
        return bool(r.get("refresh_token")) and PLAN in r.get("scopes", [])

    def account(self) -> str:
        return str(self._load().get("email", ""))

    # -- signing in ---------------------------------------------------------------------------------------------
    def connect(self, cancel: threading.Event, *, other_account: bool = False) -> None:
        """Sign in with the browser. Raises Cancelled, or ServiceError with something to show."""
        record = dict(self._load())
        if not record.get("ext_agent_host_id"):  # this computer's ID: kept from before the first sign-in on
            record["ext_agent_host_id"] = f"urn:uuid:{uuid.uuid4()}"
            self._store(record)
        if other_account:  # a registration of its own (an ID belongs to one account); saved once it works
            record = {"ext_agent_host_id": record["ext_agent_host_id"]}
        known = str(record.get("client_id", ""))
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        callback = _Callback(state)
        try:
            params = {
                "client_id": known or REGISTER,
                **({} if known else {"agent_name_hint": "Dictate"}),
                "ext_agent_host_id": record["ext_agent_host_id"],
                **({"id_token_hint": record["id_token"]} if known and record.get("id_token") else {}),
                **({"prompt": "consent"} if known and PLAN not in record.get("scopes", [PLAN]) else {}),
                "response_type": "code",
                "redirect_uri": callback.redirect_uri,
                "scope": SCOPES,
                "resource": API,
                "state": state,
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            }
            self._browser(f"{AUTHORIZE}?{urlencode(params)}")
            answer = callback.wait(cancel, timeout_s=300)
        finally:
            callback.close()
        if answer.get("error") == "access_denied":
            raise ServiceError("You didn't allow it, so Dictate isn't connected to ChatGPT.")
        if "error" in answer or not answer.get("code"):
            raise ServiceError(f"ChatGPT couldn't sign you in ({answer.get('error', 'no code')}). Try again.")
        given = answer.get("client_id", "")
        if (known and given not in ("", known)) or (not known and given in ("", REGISTER)):
            raise ServiceError("ChatGPT didn't finish registering Dictate. Try again.")
        client_id = known or given
        try:
            tokens = _fetch(TOKEN, form={
                "grant_type": "authorization_code", "client_id": client_id, "code": answer["code"],
                "code_verifier": verifier, "redirect_uri": callback.redirect_uri, "resource": API,
            })  # fmt: skip
            claims = self._verify(tokens.get("id_token", ""), client_id, nonce)
        except APIError as e:
            raise ServiceError(self._explain(e)) from None
        except ValueError as e:
            log.warning("ChatGPT sign-in: %s", e)
            raise ServiceError("ChatGPT's answer to the sign-in couldn't be verified. Try again.") from None
        if known and record.get("subject") and claims["sub"] != record["subject"]:
            raise ServiceError("That's a different ChatGPT account. To switch, choose “Use a different account”.")
        record.update(client_id=client_id, issuer=ISSUER, subject=claims["sub"], email=claims.get("email", ""))
        self._keep(record, tokens)
        self._model = ""
        if not self.connected():
            raise ServiceError(
                "You're signed in, but Dictate isn't allowed to use your ChatGPT plan. Connect again and allow it."
            )

    def _verify(self, id_token: str, client_id: str, nonce: str | None) -> dict[str, Any]:
        with self._lock:
            for fresh in (False, True):  # OpenAI may have changed its keys since they were fetched
                if self._jwks is None or fresh:
                    self._jwks = _fetch(JWKS)
                try:
                    return verify_id_token(id_token, self._jwks, client_id=client_id, nonce=nonce)
                except ValueError:
                    if fresh:
                        raise
        raise AssertionError  # (never reached)

    def _keep(self, record: dict[str, Any], tokens: dict[str, Any]) -> None:
        try:
            record["access_token"] = str(tokens["access_token"])
            record["refresh_token"] = str(tokens.get("refresh_token") or record.get("refresh_token") or "")
            record["expires_at"] = time.time() + float(tokens.get("expires_in", 3600))
        except (KeyError, TypeError, ValueError):
            raise ServiceError("ChatGPT sent an unexpected reply. Try again.") from None
        if tokens.get("scope"):
            record["scopes"] = str(tokens["scope"]).split()
        if tokens.get("id_token"):
            record["id_token"] = str(tokens["id_token"])
        try:
            self._store(record)
        except Exception:
            log.exception("couldn't save the ChatGPT sign-in in the system keychain")

    def _access(self, *, renew: bool = False) -> str:
        """A working access token."""
        with self._lock:
            record = dict(self._load())
            if not self.connected():
                raise NeedsConnecting("Connect ChatGPT first.")
            if not renew and record.get("access_token") and record.get("expires_at", 0) - time.time() > 120:
                return str(record["access_token"])
            try:
                tokens = _fetch(TOKEN, form={
                    "grant_type": "refresh_token", "client_id": record["client_id"],
                    "refresh_token": record["refresh_token"], "resource": API,
                })  # fmt: skip
            except APIError as e:
                self._gone(e)
                raise ServiceError(self._explain(e)) from None
            if tokens.get("id_token"):
                try:
                    if self._verify(tokens["id_token"], record["client_id"], None)["sub"] != record["subject"]:
                        raise ValueError("it's for another account")
                except (APIError, ValueError) as e:  # the new tokens work; only the copy for next time is left out
                    log.warning("ChatGPT renewal: ID token not kept (%s)", e)
                    tokens = {k: v for k, v in tokens.items() if k != "id_token"}
            self._keep(record, tokens)
            if not self.connected():
                raise NeedsConnecting("Dictate is no longer allowed to use your ChatGPT plan. Connect it again.")
            return str(record["access_token"])

    def _gone(self, e: APIError) -> None:
        """The sign-in no longer works: forget it, so the panel offers to connect again."""
        if e.code in _SIGN_IN_AGAIN:
            self._forget(keep_id_token=True)
            raise NeedsConnecting("ChatGPT needs you to sign in again.") from None

    def _forget(self, *, keep_id_token: bool = False) -> None:
        """Keeps this copy of Dictate's registration, for signing in to the same account again."""
        drop = {"access_token", "refresh_token", "expires_at", "scopes"} | (set() if keep_id_token else {"id_token"})
        with contextlib.suppress(Exception):
            self._store({k: v for k, v in self._load().items() if k not in drop})

    def disconnect(self) -> None:
        """Sign out, here and at OpenAI."""
        with self._lock:
            record = dict(self._load())
            if token := record.get("refresh_token"):
                try:
                    _fetch(REVOKE, timeout=10, form={
                        "token": token, "token_type_hint": "refresh_token", "client_id": record["client_id"],
                    })  # fmt: skip
                except APIError as e:
                    log.warning("couldn't tell OpenAI about signing out: %s", e)
            self._forget()

    # -- asking ----------------------------------------------------------------------------------------------------
    def _pick_model(self, token: str) -> str:
        if not self._model:
            listed = _fetch(f"{API}/models", bearer=token).get("models", [])
            usable = [m["slug"] for m in listed if m.get("visibility") == "list" and m.get("slug")]
            if not usable:
                raise ServiceError("Your ChatGPT plan has no models for other apps right now.")
            self._model = usable[0]
        return self._model

    def ask(
        self, system: str, turns: Sequence[Turn], on_text: Callable[[str], None], cancel: threading.Event
    ) -> str:
        for renewed in (False, True):
            token = self._access(renew=renewed)
            answer: list[str] = []
            try:
                body = {
                    "model": self._pick_model(token),
                    "instructions": system,
                    "input": [{"role": t.role, "content": t.text} for t in turns],
                    "store": False,
                    "stream": True,
                }
                for piece in self._stream(token, body, cancel):
                    answer.append(piece)
                    on_text(piece)
                return "".join(answer)
            except APIError as e:
                self._gone(e)
                if e.status == 401 and not renewed and not answer:
                    continue  # it stopped working before its time: once more with a new one
                limit = e.code == "subscription_sharing_usage_limit_exceeded"
                link = ("Manage usage", MANAGE_USAGE) if limit else None
                raise ServiceError(self._explain(e), link) from None
        raise AssertionError  # (never reached)

    @staticmethod
    def _stream(token: str, body: dict, cancel: threading.Event) -> Iterator[str]:
        req = urllib.request.Request(
            f"{API}/responses",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )  # fmt: skip
        with offline.allowing(*HOSTS), _open(req, timeout=180) as r:
            try:
                for raw in r:
                    if cancel.is_set():
                        raise Cancelled
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or line == "data: [DONE]":
                        continue
                    event = json.loads(line[5:])
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        yield str(event.get("delta", ""))
                    elif kind == "response.completed":
                        return
                    elif kind in ("response.failed", "response.incomplete", "error"):
                        response = event.get("response") or {}
                        err = response.get("error") or response.get("incomplete_details") or event.get("error") or event
                        code = str(err.get("code") or err.get("reason") or kind)
                        raise APIError(200, code, str(err.get("message") or ""))
            except (OSError, ValueError) as e:
                raise APIError(0, "interrupted", str(e)) from None
        raise APIError(0, "interrupted", "the answer stopped part-way")

    @staticmethod
    def _explain(e: APIError) -> str:
        log.warning("ChatGPT: %s", e)
        if e.code in _MESSAGES:
            return _MESSAGES[e.code]
        if e.code == "interrupted":
            return "The connection to ChatGPT was lost part-way. Try again."
        if e.status == 0:
            return "Can't reach ChatGPT. Check your internet connection."
        if e.status == 429:
            return "ChatGPT is getting too many requests. Try again in a minute."
        if e.status >= 500:
            return "ChatGPT has a problem right now. Try again shortly."
        if "context" in e.code or "too_large" in e.code or e.status == 413:
            return "That's too much text at once for ChatGPT. Ask about fewer notes."
        return f"ChatGPT couldn't do that ({e.message or e.code or e.status})."
