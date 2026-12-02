"""The on-screen sign that Dictate is listening: a small dark badge at the top of the screen with a
microphone (a speaker for computer audio) and a waveform that moves with the sound, then an amber wave and
"Transcribing…" until the text arrives. It never takes the focus and clicks go through it, so it can't get
in the way of the app you're typing into.

  Windows  a layered popup window made with Windows' own API (a Tk window would take the focus when
           it's created), on a thread of its own
  Mac      an NSPanel showing the same picture, changed on the main thread (the menu-bar icon's run loop)

Both draw it with Pillow (BadgeArt): the badge's frame, icon and words once, then only the waveform, about
20 times a second and only when it changed, so it costs next to nothing.

It also leaves the state in a small file (recording.json in Dictate's data folder) for the Notes window,
which runs as a separate process. While listening, the file is touched every second; an old file
(Dictate crashed mid-dictation) counts as not recording.
"""

from __future__ import annotations

import array
import contextlib
import json
import logging
import math
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from dictate import paths

log = logging.getLogger(__name__)

RED, AMBER = "#ff453a", "#ffb340"
MAX_AGE_S = 3.0  # an unrefreshed "listening" file older than this is stale
BARS = 11
FRAME_S = 0.05  # 20 pictures a second while something moves


def state_path() -> Path:
    return paths.data_dir() / "recording.json"


def read_state(path: Path | None = None, now: float | None = None) -> str | None:
    """ "listening", "working", or None: what Dictate is doing right now (for the Notes window)."""
    path = path or state_path()
    try:
        age = (now if now is not None else time.time()) - path.stat().st_mtime
        state = json.loads(path.read_text(encoding="utf-8")).get("state")
    except (OSError, ValueError, AttributeError):
        return None
    if age > MAX_AGE_S or state not in ("listening", "working"):
        return None
    return state


def label_for(state: str, computer_audio: bool = False, waiting: bool = False) -> str:
    """What the badge is about, in words (for screen readers, and the text it shows when there's news)."""
    if state == "working":
        return "Transcribing…"
    label = "Recording computer audio" if computer_audio else "Recording"
    return f"{label} · typing waits for your first window" if waiting else label


def shown_text(state: str, waiting: bool = False) -> str:
    """The words on the badge: none while it simply listens (the moving waveform says it)."""
    if state == "working":
        return "Transcribing…"
    return "Typing waits for your first window" if waiting else ""


# -- the waveform -------------------------------------------------------------------------------------------
class Levels:
    """How loud the sound is, block by block (40 ms each), for the waveform: the newest on the right."""

    def __init__(self, bars: int = BARS) -> None:
        self._history: deque[float] = deque([0.0] * bars, maxlen=bars)
        self._smooth = 0.0

    def push(self, pcm: bytes) -> None:
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if not samples:
            return
        if sys.byteorder == "big":
            samples.byteswap()
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768
        level = min(1.0, max(0.0, (20 * math.log10(max(rms, 1e-6)) + 58) / 42))  # -58 dB .. -16 dB
        # up at once, down gently: speech looks lively, not jittery
        self._smooth = level if level > self._smooth else self._smooth * 0.55 + level * 0.45
        self._history.append(self._smooth)

    def bars(self) -> list[float]:
        return list(self._history)

    def reset(self) -> None:
        self._history.extend([0.0] * len(self._history))
        self._smooth = 0.0


_SHAPE = [0.5 + 0.5 * math.sin(math.pi * (i + 0.5) / BARS) for i in range(BARS)]  # taller in the middle


def bar_heights(state: str, levels: list[float], t: float) -> list[float]:
    """Each bar's height, 0 to 1. Listening: the sound. Working: a calm wave going by."""
    if state == "working":
        return [0.25 + 0.3 * (0.5 + 0.5 * math.sin(t * 5.0 - i * 0.65)) for i in range(BARS)]
    return [0.12 + 0.88 * lv * s for lv, s in zip(levels, _SHAPE, strict=False)]


