"""GoPro camera check for the tin and card jigs: film the 1% outline, then measure each piece against its print.

No window code here. The camera is only ever read from the GoPro receiver's window on this PC: nothing is clicked,
sent or uploaded. The laser moves are Studio's own checks (machine.dot_points and machine.trace_outline).

  Viewer / Film    read the receiver's window; keep the pictures in one temporary file
  drive            the laser part, on Studio's own worker: 1% dots (cards), then one 1% lap per piece
  BedMap           picture pixels <-> millimetres from job zero, taught by the laser's own dot
  analyse          time-lapse pictures, each piece's real edge, and how far its print is from it

What it is worth (Dec 25-26, 2026, nine tins and ten cards): side to side about half a millimetre or better; front
to back about a millimetre on tins, because the camera looks along the bed. Moves are only ever suggestions.
"""
from __future__ import annotations

import logging
import ctypes
import io
import json
import math
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

RECEIVER = "HASK | GoPro MAX - Wi-Fi receiver"
BACKDROP = (30, 24, 16)          # the receiver's own background, blue-green-red
BUTTON_BAR = (44, 36, 21)
LAG = .44                        # seconds the receiver runs behind the laser; refined from every recording
MIN_WIDTH = 900                  # a narrower picture than this measures poorly
MAX_MOVE = 12.0                  # mm; a bigger suggestion means something else is wrong
MAX_TURN = 9.0                   # degrees; the same for how far a card may sit turned
# Smaller than this is within the camera's own error, so it counts as lined up: side to side, front to back (mm).
# On nine tins placed by eye the camera read up to 0.9 and 1.3; on the ten cards up to 0.4 and 0.6.
CLOSE = dict(Tin=(.6, 1.3), Card=(.4, .6))
TURN = .25                       # degrees; a smaller turn is within what the camera can tell
HANDS = 4                        # pictures are measured side by side; the rest of the PC stays usable
clock = time.perf_counter


log = logging.getLogger(__name__)


class CameraError(Exception):
    pass


# ---------------------------------------------------------------- reading the receiver
class Viewer:
    """The receiver's window, read as a picture. Use it from one thread."""

    def __init__(self, title=RECEIVER):
        self.title, self.h = title, None

    def __enter__(self):
        from ctypes import wintypes as w
        u, g = self.u, self.g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        P = ctypes.c_void_p
        for f, r, a in ((u.GetWindowDC, w.HDC, [w.HWND]), (u.ReleaseDC, ctypes.c_int, [w.HWND, w.HDC]),
                        (g.CreateCompatibleDC, w.HDC, [w.HDC]), (g.DeleteDC, w.BOOL, [w.HDC]),
                        (g.DeleteObject, w.BOOL, [w.HGDIOBJ]),
                        (g.CreateCompatibleBitmap, w.HBITMAP, [w.HDC, ctypes.c_int, ctypes.c_int]),
                        (g.SelectObject, w.HGDIOBJ, [w.HDC, w.HGDIOBJ]), (u.PrintWindow, w.BOOL, [w.HWND, w.HDC, w.UINT]),
                        (u.FindWindowW, w.HWND, [w.LPCWSTR, w.LPCWSTR]), (u.IsIconic, w.BOOL, [w.HWND]),
                        (u.ShowWindow, w.BOOL, [w.HWND, ctypes.c_int]),
                        (u.SetWindowPos, w.BOOL, [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]),
                        (u.GetWindowRect, w.BOOL, [w.HWND, P]),
                        (g.GetDIBits, ctypes.c_int, [w.HDC, w.HBITMAP, w.UINT, w.UINT, P, P, w.UINT])):
            f.restype, f.argtypes = r, a
        try:      # true pixels for this thread only; Studio's own scaling is left alone
            u.SetThreadDpiAwarenessContext.restype, u.SetThreadDpiAwarenessContext.argtypes = P, [P]
            self.old_dpi = u.SetThreadDpiAwarenessContext(P(-4))
        except AttributeError:
            self.old_dpi = None
        self.dc = self.mem = self.bmp = None
        try:
            self._open()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _open(self):
        from ctypes import wintypes as w
        u, g = self.u, self.g
        self.h = u.FindWindowW(None, self.title)
        if not self.h:
            raise CameraError("The GoPro receiver isn't open. Open it and start the GoPro's live view.")
        if u.IsIconic(self.h):      # bring it back by itself, behind the other windows, without taking the keyboard
            u.ShowWindow(self.h, 4)
            u.SetWindowPos(self.h, w.HWND(1), 0, 0, 0, 0, 0x13)
            time.sleep(.6)          # let it draw a fresh picture
            if u.IsIconic(self.h):
                raise CameraError("The GoPro receiver is minimized and would not come back up.")
        rc = self.rect = w.RECT()
        u.GetWindowRect(self.h, ctypes.byref(rc))
        W, H = self.size = rc.right - rc.left, rc.bottom - rc.top

        class Header(ctypes.Structure):
            _fields_ = [("s", w.DWORD), ("w", w.LONG), ("h", w.LONG), ("p", w.WORD), ("b", w.WORD), ("c", w.DWORD),
                        ("i", w.DWORD), ("x", w.LONG), ("y", w.LONG), ("u", w.DWORD), ("m", w.DWORD)]
        self.head = Header(40, W, -H, 1, 32, 0, 0, 0, 0, 0, 0)
        self.buf = np.empty((H, W, 4), np.uint8)
        self.dc = u.GetWindowDC(self.h)
        self.mem = g.CreateCompatibleDC(self.dc)
        self.bmp = g.CreateCompatibleBitmap(self.dc, W, H)
        self.old = g.SelectObject(self.mem, self.bmp)

    def __exit__(self, *_):
        if self.bmp:
            self.g.SelectObject(self.mem, self.old)
            self.g.DeleteObject(self.bmp)
        if self.mem:
            self.g.DeleteDC(self.mem)
        if self.dc:
            self.u.ReleaseDC(self.h, self.dc)
        self.dc = self.mem = self.bmp = None
        if self.old_dpi:
            self.u.SetThreadDpiAwarenessContext(self.old_dpi)

    def grab(self):
        """The whole window, blue-green-red. The array is reused by the next grab."""
        if self.u.IsIconic(self.h) or not self.u.PrintWindow(self.h, self.mem, 2):
            raise CameraError("The GoPro receiver was closed or minimized.")
        self.u.GetWindowRect(self.h, ctypes.byref(self.rect))
        if (self.rect.right - self.rect.left, self.rect.bottom - self.rect.top) != self.size:
            raise CameraError("The GoPro receiver's window changed size.")
        self.g.GetDIBits(self.mem, self.bmp, 0, self.size[1], self.buf.ctypes.data, ctypes.byref(self.head), 0)
        return self.buf[..., :3]


def picture_box(window):
    """Where the video sits inside the receiver's window: (top, bottom, left, right).
    Round it are plain backdrop, a status line above and a button bar below. On a scaled screen the window is drawn
    smaller than its outline, and the rest of the copy is pure black."""
    drawn = window.any(-1)
    window = window[:np.flatnonzero(drawn.any(1))[-1] + 1, :np.flatnonzero(drawn.any(0))[-1] + 1] if drawn.any() else window
    def far(colour):
        return np.abs(window.astype(np.int16) - colour).max(-1) > 3
    other = far(BACKDROP)
    rows = np.flatnonzero((other.mean(1) > .25) & (far(BUTTON_BAR).mean(1) > .7))
    if len(rows):
        rows = max(np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1), key=len)      # not the title or the status line
    cols = np.flatnonzero(other[rows[0]:rows[-1] + 1].mean(0) > .1) if len(rows) >= 100 else []
    if len(cols):
        cols = max(np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1), key=len)      # not the window's thin frame
    if len(cols) < 100:
        raise CameraError("The receiver is open but shows no GoPro picture yet.")
    return int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1


def live_picture(title=RECEIVER):
    """One current GoPro picture (blue-green-red), for the view in the tab."""
    with Viewer(title) as v:
        window = v.grab()
        y0, y1, x0, x1 = picture_box(window)
        return window[y0:y1, x0:x1].copy()


class Film:
    """Pictures with their times, kept on this PC in one temporary file and deleted after measuring."""

    def __init__(self, path):
        self.path, self.times, self.index = Path(path), [], []
        self.file = open(self.path, "w+b")
        self.lock = threading.Lock()
        self.shape = None

    def add(self, t, picture):
        out = io.BytesIO()
        Image.fromarray(picture[..., ::-1]).save(out, "JPEG", quality=95, subsampling=0)
        data = out.getvalue()
        with self.lock:
            self.file.seek(0, 2)
            self.index.append((self.file.tell(), len(data)))
            self.file.write(data)
            self.times.append(t)
        self.shape = picture.shape

    def __len__(self):
        return len(self.times)

    def __getitem__(self, i):
        with self.lock:
            at, n = self.index[i]
            self.file.seek(at)
            data = self.file.read(n)
        return np.asarray(Image.open(io.BytesIO(data)))[..., ::-1]

    def close(self):
        self.file.close()
        self.path.unlink(missing_ok=True)

    def keep(self, log, targets):
        """Leave the film on disk with what is needed to measure it again: for a check that could not be read."""
        self.file.close()
        note = dict(times=self.times, index=self.index, shape=self.shape, states=log.states, pulses=log.pulses,
                    start=log.start, end=log.end, targets=[vars(t) for t in targets])
        (self.path.parent / "film.json").write_text(json.dumps(note, default=float), encoding="utf-8")
        self.path.replace(self.path.with_name("film.kept"))


def kept_recording(folder):
    """A kept film as it was when it was filmed."""
    note = json.loads((Path(folder) / "film.json").read_text(encoding="utf-8"))
    film = Film.__new__(Film)
    film.path, film.times, film.index, film.shape = Path(folder) / "film.kept", note["times"], note["index"], tuple(note["shape"])
    film.file, film.lock = open(film.path, "rb"), threading.Lock()
    log = Log()
    log.states, log.pulses, log.start, log.end = note["states"], note["pulses"], note["start"], note["end"]
    targets = [Target(**t) for t in note["targets"]]
    return Recording(film, np.array(film.times), (film.shape[1] / 2, film.shape[0] / 2), log, targets)


class Camera(threading.Thread):
    """Films the receiver until told to stop."""

    def __init__(self, film, title=RECEIVER):
        super().__init__(daemon=True)
        self.film, self.title = film, title
        self.done, self.error = threading.Event(), None

    def run(self):
        try:
            with Viewer(self.title) as v:
                y0, y1, x0, x1 = picture_box(v.grab())
                last = None
                while not self.done.is_set():
                    window = v.grab()
                    t = clock()
                    view = window[y0:y1, x0:x1]
                    if last is None or not np.array_equal(view, last):
                        last = view.copy()
                        self.film.add(t, last)
                    time.sleep(.003)
        except Exception as e:
            self.error = str(e) or type(e).__name__


# ---------------------------------------------------------------- the laser part
@dataclass
class Target:
    """One tin or card: where Studio will print now, and the piece's real size."""
    index: int
    noun: str
    path: list                    # the closed 1% lap, millimetres from job zero
    centre: tuple                 # centre of the print's outline on the bed
    dots: list = field(default_factory=list)
    diameter: float = 0.0         # round tins: outside diameter
    card: tuple | None = None     # flat cards: width, height, corner radius
    tilt: float = 0.0

    @property
    def name(self):
        return f"{self.noun} {self.index + 1}"


def short_steps(path, step=4.0):
    """The same path in short moves, so the head's position is known all the way round."""
    out = []
    for a, b in zip(path, path[1:]):
        n = max(1, math.ceil(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n)]
    return out + [tuple(path[-1])]


class Log:
    """What the laser reported and when, on the camera's clock."""

    def __init__(self):
        self.states, self.pulses, self.phase = [], [], None
        self.start = self.end = None

    def watch(self, event, value):
        if event == "status" and value.wpos:
            self.states.append((clock(), value.wpos[0], value.wpos[1]))
        elif event == "sent" and self.phase == "dots" and re.fullmatch(r"G1 F\d+ M5 S[1-9]\d*", value):
            self.pulses.append(clock() + .02)      # pointer_pulse arms, then lights the dot straight after


def drive(g, targets, log, feed=1500, cancel=None, shutdown=None, progress=None, status=None):
    """Runs on Studio's worker. Beam off between pieces; back at job zero at the end."""
    from . import machine
    keep = g.observer

    def watch(event, value):
        log.watch(event, value)
        keep(event, value)
    g.observer = watch
    try:
        log.start = clock()
        spots = [p for t in targets for p in t.dots]
        if spots:
            log.phase = "dots"
            machine.dot_points(g, spots, 3000, cancel=cancel, progress=progress, status=status, shutdown=shutdown)
        log.phase = "laps"
        st = machine.trace_outline(g, [t.path for t in targets], feed, cancel=cancel, progress=progress, status=status,
                                   illuminate=True, shutdown=shutdown)
        log.end = clock()
        return st
    finally:
        g.observer = keep


# ---------------------------------------------------------------- small numeric tools
def _fit(residual, x, scale, rounds=60):
    """Levenberg-Marquardt least squares with a numeric slope."""
    x, scale = np.array(x, float), np.array(scale, float)
    lam, r = 1e-3, residual(x)
    for _ in range(rounds):
        slope = np.stack([(residual(x + step) - r) for step in np.diag(scale)], 1)
        A = slope.T @ slope
        moved = False
        for _ in range(8):
            try:
                y = x - np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-12), slope.T @ r) * scale
            except np.linalg.LinAlgError:
                lam *= 5
                continue
            ry = residual(y)
            if np.isfinite(ry).all() and ry @ ry < r @ r:
                gain = 1 - (ry @ ry) / (r @ r + 1e-30)
                x, r, lam, moved = y, ry, max(lam * .3, 1e-9), True
                break
            lam *= 5
        if not moved or gain < 1e-7:
            break
    return x


def _soft(r, size):
    """Less weight for far-off readings, so one reflection can't pull the answer."""
    return np.sign(r) * np.sqrt(np.where(np.abs(r) < size, r * r, 2 * size * np.abs(r) - size * size))


def _plane(P, Q):
    """The flat-plane match P -> Q (four or more points)."""
    m1, m2, s1, s2 = P.mean(0), Q.mean(0), 1 / (P.std() + 1e-9), 1 / (Q.std() + 1e-9)
    a, b, A = (P - m1) * s1, (Q - m2) * s2, []
    for (x, y), (X, Y) in zip(a, b):
        A += [[x, y, 1, 0, 0, 0, -X * x, -X * y, -X], [0, 0, 0, x, y, 1, -Y * x, -Y * y, -Y]]
    h = np.linalg.svd(np.array(A))[2][-1].reshape(3, 3)
    G = np.array([[1 / s2, 0, m2[0]], [0, 1 / s2, m2[1]], [0, 0, 1]]) @ h @ np.array([[s1, 0, -s1 * m1[0]], [0, s1, -s1 * m1[1]], [0, 0, 1]])
    with np.errstate(all="ignore"):
        return G / G[2, 2]


def _planes(P, Q):
    """Many matches at once: P and Q are (matches, points, 2)."""
    m1, m2 = P.mean(1, keepdims=True), Q.mean(1, keepdims=True)
    s1, s2 = (1 / (a.std((1, 2)) + 1e-9) for a in (P, Q))
    (x, y), (X, Y) = (np.moveaxis((a - m) * f[:, None, None], -1, 0) for a, m, f in ((P, m1, s1), (Q, m2, s2)))
    o, z = np.ones_like(x), np.zeros_like(x)
    A = np.concatenate([np.stack([x, y, o, z, z, z, -X * x, -X * y, -X], -1), np.stack([z, z, z, x, y, o, -Y * x, -Y * y, -Y], -1)], 1)
    h = np.linalg.svd(A)[2][:, -1].reshape(-1, 3, 3)
    one, two = np.zeros_like(h), np.zeros_like(h)
    one[:, 0, 0] = one[:, 1, 1] = s1
    one[:, :2, 2], one[:, 2, 2] = -s1[:, None] * m1[:, 0], 1
    two[:, 0, 0] = two[:, 1, 1] = 1 / s2
    two[:, :2, 2], two[:, 2, 2] = m2[:, 0], 1
    return two @ h @ one


def _misses(G, q, mm):
    """How far off every point is under each of the matches G, in mm."""
    v = np.einsum("nij,pj->npi", G, q)
    with np.errstate(all="ignore"):
        e = np.hypot(*np.moveaxis(v[..., :2] / v[..., 2:] - mm, -1, 0))
    return np.where(np.isfinite(e), e, 1e9)


def _blur(a, sigma, axis=None, slope=False):
    n = max(1, int(3.5 * sigma + .5))
    k = np.arange(-n, n + 1)
    w = np.exp(-.5 * (k / sigma) ** 2)
    w = w / w.sum()
    if slope:
        w = k * w / sigma ** 2
    for ax in ((0, 1) if axis is None else (axis,)):
        pad = [(0, 0)] * a.ndim
        pad[ax] = (n, n)
        b = np.moveaxis(np.pad(a, pad, "edge"), ax, -1)
        a = np.moveaxis(sum(w[j] * b[..., j:b.shape[-1] - 2 * n + j] for j in range(2 * n + 1)), -1, ax)
    return a