# -- the picture ----------------------------------------------------------------------------------------------
class BadgeArt:
    """Draws the badge. The frame, icon and words are drawn once per state; each picture after that only
    draws the bars."""

    H, PAD, ICON, GAP = 34, 13, 16, 10
    BAR_W, BAR_GAP, BAR_MAX = 3.0, 2.5, 18.0
    SHADOW = 10  # room around the badge for its shadow (Windows draws its own; macOS adds one)

    def __init__(self, scale: float = 1.0, *, shadow: bool = True) -> None:
        self.scale = scale
        self.margin = self.SHADOW if shadow else 0
        self._bases: dict[tuple, tuple[Any, tuple[int, int, int, int]]] = {}
        self._font: Any = None

    def _px(self, v: float) -> int:
        return round(v * self.scale)

    def font(self) -> Any:
        if self._font is None:
            from PIL import ImageFont

            size = round(12.5 * self.scale * 3)
            for name in ("segoeuib.ttf", "seguisb.ttf", "SFNS.ttf", "HelveticaNeue.ttc", "Arial Bold.ttf",
                         "arialbd.ttf", "DejaVuSans-Bold.ttf"):  # fmt: skip
                try:
                    self._font = ImageFont.truetype(name, size)
                    break
                except OSError:
                    continue
            if self._font is None:
                self._font = ImageFont.load_default(size)
        return self._font

    def base(self, state: str, text: str, computer_audio: bool) -> tuple[Any, tuple[int, int, int, int]]:
        """The picture without its bars, and where the bars go (left, top, width, height), cached."""
        key = (state, text, computer_audio)
        if key not in self._bases:
            self._bases[key] = self._draw_base(state, text, computer_audio)
        return self._bases[key]

    def _draw_base(self, state: str, text: str, computer_audio: bool) -> tuple[Any, tuple[int, int, int, int]]:
        from PIL import Image, ImageDraw, ImageFilter

        ss = 3  # drawn 3x bigger and scaled down, for smooth edges
        k = self.scale * ss
        bars_w = BARS * self.BAR_W + (BARS - 1) * self.BAR_GAP
        text_w = self.font().getlength(text) / ss / self.scale if text else 0.0
        w = self.PAD + self.ICON + self.GAP + bars_w + (self.GAP + 2 + text_w if text else 0) + self.PAD + 2
        m = self.margin
        W, H = round((w + 2 * m) * k), round((self.H + 2 * m) * k)
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        box = (m * k, m * k, (m + w) * k - 1, (m + self.H) * k - 1)
        if m:
            shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rounded_rectangle(
                (box[0], box[1] + 2 * k, box[2], box[3] + 2 * k), radius=self.H * k / 2, fill=(0, 0, 0, 90)
            )
            img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(5 * k)))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(box, radius=self.H * k / 2, fill=(22, 22, 25, 240), outline=(255, 255, 255, 26),
                            width=max(1, round(k)))  # fmt: skip
        color = RED if state == "listening" else AMBER
        cx, cy = (m + self.PAD + self.ICON / 2) * k, (m + self.H / 2) * k
        (self._speaker if computer_audio else self._mic)(d, cx, cy, k, color)
        if text:
            x = (m + self.PAD + self.ICON + self.GAP + bars_w + self.GAP + 2) * k
            d.text((x, cy), text, fill=(236, 236, 240, 255), font=self.font(), anchor="lm")
        small = img.resize((max(1, round(W / ss)), max(1, round(H / ss))), Image.Resampling.LANCZOS)
        left = self._px(m + self.PAD + self.ICON + self.GAP)
        top = self._px(m + (self.H - self.BAR_MAX) / 2)
        return small, (left, top, self._px(bars_w) + 1, self._px(self.BAR_MAX) + 1)

    @staticmethod
    def _mic(d: Any, cx: float, cy: float, k: float, color: str) -> None:
        w, h = 6 * k, 10 * k
        d.rounded_rectangle((cx - w / 2, cy - 8.5 * k, cx + w / 2, cy - 8.5 * k + h), radius=w / 2, fill=color)
        line = max(1, round(1.6 * k))
        d.arc((cx - 5.5 * k, cy - 6.5 * k, cx + 5.5 * k, cy + 4 * k), 15, 165, fill=color, width=line)
        d.line((cx, cy + 4 * k, cx, cy + 7.5 * k), fill=color, width=line)
        d.line((cx - 3.2 * k, cy + 7.5 * k, cx + 3.2 * k, cy + 7.5 * k), fill=color, width=line)

    @staticmethod
    def _speaker(d: Any, cx: float, cy: float, k: float, color: str) -> None:
        x = cx - 6 * k
        d.polygon([(x, cy - 2.5 * k), (x + 3 * k, cy - 2.5 * k), (x + 7 * k, cy - 6.5 * k),
                   (x + 7 * k, cy + 6.5 * k), (x + 3 * k, cy + 2.5 * k), (x, cy + 2.5 * k)], fill=color)  # fmt: skip
        line = max(1, round(1.6 * k))
        for r in (4.0, 7.0):
            d.arc((x + 7 * k - r * k, cy - r * k, x + 7 * k + r * k, cy + r * k), -45, 45, fill=color, width=line)

    def frame(self, state: str, text: str, computer_audio: bool, heights: list[float]) -> Any:
        """The whole picture for these bar heights."""
        from PIL import Image, ImageDraw

        base, (left, top, bw, bh) = self.base(state, text, computer_audio)
        ss = 4
        layer = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        k = self.scale * ss
        color = (242, 242, 246, 255) if state == "listening" else (255, 179, 64, 255)
        for i, h in enumerate(heights):
            x = i * (self.BAR_W + self.BAR_GAP) * k
            half = max(self.BAR_W, h * self.BAR_MAX) * k / 2
            mid = bh * ss / 2
            d.rounded_rectangle((x, mid - half, x + self.BAR_W * k, mid + half), radius=self.BAR_W * k / 2, fill=color)
        bars = layer.resize((bw, bh), Image.Resampling.LANCZOS)
        img = base.copy()
        img.alpha_composite(bars, (left, top))
        return img


class Animator:
    """What the badge shows from moment to moment: decides when a new picture is worth drawing."""

    def __init__(self, levels: Levels, art: BadgeArt) -> None:
        self.levels, self.art = levels, art
        self.state = self.text = ""
        self.computer_audio = False
        self._last: tuple | None = None

    def set(self, state: str, text: str, computer_audio: bool) -> None:
        self.state, self.text, self.computer_audio = state, text, computer_audio
        self._last = None

    def next(self, t: float) -> Any:
        """The next picture, or None if it would look the same as the last one."""
        if not self.state:
            return None
        heights = [round(h, 2) for h in bar_heights(self.state, self.levels.bars(), t)]
        key = (self.state, self.text, self.computer_audio, tuple(heights))
        if key == self._last:
            return None
        self._last = key
        return self.art.frame(self.state, self.text, self.computer_audio, heights)


class Indicator:
    """Thread-safe: show(state) from anywhere. state: "listening", "working", anything else hides it."""

    def __init__(self, *, enabled: bool = True, path: Path | None = None) -> None:
        self.enabled = enabled
        self._path = path or state_path()
        self._state = ""
        self._label = ""
        self._touched = 0.0
        self._badge: Any = None
        self._lock = threading.Lock()
        self.levels = Levels()
        with contextlib.suppress(OSError):
            self._path.unlink(missing_ok=True)  # left over from a crash

    def show(self, state: str, *, computer_audio: bool = False, waiting: bool = False) -> None:
        state = state if state in ("listening", "working") else ""
        label = label_for(state, computer_audio, waiting) if state else ""
        with self._lock:
            if (state, label) == (self._state, self._label):
                return
            changed = state != self._state
            self._state, self._label = state, label
        if changed:
            self._write(state)
            if state == "listening":
                self.levels.reset()
        if not self.enabled:
            return
        try:
            badge = self._get_badge()
            if badge is not None:
                badge.show(state, shown_text(state, waiting) if state else "", computer_audio)
        except Exception:
            log.debug("recording badge failed", exc_info=True)

    def level(self, pcm: bytes) -> None:
        """Audio as it comes in (40 ms blocks): the waveform follows it."""
        if self._state == "listening" and self.enabled:
            self.levels.push(pcm)

    def heartbeat(self) -> None:
        """While listening (audio is flowing): keep the Notes window's dot on."""
        if self._state == "listening" and time.monotonic() - self._touched > 1.0:
            self._write("listening")

    def close(self) -> None:
        self.show("")
        if self._badge is not None:
            with contextlib.suppress(Exception):
                self._badge.close()

    def _write(self, state: str) -> None:
        try:
            if state:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"state": state}), encoding="utf-8")
                self._touched = time.monotonic()
            else:
                self._path.unlink(missing_ok=True)
        except OSError:
            log.debug("couldn't write the recording state", exc_info=True)

    def _get_badge(self) -> Any:
        if self._badge is None:
            if sys.platform == "win32":
                self._badge = WindowsBadge(self.levels)
            elif sys.platform == "darwin":
                self._badge = MacBadge(self.levels)
        return self._badge