def _sample(im, p):
    """Picture values between pixels; p is x, y."""
    x, y = p[..., 0], p[..., 1]
    x0, y0 = np.clip(x.astype(int), 0, im.shape[1] - 2), np.clip(y.astype(int), 0, im.shape[0] - 2)
    fx, fy = np.clip(x - x0, 0, 1), np.clip(y - y0, 0, 1)
    if im.ndim == 3:
        fx, fy = fx[..., None], fy[..., None]
    return ((im[y0, x0] * (1 - fx) + im[y0, x0 + 1] * fx) * (1 - fy)
            + (im[y0 + 1, x0] * (1 - fx) + im[y0 + 1, x0 + 1] * fx) * fy)


def _blue(picture):
    """How much bluer than its surroundings each pixel is: the 1% dot."""
    p = picture.astype(np.float32)
    return p[..., 0] * 1.3 - p[..., 1] * .65 - p[..., 2] * .65


def _blue_fast(picture):
    p = picture.astype(np.int16)
    return 2 * p[..., 0] - p[..., 1] - p[..., 2]     # the same measure, on a scale 1/.65 larger


def _spot(m, at=None, reach=None, whole=False):
    """Middle and strength of the brightest spot, by weight, finer than a pixel.
    whole: only a spot whose own top is within reach counts, not the skirt of a brighter light outside it."""
    y0 = x0 = 0
    if at is not None:
        r = int(reach) + 6
        cx, cy = (int(np.clip(round(float(v)), 0, n - 1)) for v, n in zip(at, m.shape[::-1]))
        y0, x0 = max(0, cy - r), max(0, cx - r)
        m = m[y0:cy + r + 1, x0:cx + r + 1]
    g = _blur(m, .7)
    if at is not None:
        yy, xx = np.mgrid[:g.shape[0], :g.shape[1]]
        if whole:
            round_it = np.pad(g, 1, constant_values=np.inf)
            tops = np.ones(g.shape, bool)
            for dy, dx in ((0, 1), (1, 0), (1, 2), (2, 1), (0, 0), (0, 2), (2, 0), (2, 2)):
                tops &= g >= round_it[dy:dy + g.shape[0], dx:dx + g.shape[1]]
            all_of_it, g = g, np.where(tops, g, 0)
        g = np.where(np.hypot(xx + x0 - at[0], yy + y0 - at[1]) <= reach, g, 0)
    y, x = np.unravel_index(g.argmax(), g.shape)
    top = float(g[y, x])
    if at is not None and whole:
        g = all_of_it
    s = (slice(max(0, y - 5), min(g.shape[0], y + 6)), slice(max(0, x - 5), min(g.shape[1], x + 6)))
    w = (g[s] - .35 * top).clip(0)
    if top <= 0 or w.sum() <= 0:
        return None, 0.0
    gy, gx = np.mgrid[s]
    return np.array([(w * gx).sum() / w.sum() + x0, (w * gy).sum() / w.sum() + y0]), top


def _dot(picture, at, reach):
    """The dot nearest to `at` and its strength. picture: lit less dark, as blue-only and as white light.
    A bright dot is white in the middle, and nothing else blue is; a faint one is read from its blue."""
    blue, white = picture
    for m, least, r in ((white, 25, 3), (blue, 11, 2)):
        x0, y0 = (int(max(0, round(float(v)) - reach - 1)) for v in at)
        w = m[y0:y0 + 2 * reach + 3, x0:x0 + 2 * reach + 3]
        if min(w.shape) < 3:
            continue
        gy, gx = np.mgrid[:w.shape[0], :w.shape[1]]
        g = np.where(np.hypot(gx + x0 - at[0], gy + y0 - at[1]) <= reach, _blur(w, .7), 0)
        y, x = np.unravel_index(g.argmax(), g.shape)
        top = float(g[y, x])
        if top < least or not (0 < y + y0 < m.shape[0] - 1 and 0 < x + x0 < m.shape[1] - 1):
            continue
        y, x = y + y0, x + x0
        near = m[max(0, y - 1):y + 2, max(0, x - 1):x + 2]
        if m is blue and _blur(m[max(0, y - 4):y + 5, max(0, x - 4):x + 5], .7).max() > top * 1.3:
            continue                                         # only the skirt of something brighter beside it
        a, b = max(0, y - r), max(0, x - r)
        s = m[a:y + r + 1, b:x + r + 1]
        s = (s - .4 * near.max()).clip(0)
        gy, gx = np.mgrid[:s.shape[0], :s.shape[1]]
        return np.array([(s * gx).sum() / s.sum() + b, (s * gy).sum() / s.sum() + a]), top, m is white
    return None, 0.0, False


# ---------------------------------------------------------------- pixels <-> millimetres
class BedMap:
    """A tilted flat bed seen through a slightly bent lens."""

    def __init__(self, h, k1=0.0, k2=0.0, middle=(0, 0)):
        self.x = np.r_[np.asarray(h, float).ravel()[:8], k1, k2]
        self.middle = np.asarray(middle, float)
        self.rms = self.used = self.table = None
        self.seen_dots = False            # the dots themselves, not only the glow above them and its reflection
        self.misses = None                # still dots: (piece, mm right, mm back) between each dot seen and where the laser was

    def straight(self, px):
        r = np.asarray(px, float) - self.middle
        q = (r ** 2).sum(-1, keepdims=True) / 500 ** 2
        return r * self.bend(q) / 100

    def bend(self, q):
        """How far the lens has pulled a point in, at q = (pixels from the middle / 500) squared. A wide lens like the
        GoPro's follows a tangent; x[8] says how strongly, x[9] takes up what is left."""
        u = np.sqrt(np.abs(3 * self.x[8] * q)) + 1e-9
        return (np.tan(np.minimum(u, 1.45)) if self.x[8] > 0 else np.tanh(u)) / u + self.x[9] * q * q

    def mm(self, px):
        u = self.straight(px)
        v = np.concatenate([u, np.ones(u.shape[:-1] + (1,))], -1) @ np.append(self.x[:8], 1).reshape(3, 3).T
        with np.errstate(all="ignore"):       # the horizon itself has no place on the bed
            return v[..., :2] / v[..., 2:]

    def px(self, mm):
        p = np.asarray(mm, float)
        v = np.concatenate([p, np.ones(p.shape[:-1] + (1,))], -1) @ np.linalg.inv(np.append(self.x[:8], 1).reshape(3, 3)).T
        u = v[..., :2] / v[..., 2:] * 100
        if self.table is None:
            r = np.linspace(0, 1200, 6001)
            self.table = np.maximum.accumulate(r * self.bend(r * r / 500 ** 2)) + r * 1e-9, r
        far = np.sqrt((u ** 2).sum(-1, keepdims=True))
        return u * (np.interp(far, *self.table) / np.maximum(far, 1e-9)) + self.middle

    def crop(self, box):
        """The same bed, in the pixels of a cut-out (top, bottom, left, right) of the picture."""
        out = BedMap(np.append(self.x[:8], 1), self.x[8], self.x[9], self.middle - [box[2], box[0]])
        out.rms, out.used, out.misses, out.seen_dots = self.rms, self.used, self.misses, self.seen_dots
        return out

    def like(self, x):
        out = BedMap(np.append(x[:8], 1), x[8], x[9], self.middle)
        return out


def _consensus(px, mm, group, middle, limit, tries=3000):
    """Flat-plane match that most dots agree on, ignoring reflections."""
    rng, u = np.random.default_rng(1), (px - middle) / 100
    need, best = min(3, len(set(group))), (0, None)
    q = np.c_[u, np.ones(len(u))]
    for _ in range(0, tries, 500):
        s = rng.random((500, len(px))).argpartition(4, 1)[:, :5]
        own = np.sort(group[s], 1)
        s = s[(np.diff(own, axis=1) != 0).sum(1) + 1 >= need]
        if not len(s):
            continue
        G = _planes(u[s], mm[s])
        n = (_misses(G, q, mm) < limit).sum(1)
        if n.max() > best[0]:
            best = int(n.max()), G[n.argmax()]
    if best[1] is None:
        raise CameraError("The laser's dot couldn't be followed in the pictures.")
    v = q @ best[1].T
    return best[1], np.hypot(*(v[:, :2] / v[:, 2:] - mm).T) < limit * 1.3


def _scales(x):
    return np.r_[np.abs(x[:8]) * 1e-4 + 1e-8, 1e-4, 1e-4]


BENDS = (0.0, .2, .42)               # lens bends to start from; about .42 is the GoPro's wide view


def _unbent(px, middle, bend):
    return BedMap(np.eye(3), bend, 0.0, middle).straight(px) * 100 + middle


def map_from_still_dots(px, mm, group, middle):
    """The bed from dots lit while the head stood still: the best kind, there is no timing in it."""
    best, most = None, 0
    for bend in BENDS:
        flat = _unbent(px, middle, bend)
        G, ok = _consensus(flat, mm, group, middle, 4.0, 1500)
        most = max(most, int(ok.sum()))
        if ok.sum() < 8:
            continue
        m = BedMap(_plane((flat[ok] - middle) / 100, mm[ok]), bend, 0.0, middle)
        for _ in range(5):
            x = _fit(lambda y: np.r_[_soft(m.like(y).px(mm[ok]) - px[ok], .5).ravel(), y[8] * .1, y[9] * 2], m.x, _scales(m.x))
            m = m.like(x)
            e = np.nan_to_num(np.hypot(*(m.px(mm) - px).T), nan=99.0)
            ok = e < max(1.0, 3 * np.median(e[e < 4] if (e < 4).any() else e))
            if ok.sum() < 8:
                break
        cost = float(np.minimum(e, 3).sum())
        if ok.sum() >= 8 and (best is None or cost < best[0]):
            best = cost, m, ok
    if best is None:
        raise CameraError(f"Only {most} of {len(px)} dots could be read. Check the light and the camera's view.")
    _, m, ok = best
    m.rms, m.used = float(np.sqrt(((m.mm(px[ok]) - mm[ok]) ** 2).sum(1).mean())), (int(ok.sum()), len(px))
    return m


def map_from_laps(px, angle, own, centres, radii, middle, speed):
    """The bed from the dot moving round each tin. Distance from the middle counts most; along the lap it is loose,
    because that depends on timing. Also returns the leftover timing, in seconds."""
    mm = centres[own] + radii[own][:, None] * np.stack([np.cos(angle), np.sin(angle)], 1)
    G, ok = _consensus(px, mm, own, middle, 3.0, 4000)
    if ok.sum() < 40:
        raise CameraError("The laser's dot couldn't be followed round the tins. Check the light and the camera's view.")
    base = BedMap(_plane((px[ok] - middle) / 100, mm[ok]), middle=middle)

    def miss(x, s):
        d = base.like(x).mm(px[s]) - centres[own[s]]
        turn = np.arctan2(d[:, 1], d[:, 0]) - angle[s] - x[10]
        return np.hypot(*d.T) - radii[own[s]], ((turn + np.pi) % math.tau - np.pi) * radii[own[s]]
    x, every = np.r_[base.x, 0.0], np.ones(len(px), bool)
    for n in range(6):
        def residual(y):
            across, along = miss(y, ok)
            return np.r_[_soft(across, .5), _soft(along * .25, .4), y[8] * .3, y[9] * 3]
        x = _fit(residual, x, np.r_[_scales(x), 1e-3])
        across, along = miss(x, every)
        ok = (np.abs(across) < max(.8, 1.6 - .2 * n)) & (np.abs(along) < 5)
    m = base.like(x)
    m.rms, m.used = float(np.sqrt((miss(x, ok)[0] ** 2).mean())), (int(ok.sum()), len(px))
    return m, float(x[10] / speed)


# ---------------------------------------------------------------- the recording
@dataclass
class Recording:
    film: object                  # indexable pictures, blue-green-red
    times: np.ndarray             # when each picture was read
    middle: tuple                 # middle of the whole camera picture, in these pictures' pixels
    log: Log
    targets: list


class CutOut:
    """Only the jig's part of every picture."""

    def __init__(self, film, box):
        self.film, (self.y0, self.y1, self.x0, self.x1) = film, box

    def __len__(self):
        return len(self.film)

    def __getitem__(self, i):
        return np.asarray(self.film[i])[self.y0:self.y1, self.x0:self.x1]


class Lap:
    """When the dot went round one piece, and where it was at any moment."""

    def __init__(self, states, path):
        p = np.asarray(path, float)
        seg = np.hypot(*np.diff(p, axis=0).T)
        self.path, self.run = p, np.r_[0, np.cumsum(seg)]
        self.length = self.run[-1]
        a, w = p[:-1], np.diff(p, axis=0)
        t, xy = states[:, 0], states[:, 1:3]
        k = np.clip(((xy[:, None] - a) * w).sum(-1) / (seg ** 2 + 1e-12), 0, 1)
        d = np.hypot(*np.moveaxis(xy[:, None] - a - k[..., None] * w, -1, 0))
        j = d.argmin(1)
        near = d[np.arange(len(j)), j] < .25
        s = self.run[j] + k[np.arange(len(j)), j] * seg[j]
        t, s = t[near], s[near]
        keep = (s > .02 * self.length) & (s < .995 * self.length)
        t, s = t[keep], s[keep]
        if len(t) < 4:
            raise CameraError("The laser's position reports for one piece are missing. Run the check again.")
        cuts = np.where((np.diff(s) <= 0) | (np.diff(t) > 1.2))[0] + 1
        g = max(np.split(np.arange(len(t)), cuts), key=len)
        self.t, self.s = t[g], s[g]
        self.speed, at = np.polyfit(self.t, self.s, 1)
        self.t0 = self.t[0] - self.s[0] / self.speed
        self.t1 = self.t[-1] + (self.length - self.s[-1]) / self.speed

    def along(self, t):
        """Distance round the path. The controller goes quiet near the end of a lap; its steady speed fills that in."""
        s = np.interp(t, self.t, self.s)
        s = np.where(t < self.t[0], self.s[0] + (t - self.t[0]) * self.speed, s)
        return np.where(t > self.t[-1], self.s[-1] + (t - self.t[-1]) * self.speed, s)

    def at(self, t):
        s = np.clip(self.along(np.asarray(t, float)), 0, self.length)
        return np.stack([np.interp(s, self.run, self.path[:, k]) for k in (0, 1)], -1)


def _every(n, most):
    return np.unique(np.linspace(0, n - 1, min(n, most)).astype(int)) if n else np.array([], int)


def _spots(m, most=4, least=11):
    """The brightest separate spots of a lit-less-dark picture: (x, y, strength)."""
    g, out = _blur(m, .7), []
    for _ in range(most):
        y, x = np.unravel_index(g.argmax(), g.shape)
        if g[y, x] < least:
            break
        at, top = _spot(m, (x, y), 5)
        if at is not None:
            out.append((*at, top))
        g[max(0, y - 9):y + 10, max(0, x - 9):x + 10] = -1e9
    return out


def _level(spots, middle, limit=4.0, tries=3000):
    """The flat level most stops agree on. spots: stop, piece, mm x, mm y, px x, px y, strength.
    Returns the rows on it, one per stop."""
    stops, own = np.unique(spots[:, 0], return_inverse=True)
    if len(stops) < 8:
        return None
    rng, mm = np.random.default_rng(1), spots[:, 2:4]
    lenses = [(u, np.c_[u, np.ones(len(u))]) for u in ((_unbent(spots[:, 4:6], middle, b) - middle) / 100 for b in BENDS)]
    where = [np.where(own == k)[0] for k in range(len(stops))]
    piece = np.array([spots[w[0], 1] for w in where])
    need, best = min(3, len(set(piece))), (0, None)
    for n in range(0, tries, 500):
        for u, q in lenses:                          # through a bent lens a flat bed only fits once the bend is out
            pick = rng.random((500, len(stops))).argpartition(4, 1)[:, :5]
            pick = pick[(np.diff(np.sort(piece[pick], 1), axis=1) != 0).sum(1) + 1 >= need]
            if not len(pick):
                continue
            # one of each stop's spots, the brighter the likelier
            race = rng.random((len(pick), len(spots))) ** (spots[:, 6].max() / spots[:, 6])
            drawn = np.stack([w[race[:, w].argmax(1)] for w in where], 1)
            s = np.take_along_axis(drawn, pick, 1)
            e = _misses(_planes(u[s], mm[s]), q, mm)
            count = np.stack([(e[:, w] < limit).any(1) for w in where], 1).sum(1)
            if count.max() > best[0]:
                best = int(count.max()), e[count.argmax()]
    if best[0] < 8:
        return None
    e = best[1]
    near = [w[e[w].argmin()] for w in where]
    return np.array([i for i in near if e[i] < limit * 1.3])