# -- Windows -------------------------------------------------------------------------------------------
class WindowsBadge:
    """A layered, click-through, never-activated popup window. It lives on a thread of its own that
    pumps its messages; show() queues the new state and wakes that thread, and a timer moves the
    waveform while it's shown."""

    WM_APP, WM_TIMER = 0x8000, 0x0113

    def __init__(self, levels: Levels) -> None:
        self._levels = levels
        self._q: queue.Queue[tuple[str, str, bool] | None] = queue.Queue()
        self.hwnd = 0
        self._thread_id = 0
        self._ready = threading.Event()
        threading.Thread(target=self._run, name="recording-badge", daemon=True).start()
        self._ready.wait(3)

    def show(self, state: str, text: str, computer_audio: bool = False) -> None:
        self._q.put((state, text, computer_audio))
        self._wake()

    def close(self) -> None:
        self._q.put(None)
        self._wake()

    def _wake(self) -> None:
        if self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, self.WM_APP, 0, 0)

    def _run(self) -> None:
        try:
            self._loop()
        except Exception:
            log.exception("recording badge stopped")
        finally:
            self._ready.set()

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32, kernel32 = ctypes.WinDLL("gdi32"), ctypes.WinDLL("kernel32")
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]  # fmt: skip
        user32.GetDC.restype = wintypes.HDC
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        user32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.HDC, ctypes.c_void_p,
            wintypes.COLORREF, ctypes.c_void_p, wintypes.DWORD,
        ]  # fmt: skip
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE,
            wintypes.DWORD,
        ]  # fmt: skip
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]

        # layered | click-through | no taskbar button | always on top | never activated; a hidden popup
        ex = 0x80000 | 0x20 | 0x80 | 0x8 | 0x8000000
        hwnd = user32.CreateWindowExW(
            ex, "STATIC", "Dictate is recording", 0x80000000, 0, 0, 1, 1, None, None, None, None
        )
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd = hwnd
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            scale = user32.GetDpiForSystem() / 96
        except (AttributeError, OSError):
            scale = 1.0
        art = BadgeArt(scale, shadow=True)
        anim = Animator(self._levels, art)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]  # fmt: skip

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte),
                        ("format", ctypes.c_ubyte)]  # fmt: skip

        def paint(img: Any) -> None:
            from PIL import Image

            w, h = img.size
            r, g, b, a = img.convert("RGBa").split()  # premultiplied alpha, as Windows wants it
            data = Image.merge("RGBA", (b, g, r, a)).tobytes()  # and in BGRA order
            screen = user32.GetDC(None)
            mem = gdi32.CreateCompatibleDC(screen)
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            bits = ctypes.c_void_p()
            bmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem, bmp)
            x = (user32.GetSystemMetrics(0) - w) // 2
            y = round(12 * scale) - round(art.margin * scale)
            pos, size, src = wintypes.POINT(x, y), wintypes.SIZE(w, h), wintypes.POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER with the image's own alpha
            user32.UpdateLayeredWindow(
                hwnd, screen, ctypes.byref(pos), ctypes.byref(size), mem, ctypes.byref(src), 0,
                ctypes.byref(blend), 2,
            )  # fmt: skip
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

        timer = 0
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_TIMER and not msg.hWnd:
                if (img := anim.next(time.monotonic())) is not None:
                    paint(img)
                continue
            if msg.message == self.WM_APP and not msg.hWnd:
                while True:
                    try:
                        item = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if item is None:
                        if timer:
                            user32.KillTimer(None, timer)
                        user32.DestroyWindow(hwnd)
                        return
                    state, text, computer_audio = item
                    anim.set(state, text, computer_audio)
                    if state:
                        user32.SetWindowTextW(hwnd, label_for(state, computer_audio))
                        if (img := anim.next(time.monotonic())) is not None:
                            paint(img)
                        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                        # above other always-on-top windows: HWND_TOPMOST, no move / size / activate
                        user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
                        if not timer:
                            timer = user32.SetTimer(None, 0, round(FRAME_S * 1000), None)
                    else:
                        user32.ShowWindow(hwnd, 0)
                        if timer:
                            user32.KillTimer(None, timer)
                            timer = 0
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# -- Mac -----------------------------------------------------------------------------------------------
class MacBadge:
    """An NSPanel showing BadgeArt's picture. The pictures are drawn on a thread of its own; AppKit is only
    touched on the main thread (handed over with callAfter)."""

    def __init__(self, levels: Levels) -> None:
        self._levels = levels
        self._panel: Any = None
        self._view: Any = None
        self._anim: Animator | None = None
        self._lock = threading.Lock()
        self._shown = threading.Event()
        self._thread: threading.Thread | None = None

    def show(self, state: str, text: str, computer_audio: bool = False) -> None:
        with self._lock:
            if self._anim is None:
                from AppKit import NSScreen

                scale = float(NSScreen.mainScreen().backingScaleFactor() or 2.0)
                self._anim = Animator(self._levels, BadgeArt(scale, shadow=False))  # (macOS adds the shadow)
            self._anim.set(state, text, computer_audio)
        if state:
            self._shown.set()
            if self._thread is None:
                self._thread = threading.Thread(target=self._animate, name="recording-badge", daemon=True)
                self._thread.start()
        else:
            self._shown.clear()
            self._main(self._hide)

    def close(self) -> None:
        self.show("", "")

    @staticmethod
    def _main(fn: Any, *args: Any) -> None:
        from PyObjCTools import AppHelper

        AppHelper.callAfter(fn, *args)

    def _animate(self) -> None:
        import io

        while True:  # (it waits, rather than ends, while the badge is hidden: no race when it comes back)
            self._shown.wait()
            started = time.monotonic()
            try:
                with self._lock:
                    img = self._anim.next(started) if self._anim is not None else None
                    scale = self._anim.art.scale if self._anim is not None else 2.0
                if img is not None and self._shown.is_set():
                    buf = io.BytesIO()
                    img.save(buf, "PNG", compress_level=1)
                    self._main(self._put, buf.getvalue(), img.size[0] / scale, img.size[1] / scale)
            except Exception:
                log.debug("recording badge failed", exc_info=True)
            time.sleep(max(0.0, FRAME_S - (time.monotonic() - started)))

    def _make(self) -> None:
        from AppKit import NSBackingStoreBuffered, NSColor, NSImageView, NSMakeRect, NSPanel, NSStatusWindowLevel

        borderless, nonactivating = 0, 1 << 7
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 120, 34), borderless | nonactivating, NSBackingStoreBuffered, False
        )
        panel.setLevel_(NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setIgnoresMouseEvents_(True)
        panel.setHasShadow_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 8))  # all Spaces, stationary, over full screen
        view = NSImageView.alloc().initWithFrame_(NSMakeRect(0, 0, 120, 34))
        panel.setContentView_(view)
        self._panel, self._view = panel, view

    def _put(self, png: bytes, width: float, height: float) -> None:
        try:
            from AppKit import NSImage, NSMakePoint, NSMakeRect, NSScreen
            from Foundation import NSData

            if not self._shown.is_set():
                return
            if self._panel is None:
                self._make()
            image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(png, len(png)))
            image.setSize_((width, height))
            self._view.setImage_(image)
            frame = self._panel.frame()
            if (frame.size.width, frame.size.height) != (width, height):
                self._panel.setFrame_display_(NSMakeRect(frame.origin.x, frame.origin.y, width, height), True)
                self._view.setFrame_(NSMakeRect(0, 0, width, height))
            vf = NSScreen.mainScreen().visibleFrame()
            x = vf.origin.x + (vf.size.width - width) / 2
            y = vf.origin.y + vf.size.height - height - 8
            self._panel.setFrameOrigin_(NSMakePoint(x, y))
            self._panel.orderFrontRegardless()
        except Exception:
            log.debug("recording badge failed", exc_info=True)

    def _hide(self) -> None:
        if self._panel is not None:
            self._panel.orderOut_(None)