def _levels(spots, middle):
    """The dot on the bed, the glow up at the laser head and its reflection each lie on a level of their own.
    Every way of reading them as such, as (map of the bed, name)."""
    found, left = [], spots
    for _ in range(3):
        s = _level(left, middle)
        if s is None or len(s) < .3 * len(np.unique(spots[:, 0])):
            break
        try:
            found.append((map_from_still_dots(left[s, 4:6], left[s, 2:4], left[s, 1].astype(int), middle), left[s]))
        except CameraError:
            break
        left = np.delete(left, s, 0)
    if not found:
        return []
    out = [(m, "one level") for m, _ in found]
    for i in range(len(found)):
        for j in range(i):                          # the bed is halfway between a glow and its reflection
            A, B = (np.linalg.inv(np.append(found[k][0].x[:8], 1).reshape(3, 3)) for k in (i, j))
            B = B * (A[:, :2] * B[:, :2]).sum() / (B[:, :2] ** 2).sum()
            M = np.c_[A[:, :2], (A[:, 2] + B[:, 2]) / 2]
            half = (B[:, 2] - A[:, 2]) / 2
            G = np.linalg.inv(M)
            seen = np.r_[np.c_[found[i][1], np.full(len(found[i][1]), -1.)], np.c_[found[j][1], np.full(len(found[j][1]), 1.)]]
            start = np.r_[(M / M[2, 2]).ravel()[:8], half / M[2, 2], found[i][0].x[8:] / 2 + found[j][0].x[8:] / 2]

            def miss(y):
                H = np.append(y[:8], 1).reshape(3, 3)
                v = np.c_[seen[:, 2:4], np.ones(len(seen))] @ H.T + seen[:, 7:8] * y[8:11]
                straight = BedMap(np.eye(3), y[11], y[12], middle).straight(seen[:, 4:6])
                return (v[:, :2] / v[:, 2:] - straight) * 100
            try:
                y = _fit(lambda y: np.r_[_soft(miss(y), .5).ravel(), y[11] * .3, y[12] * .3], start,
                         np.r_[np.abs(start[:11]) * 1e-4 + 1e-8, 1e-4, 1e-4])
                G = np.linalg.inv(np.append(y[:8], 1).reshape(3, 3))
            except np.linalg.LinAlgError:
                continue
            m = BedMap(G / G[2, 2], y[11], y[12], middle)
            e = np.hypot(*miss(y).T)
            per = np.hypot(*(m.px(seen[:, 2:4] + [1, 0]) - m.px(seen[:, 2:4])).T)
            ok = e < max(1.5, 3 * np.median(e))
            m.rms, m.used = float(np.sqrt(((e / per)[ok] ** 2).mean())), (len(set(seen[ok, 0])), len(np.unique(spots[:, 0])))
            m.misses = np.c_[seen[:, 1], m.mm(m.px(seen[:, 2:4]) - miss(y)) - seen[:, 2:4]]
            out.append((m, "halfway"))
    return out


def _still_dots(rec, tell):
    """Lit pictures less dark pictures at each stop. Returns the possible maps of the bed and the camera's delay."""
    spots = [(k, p) for k, t in enumerate(rec.targets) for p in t.dots]
    on = np.array(rec.log.pulses[:3 * len(spots)]).reshape(-1, 3) if len(rec.log.pulses) >= 3 * len(spots) else None
    if on is None or not len(spots):
        raise CameraError("The dot check didn't finish, so there is nothing to measure.")
    lag = LAG

    def split(n, lag):
        t = rec.times - lag
        lit, off = np.zeros(len(t), bool), np.ones(len(t), bool)
        for v in on[n]:
            lit |= (t > v + .05) & (t < v + .27)
            off &= ~((t > v - .07) & (t < v + .38))
        between = off & (t > on[n, 0]) & (t < on[n, 2])
        before, after = off & (t > on[n, 0] - .35) & (t < on[n, 0]), off & (t > on[n, 2]) & (t < on[n, 2] + .75)
        return tuple(np.where(v)[0] for v in (lit, before | between, after | between))

    def difference(n, lag, all_of_it=False):
        """Only what blinks with the laser counts: it must be darker both before and after the blinks. Something blue
        that is just carried along on the head fails one of the two."""
        lit, before, after = split(n, lag)
        if len(lit) < 3 or min(len(before), len(after)) < 2:
            return None
        def less_dark(f):
            dark = [np.median([f(p) for p in v], 0).astype(np.float32) for v in dark_ones]
            return np.mean([f(p) for p in lit_ones], 0, np.float32) - np.maximum(*dark)
        lit_ones, dark_ones = [rec.film[j] for j in lit], [[rec.film[j] for j in v] for v in (before, after)]
        out = .65 * less_dark(_blue_fast)
        return (out, less_dark(lambda p: p[..., 0]), less_dark(lambda p: p[..., 1])) if all_of_it else out
    # The delay differs a little from day to day: take the one that makes the first dots clearest.
    trial = {}
    tell("Matching the camera's delay")
    tries = [(n, round(float(d), 2)) for n in _every(len(spots), 6) for d in np.arange(.24, .70, .05)]
    with ThreadPoolExecutor(HANDS) as pool:
        for (n, d), m in zip(tries, pool.map(lambda v: difference(*v), tries)):
            if m is not None:
                trial.setdefault(d, []).append(_spot(m)[1])
    if trial:
        order = sorted(trial)
        score = np.array([np.median(trial[d]) for d in order])
        near = np.abs(np.array(order) - order[score.argmax()]) < .12       # not the next blink
        w = (score - .7 * score.max()).clip(0) * near
        lag = float((w * order).sum() / w.sum())
    tell(f"Reading {len(spots)} dots")
    with ThreadPoolExecutor(HANDS) as pool:
        pictures = list(pool.map(lambda n: difference(n, lag, True), range(len(spots))))
        seen = list(pool.map(lambda m: [] if m is None else _spots(m[0]), pictures))
        pictures = [m and m[1:] for m in pictures]
    rows = np.array([(n, k, *p, *at) for n, ((k, p), v) in enumerate(zip(spots, seen)) for at in v], float)
    if len(rows) < 8 or len(np.unique(rows[:, 0])) < 8:
        raise CameraError(f"Only {sum(map(bool, seen))} of {len(spots)} dots could be seen. Check the light and the camera's view.")
    beds = _levels(rows, np.asarray(rec.middle, float))
    beds += _white_dots(spots, pictures, np.asarray(rec.middle, float))
    if not beds:
        raise CameraError("The dots couldn't be matched to the bed. Check the light and the camera's view.")
    beds += [(m, f"{name}, second look") for m, name in ((_look_again(bed, spots, pictures), name) for bed, name in beds) if m]
    for bed, _ in beds:
        bed.used = bed.used[0], len(spots)
    return beds, lag


def _white_dots(spots, pictures, middle):
    """The bed from the dots bright enough to burn out white in the middle. The glow and its reflection never do."""
    got = []
    for n, ((k, p), m) in enumerate(zip(spots, pictures)):
        if m is not None:
            y, x = np.unravel_index(_blur(m[1], .7).argmax(), m[1].shape)
            at, top, white = _dot(m, (x, y), 3)
            if white:
                got.append((k, *p, *at))
    f = np.array(got)
    if len(f) < 8 or len(set(f[:, 0])) < 3:
        return []
    try:
        return [(map_from_still_dots(f[:, 3:5], f[:, 1:3], f[:, 0].astype(int), middle), "white dots")]
    except CameraError:
        return []


def _look_again(bed, spots, pictures, reach=(7, 4, 3)):
    """Now that a level is known, look right where each of its dots has to be: fainter ones count there too.
    Closer in each time, so a glow beside the dot is left out."""
    for near in reach:
        got = []
        for (k, p), m in zip(spots, pictures):
            if m is not None:
                at, top, _ = _dot(m, bed.px(np.array(p, float)), near)
                if at is not None:
                    got.append((k, *p, *at))
        if len(got) < 8:
            return None
        f = np.array(got)
        try:
            bed = map_from_still_dots(f[:, 3:5], f[:, 1:3], f[:, 0].astype(int), bed.middle)
        except CameraError:
            return None
    bed.misses, bed.seen_dots = np.c_[f[:, 0], bed.mm(f[:, 3:5]) - f[:, 1:3]], True
    return bed


class Lines:
    """The lit line of every lap: the dot found in each picture, stacked."""

    def __init__(self, rec, laps, lag):
        self.rec, self.laps, self.lag = rec, laps, lag

    def pictures(self, k):
        t = self.rec.times - self.lag
        return np.where((t >= self.laps[k].t0 - .1) & (t <= self.laps[k].t1 + .1))[0]

    def follow(self, k, bed=None, stack=False):
        """Each picture's dot for lap k: (time, x, y, strength), and the stacked line if wanted."""
        sel, film, t = self.pictures(k), self.rec.film, self.rec.times - self.lag
        if len(sel) < 10:
            raise CameraError(f"{self.rec.targets[k].name}: the camera froze during its lap. Run the check again.")
        ref = np.median([_blue_fast(film[j]) for j in sel[_every(len(sel), 41 if bed else 21)]], 0).astype(np.int16)
        line = np.zeros(ref.shape, np.float32) if stack else None
        dots = []
        for j in sel:
            e = _blue_fast(film[j]) - ref
            if bed is None:
                y, x = np.unravel_index(e.argmax(), e.shape)
                at, top = _spot(.65 * e[max(0, y - 14):y + 15, max(0, x - 14):x + 15])
                if at is not None:
                    at = at + [max(0, x - 14), max(0, y - 14)]
            else:
                e = .65 * e
                at, top = _spot(e, bed.px(self.laps[k].at(t[j])), 9, whole=True)
            if at is None or top < 14:
                continue
            dots.append((t[j], *at, top))
            if stack:
                x, y = np.rint(at).astype(int)
                s = (slice(max(0, y - 4), y + 5), slice(max(0, x - 4), x + 5))
                bright = e[s]
                line[s] = np.maximum(line[s], ((bright / max(bright.max(), 1) - .55) / .45).clip(0, 1) * min(1, top / 30))
        return np.array(dots), line


def _line_miss(target, lap, dots, bed, off_corner=5.0):
    """How far a card's moving line lies from where the laser was sent: (mm right, mm back, sides seen).
    Each side is judged only across the line, so a small error in timing makes no difference."""
    w, h = target.card[:2]
    c, s = math.cos(math.radians(target.tilt)), math.sin(math.radians(target.tilt))
    if not len(dots):
        return 0.0, 0.0, 0
    turn = np.array([[c, -s], [s, c]])                     # bed -> along the card's own sides
    sent, seen = ((p - target.centre) @ turn for p in (lap.at(dots[:, 0]), bed.mm(dots[:, 1:3])))
    miss, sides = [[], []], 0
    for axis, half, other in ((0, w / 2, h / 2), (1, h / 2, w / 2)):
        for sign in (-1, 1):
            on = (np.abs(sent[:, axis] - sign * half) < .3) & (np.abs(sent[:, 1 - axis]) < other - off_corner)
            if on.sum() >= 6:
                sides += 1
                miss[axis].append(float(np.median(seen[on, axis] - sign * half)))
    x, y = (float(np.mean(v)) if v else 0.0 for v in miss)
    return x * c - y * s, x * s + y * c, sides


DOTS_OFF, LINE_OFF = (1.0, 1.5), (2.5, 3.0)     # mm sideways, front to back, before a reading is flagged. The line is
# the rougher one: on a card's very edge its light is pulled up to 2 mm by the edge and the gap beside it.


def _agree(found, misses, k, line):
    """The still dots and the moving line are two readings of the same laser. Says which one is off, if either is."""
    own = np.empty((0, 2)) if misses is None else misses[misses[:, 0] == k, 1:]
    x, y = np.median(own, 0) if len(own) else (0.0, 0.0)
    log.debug("%s: %d dots, off %.2f %.2f | line on %d sides, off %.2f %.2f", found.name, len(own), x, y, line[2], *line[:2])
    out = []
    if len(own) < 2:
        out.append("dots not seen")
    elif abs(x) > DOTS_OFF[0] or abs(y) > DOTS_OFF[1]:
        out.append("dots off")
    if line[2] < 3:
        out.append("line not seen")
    elif abs(line[0]) > LINE_OFF[0] or abs(line[1]) > LINE_OFF[1]:
        out.append("line off")
    return ", ".join(out)


def _laps_map(rec, laps, tell):
    """Tins: teach the bed from the moving dot."""
    centres = np.array([t.centre for t in rec.targets], float)
    radii = np.array([np.hypot(*(np.array(t.path[:-1]) - t.centre).T).mean() for t in rec.targets])
    lines, rows = Lines(rec, laps, LAG), []
    tell("Following the dot round every tin")
    with ThreadPoolExecutor(HANDS) as pool:
        for k, (dots, _) in enumerate(pool.map(lines.follow, range(len(laps)))):
            rows += [(k, *d) for d in dots]
    f = np.array(rows)
    if len(f) < 40:
        raise CameraError("The laser's dot couldn't be followed round the tins. Check the light and the camera's view.")
    own, px, middle = f[:, 0].astype(int), f[:, 2:4], np.asarray(rec.middle, float)
    speed = float(np.median([lap.speed / r for lap, r in zip(laps, radii)]))

    def angles(extra):
        out = np.zeros(len(f))
        for k, lap in enumerate(laps):
            s = own == k
            p = lap.at(f[s, 1] - extra) - centres[k]
            out[s] = np.arctan2(p[:, 1], p[:, 0])
        return out
    best = None                    # the delay differs a little from day to day: try a few
    for extra in (0, -.08, .08, -.16, .16):
        a = angles(extra)
        mm = centres[own] + radii[own][:, None] * np.stack([np.cos(a), np.sin(a)], 1)
        try:
            n = int(_consensus(px, mm, own, middle, 3.0, 500)[1].sum())
        except CameraError:
            continue
        if best is None or n > best[0] * 1.03:
            best = n, extra
    if best is None:
        raise CameraError("The laser's dot couldn't be followed round the tins. Check the light and the camera's view.")
    bed, trim = map_from_laps(px, angles(best[1]), own, centres, radii, middle, speed)
    return bed, LAG + best[1] - trim


# ---------------------------------------------------------------- finding the real edges
def _clear_view(rec, k, heads, lag, away):
    """The piece with the laser's head out of the way."""
    p = np.array(rec.targets[k].centre)
    far = np.where(np.hypot(*(heads - p).T) > away)[0]
    if not len(far):
        far = np.arange(len(rec.times))
    order = far[np.argsort(-(heads[far, 1] - p[1]), kind="stable")]
    pick = order[:max(40, len(far) // 3)]
    return np.median([rec.film[j] for j in pick[_every(len(pick), 41)]], 0).astype(np.float32)


class RoundEdge:
    """A lid's edge in 120 directions. The lid's size is known, so only its middle is unknown."""
    TH = np.radians(np.arange(0, 360, 3))
    U = np.stack([np.cos(TH), np.sin(TH)], 1)

    def __init__(self, view, bed, radius):
        self.view, self.bed, self.radius = view, bed, radius
        self.rs = np.arange(radius - 7.2, radius + 6.8, .15)

    def strength(self, c):
        q = np.asarray(c) + self.rs[None, :, None] * self.U[:, None]
        v = np.log(_sample(self.view, self.bed.px(q)) + 12)
        k = np.arange(-5, 6)
        ker = np.exp(-.5 * (k / 2.) ** 2) * k
        g = np.zeros(v.shape)
        for j, w in zip(k, ker):
            g[:, 5:-5] += w * v[:, 5 - j:v.shape[1] - 5 - j]
        g = np.sqrt((g ** 2).sum(-1))
        g[:, :6] = g[:, -6:] = 0
        return g / (np.percentile(g, 95) + 1e-9)

    def search(self, c, reach_x=6.0, down=13.0, up=6.0):
        g, best = self.strength(c), (-1, np.zeros(2))
        for dx in np.arange(-reach_x, reach_x + .01, .4):
            for dy in np.arange(-down, up + .01, .4):
                b = dx * self.U[:, 0] + dy * self.U[:, 1]
                rr = b + np.sqrt(np.maximum(self.radius ** 2 - (dx * dx + dy * dy) + b * b, 0))
                j = (rr - self.rs[0]) / .15
                ok = (j > 5) & (j < len(self.rs) - 6)
                s = np.minimum(g[np.where(ok)[0], j[ok].astype(int)], 1.5).sum() / len(self.TH)
                if s > best[0]:
                    best = s, np.array([dx, dy])
        return np.asarray(c) + best[1]

    def settle(self, c, wide):
        c = np.array(c, float)
        for n in range(14):
            g = self.strength(c)
            w = g * np.exp(-.5 * ((self.rs - self.radius) / (wide if n < 4 else .6)) ** 2)
            j = w.argmax(1)
            val = w[np.arange(len(j)), j]
            good, y = val > .3, self.rs[j] - self.radius
            for _ in range(8):
                if good.sum() < 12:
                    return c, 0, 9.0
                sol = np.linalg.lstsq(self.U[good], y[good], rcond=None)[0]
                e = np.abs(self.U @ sol - y)
                good = (e < max(.35, 1.8 * np.median(e[good]))) & (val > .25)
            c = c + sol
        return c, int(good.sum()), float(np.sqrt((e[good] ** 2).mean()))


def _measure_tins(rec, bed, views, layout_centres):
    """Every lid on its own first; then the row-and-column pattern of the clear ones guides the unclear ones."""
    edges = [RoundEdge(v, bed, t.diameter / 2) for v, t in zip(views, rec.targets)]
    first = [e.settle(e.search(t.centre), 1.2) for e, t in zip(edges, rec.targets)]
    nominal = np.array(layout_centres, float)
    span = max(np.ptp(nominal, 0).max(), 1)
    B = np.c_[np.ones(len(nominal)), nominal / span]
    got, clear = np.array([f[0] for f in first]), np.array([f[1] >= 70 and f[2] < .3 for f in first])
    pattern = None
    if clear.sum() >= 5 and np.linalg.matrix_rank(B[clear]) == 3:
        for _ in range(6):
            co = np.linalg.lstsq(B[clear], got[clear], rcond=None)[0]
            off = np.hypot(*(got - B @ co).T)
            keep = np.array([f[1] >= 70 and f[2] < .3 for f in first]) & (off < max(1.5, 2.5 * np.median(off[clear])))
            if keep.sum() < 5 or np.linalg.matrix_rank(B[keep]) < 3 or (keep == clear).all():
                break
            clear = keep
        pattern = B @ co
    out = []
    for k, (c, n, e) in enumerate(first):
        note = ""
        if pattern is not None and (n < 70 or np.hypot(*(c - pattern[k])) > 1.8):
            c, n, e = edges[k].settle(pattern[k], .9)
            if np.hypot(*(c - pattern[k])) > 2.5:
                n = 0
            note = "guided by the other tins"
        good = n >= 60 and e < .35
        out.append(dict(centre=c, tilt=None, points=n, of=120, fit=e, good=good, note=note))
    return out


def _card_outline(centre, tilt, card, n=26, inset=4.0):
    """Points along the four straight sides, with the direction that points off the card."""
    w, h = card[0], card[1]
    inset = min(max(inset, card[2] + .5), min(w, h) / 3)
    xs, ys = np.linspace(-w / 2 + inset, w / 2 - inset, n), np.linspace(-h / 2 + inset, h / 2 - inset, n)
    o, z = np.ones(n), np.zeros(n)
    q = np.r_[np.c_[xs, -h / 2 * o], np.c_[xs, h / 2 * o], np.c_[-w / 2 * o, ys], np.c_[w / 2 * o, ys]]
    d = np.r_[np.c_[z, -o], np.c_[z, o], np.c_[-o, z], np.c_[o, z]]
    c, s = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
    R = np.array([[c, s], [-s, c]])
    return q @ R + centre, d @ R


class CardEdge:
    """A flat card's four sides: where its middle is and how far it is turned."""

    def __init__(self, view, bed, card):
        self.bed, self.card = bed, card
        self.log = np.log(view.mean(-1) + 10) * 30
        self.sign, self.grown = 1.0, 0.0

    def contrast(self, centre, tilt):
        """Positive if the card is darker than what is round it."""
        q, d = _card_outline(centre, tilt, self.card)
        return float(np.median(_sample(self.log, self.bed.px(q + 1.8 * d)) - _sample(self.log, self.bed.px(q - 2.5 * d))))

    def search(self, centre, tilt, reach=7.0, turned=2.0):
        """Rough place first, so a card a few millimetres off is still found."""
        best = (-1e9, np.array(centre, float), tilt)
        for turn in np.arange(-turned, turned + .01, 1.0):
            q, d = _card_outline(np.zeros(2), tilt + turn, self.card, 14)
            for dx in np.arange(-reach, reach + .01, 1.0):
                p = np.asarray(centre) + np.stack([np.full(15, dx), np.linspace(-reach, reach, 15)], 1)
                at = p[:, None] + q[None]
                step = self.sign * (_sample(self.log, self.bed.px(at + .8 * d)) - _sample(self.log, self.bed.px(at - .8 * d)))
                score = np.minimum(step, 25).mean(1) - .15 * np.hypot(dx, p[:, 1] - centre[1])
                k = score.argmax()
                if score[k] > best[0]:
                    best = float(score[k]), p[k], tilt + turn
        return best[1], best[2]

    def misses(self, centre, tilt, reach):
        q, d = _card_outline(centre, tilt, self.card)
        u = self.bed.px(q)
        v = self.bed.px(q + d * .5) - u
        size = np.hypot(*v.T)
        t = np.arange(-reach, reach + .01, .25)
        pts = u[:, None] + t[None, :, None] * (v / size[:, None])[:, None]
        g = self.sign * _blur(_sample(self.log, pts), 3.36, axis=1, slope=True)
        inside = ((pts > 3) & (pts < np.array(self.log.shape[::-1]) - 3)).all((1, 2))
        row = np.arange(len(g))
        k = g[:, 3:-3].argmax(1) + 3
        a, b, c = g[row, k - 1], g[row, k], g[row, k + 1]
        sub = np.clip((a - c) / (2 * (a - 2 * b + c) - 1e-9), -1, 1) * .25
        return np.where(inside & (b > .6), t[k] + sub, np.nan), size / .5, q, d

    def settle(self, centre, tilt):
        p = np.array([*centre, tilt], float)
        for reach in (9, 6, 4, 3, 3, 3, 3):
            miss, per, q, d = self.misses(p[:2], p[2], reach)
            e, r = miss / per, q - p[:2]
            A = np.c_[d, (r[:, 0] * d[:, 1] - r[:, 1] * d[:, 0]) * np.pi / 180, np.ones(len(d))]
            good = ~np.isnan(e)
            for _ in range(8):
                if good.sum() < 20:
                    return p, 0, 9.0
                sol = np.linalg.lstsq(A[good] * per[good, None], e[good] * per[good], rcond=None)[0]
                left = np.abs(e - A @ sol) * per
                good = ~np.isnan(e) & (np.nan_to_num(left, nan=99) < max(.6, 2.5 * np.nanmedian(left)))
            p += sol[:3]
        self.grown = float(sol[3])       # mm the card seems too big at each side: about nothing on the real bed
        return p, int(good.sum()), float(np.sqrt((((e - A @ sol) * per)[good] ** 2).mean()))   # pixels


def _better(edge, got, t, turned):
    """Search round the card's place; keep what it finds if that is clearer than `got`."""
    grown = edge.grown
    new = edge.settle(*edge.search(t.centre, t.tilt, turned=turned))
    if new[1] > got[1] or new[2] < got[2]:
        return new
    edge.grown = grown
    return got


def _card_at(edge, t, p, n, fit):
    return dict(grown=edge.grown, centre=p[:2], tilt=float(p[2]), points=n, of=104, fit=fit,
                good=n >= 60 and fit < .45 and abs(p[2] - t.tilt) <= MAX_TURN, note="")


def _measure_cards(rec, bed, views):
    edges = [CardEdge(v, bed, t.card) for v, t in zip(views, rec.targets)]
    sign = 1.0 if np.median([e.contrast(t.centre, t.tilt) for e, t in zip(edges, rec.targets)]) >= 0 else -1.0
    out = []
    for e, t in zip(edges, rec.targets):
        e.sign = sign
        got = e.settle(t.centre, t.tilt)
        out.append(_card_at(e, t, *(got if got[1] >= 60 and got[2] <= .45 else _better(e, got, t, 2.0))))
    # A card turned further than that is only worth the longer look when the bed itself seems right.
    lost = [k for k, g in enumerate(out) if not g["good"]]
    if len(out) < 3 or 2 * len(lost) < len(out):
        for k in lost:
            g = out[k]
            edges[k].grown = g["grown"]
            out[k] = _card_at(edges[k], rec.targets[k], *_better(edges[k], (np.r_[g["centre"], g["tilt"]], g["points"], g["fit"]), rec.targets[k], MAX_TURN))
    return out


def _real_bed(rec, beds, views):
    """Of the levels the light was seen on, the bed is the one on which the cards measure their real size: a light above
    it makes them look too big or too small. Returns the bed, its cards, and whether nothing else fits about as well."""
    spots, kept = np.array([t.centre for t in rec.targets], float), []
    for bed, name in sorted(beds, key=lambda b: -b[0].used[0]):
        twin = next((other for other, _ in kept if np.hypot(*(bed.px(spots) - other.px(spots)).T).max() <= 1.0), None)
        if twin is None:
            kept.append((bed, name))
        elif bed.seen_dots and not twin.seen_dots:      # the same place, and here the dots themselves were seen
            twin.misses, twin.seen_dots = bed.misses, True
    with ThreadPoolExecutor(HANDS) as pool:
        cards = list(pool.map(lambda b: _measure_cards(rec, b[0], views), kept))
    tried = []
    for (bed, name), got in zip(kept, cards):
        clear = [abs(g["grown"]) for g in got if g["good"]]
        size = float(np.mean(clear)) if clear else 9.0
        log.debug("%s: rms %.2f, used %s, clear %d, size off by %.2f mm", name, bed.rms, bed.used, len(clear), size)
        tried.append((2 * len(clear) >= len(got) and size < .7, size + 1.5 * (1 - len(clear) / len(got)), bed, got))
    tried.sort(key=lambda t: (not t[0], t[1]))
    fits, score, bed, got = tried[0]
    here = np.array([g["centre"] for g in got])

    def elsewhere(other):
        both = [g["good"] and o["good"] for g, o in zip(got, other)]
        return any(both) and np.median(np.hypot(*(np.array([o["centre"] for o in other]) - here)[both].T)) > 1.5
    return bed, got, fits and not any(ok and s < score + .45 and elsewhere(o) for ok, s, _, o in tried[1:])


# ---------------------------------------------------------------- pictures
def _turns(bed, at):
    """Quarter turns that put the bed the way it looks from the front: right is right, back is up."""
    a = bed.px(np.asarray(at, float))
    r = bed.px(np.asarray(at, float) + [10, 0]) - a
    return int(round(math.degrees(math.atan2(r[1], r[0])) / 90)) % 4


def _without_head(film, most=150):
    """The bed with the laser's head taken out: it is dark, and only over each spot part of the time."""
    pick = np.stack([film[j] for j in _every(len(film), most)])
    n, out = len(pick), np.empty(pick.shape[1:], np.float32)
    lo, hi = int(n * .62), max(int(n * .62) + 1, int(n * .84))
    for a in range(0, pick.shape[1], 40):          # in strips, to keep memory small
        part = pick[:, a:a + 40]
        order = np.argsort(part.sum(-1, dtype=np.int32), 0)[lo:hi]
        out[a:a + 40] = np.take_along_axis(part, order[..., None], 0).mean(0)
    return out


def _paint(plate, line, turns, scale):
    """The bed with the stacked 1% line drawn where the camera saw it. The glow is added so it can be seen."""
    size = (round(plate.shape[1] * scale), round(plate.shape[0] * scale))
    def big(a):
        return np.asarray(Image.fromarray(a.astype(np.float32)).resize(size, Image.BICUBIC))
    im = np.stack([big(255 * (np.clip(plate[..., c], 0, 255) / 255) ** .65) for c in (2, 1, 0)], -1)
    mask = Image.fromarray((big(line).clip(0, 1) * 255).astype(np.uint8))
    def soft(r):
        return np.asarray(mask.filter(ImageFilter.GaussianBlur(r)), np.float32)[..., None] / 255
    halo, core = np.clip(soft(2.2 * scale) * 1.5, 0, .7), np.clip(soft(.5 * scale) * 1.9, 0, 1)
    im = im * (1 - halo) + np.array([20, 90, 255]) * halo
    im = im * (1 - core) + np.array([120, 205, 255]) * core
    return Image.fromarray(np.rot90(im.clip(0, 255).astype(np.uint8), turns))


def _box(bed, pts, shape, room=.12, least=12):
    p = bed.px(np.asarray(pts, float))
    lo, hi = p.min(0), p.max(0)
    pad = max(least, float((hi - lo).max()) * room)
    x0, y0 = np.maximum(lo - pad, 0).astype(int)
    x1, y1 = np.minimum(np.ceil(hi + pad), np.array(shape[1::-1])).astype(int)
    return int(y0), int(max(y0 + 8, y1)), int(x0), int(max(x0 + 8, x1))


def _draw_edge(im, bed, pts, box, turns, scale, colour):
    """A thin outline over a painted picture."""
    y0, y1, x0, x1 = box
    p = (bed.px(np.asarray(pts, float)) - [x0, y0] + .5) * scale
    w, h = (x1 - x0) * scale, (y1 - y0) * scale
    for _ in range(turns):
        p = np.stack([p[:, 1], w - p[:, 0]], 1)
        w, h = h, w
    ImageDraw.Draw(im).line([tuple(v) for v in p], fill=colour, width=1)
    return im


@dataclass
class Found:
    index: int
    name: str
    dx: float
    dy: float
    turn: float | None            # cards: the card is turned this much from the jig's saved tilt
    good: bool
    why: str
    points: int
    of: int
    fit: float
    flag: str = ""                # cards: the still dots or the moving line that disagree with the rest

    @property
    def lined_up(self):
        x, y = CLOSE["Tin" if self.turn is None else "Card"]
        return abs(self.dx) <= x and abs(self.dy) <= y and abs(self.turn or 0) < 2 * TURN


@dataclass
class Result:
    found: list
    folder: Path
    bed: BedMap
    lag: float
    pictures: int
    seconds: float
    turns: int = 0                # quarter turns that show the bed as seen from the front
    sure: bool = True             # False: the light seen can't be shown to be the dot on the bed

    def summary(self):
        good = sum(f.good for f in self.found)
        if not self.sure:
            return ("The dot on the cards couldn't be told from the glow at the laser head, so the blue lines may be wrong. "
                    "Don't use these numbers. The film was kept so it can be measured again.")
        flagged = [f"{f.name} ({f.flag})" for f in self.found if f.flag]
        both = ("" if self.found[0].turn is None else " The dots and the moving line agree on every card." if not flagged
                else f" Look at {', '.join(flagged)}.")
        return (f"{good} of {len(self.found)} read clearly.{both} {self.pictures:,} pictures in {self.seconds:.0f} s, "
                f"laser dot placed to {self.bed.rms:.2f} mm.")


def analyse(rec: Recording, folder, layout_centres=None, tell=None) -> Result:
    """Measure a finished recording and save its pictures into `folder`. Moves nothing and changes no jig."""
    tell = tell or (lambda text: None)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    states = np.array(rec.log.states, float)
    cards = rec.targets[0].card is not None
    laps, rest = [], states
    for t in rec.targets:
        lap = Lap(rest, t.path)
        laps.append(lap)
        rest = rest[rest[:, 0] > lap.t[-1]]
    if cards:
        beds, lag = _still_dots(rec, tell)
    else:
        bed, lag = _laps_map(rec, laps, tell)
        beds = [(bed, "")]
    # From here on only the jig's part of the pictures matters.
    room = [(p[0] + dx, p[1] + dy) for t in rec.targets for p in t.path for dx, dy in ((-9, -9), (9, 9))]
    boxes = np.array([_box(bed, room, rec.film[0].shape, .06) for bed, _ in beds])
    whole = tuple(int(v) for v in (boxes[:, 0].min(), boxes[:, 1].max(), boxes[:, 2].min(), boxes[:, 3].max()))
    rec, beds = Recording(CutOut(rec.film, whole), rec.times, None, rec.log, rec.targets), [(bed.crop(whole), n) for bed, n in beds]
    shape = rec.film[0].shape
    heads = np.stack([np.interp(rec.times - lag, states[:, 0], states[:, k]) for k in (1, 2)], 1)
    away = 100 if cards else 70
    count, sure = range(len(rec.targets)), True
    tell(f"Finding the edge of every {rec.targets[0].noun.lower()}")
    with ThreadPoolExecutor(HANDS) as pool:
        views = list(pool.map(lambda k: _clear_view(rec, k, heads, lag, away), count))
    if cards:
        bed, got, sure = _real_bed(rec, beds, views)
        sure = bool(sure)
    else:
        bed, got = beds[0][0], _measure_tins(rec, beds[0][0], views, layout_centres or [t.centre for t in rec.targets])
    tell("Taking the laser head out of the picture")
    plate = _without_head(rec.film)
    lines, total, found = Lines(rec, laps, lag), np.zeros(shape[:2], np.float32), []
    turns = _turns(bed, np.mean([t.centre for t in rec.targets], 0))
    tell("Drawing the pictures")
    with ThreadPoolExecutor(HANDS) as pool:
        followed = list(pool.map(lambda k: lines.follow(k, bed, stack=True), count))
    drawn = [line for _, line in followed]
    for k, (t, g) in enumerate(zip(rec.targets, got)):
        line = drawn[k]
        total = np.maximum(total, line)
        dx, dy = (float(v) for v in np.asarray(g["centre"]) - t.centre)
        turn = None if g["tilt"] is None else g["tilt"] - t.tilt
        good, why = bool(g["good"]) and sure, g["note"]
        if math.hypot(dx, dy) > MAX_MOVE:
            good, why = False, f"more than {MAX_MOVE:g} mm away"
        elif not good:
            why = "edge not clear"
        found.append(Found(t.index, t.name, round(dx, 2), round(dy, 2), None if turn is None else round(turn, 2), bool(good),
                           why, g["points"], g["of"], round(g["fit"], 2)))
        if t.card:
            found[-1].flag = _agree(found[-1], bed.misses, k, _line_miss(t, laps[k], followed[k][0], bed))
            from .tinjig import card_shape
            edge = np.array(card_shape(*t.card, g["tilt"])) + g["centre"]
        else:
            a = np.linspace(0, math.tau, 121)
            edge = np.stack([np.cos(a), np.sin(a)], 1) * t.diameter / 2 + g["centre"]
        box = _box(bed, np.r_[np.array(t.path), edge], shape, .05, 7)
        b0, b1, c0, c1 = box
        scale = min(5.0, 700 / max(b1 - b0, c1 - c0, 1))
        im = _paint(plate[b0:b1, c0:c1], line[b0:b1, c0:c1], turns, scale)
        im.save(folder / f"{t.noun.lower()}-{t.index + 1}.png")
        if g["points"]:
            _draw_edge(im, bed, edge, (b0, b1, c0, c1), turns, scale, (90, 255, 120) if good else (255, 190, 70))
        im.save(folder / f"{t.noun.lower()}-{t.index + 1}-edge.png")
    _paint(plate, total, turns, min(3.0, 1500 / max(shape[:2]))).save(folder / "all.png")
    span = float(rec.times[-1] - rec.times[0])
    result = Result(found, folder, bed, lag, len(rec.times), span, turns, sure)
    (folder / "result.json").write_text(json.dumps(dict(
        made=time.strftime("%Y-%m-%d %H:%M:%S"), sure=sure, found=[vars(f) for f in found], dot_rms_mm=bed.rms, dots_used=bed.used,
        camera_delay_s=lag, pictures=len(rec.times), seconds=span), indent=1), encoding="utf-8")
    return result
