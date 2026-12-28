"""The jig window's Camera check tab. Everything that measures or moves the laser is in camera_check."""
import math
import os
import queue
import shutil
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import numpy as np
from PIL import Image, ImageTk

from . import camera_check as cc, outlines, tinjig
from .presets import DATA_DIR

FOLDER = DATA_DIR / "Camera checks"
ROOM = 3 * 2 ** 30               # bytes free before filming; one check needs about 1.5 GB until it is measured
LIVE, ALL = "live", "all"


def arrow(value, minus, plus):
    return "0" if abs(value) < .05 else f"{plus if value > 0 else minus} {abs(value):.1f}"


class CameraTab(ttk.Frame):
    def __init__(self, jig, master):
        super().__init__(master, padding=6)
        self.jig, self.app = jig, jig.app
        self.phase = None                # None, "camera", "laser" or "measuring"
        self.camera = self.film = self.log = self.result = None
        self.targets, self.keys, self.ticked, self.before = [], {}, set(), {}
        self.turns = 1                   # the GoPro is mounted sideways
        self.news = queue.SimpleQueue()
        self.shown, self.looking, self.step = None, False, None
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.run_button = ttk.Button(bar, text="Run camera check", command=self.run)
        self.run_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="Stop check", command=self.stop)
        self.stop_button.pack(side="left", padx=4)
        self.signal = tk.StringVar(value="GoPro: looking…")
        ttk.Label(bar, textvariable=self.signal).pack(side="right")
        self.fresh = None                # the last live picture and when it last changed
        self.note = tk.StringVar(value="The GoPro films the 1% outline of every piece, then this shows how far each print is off. "
                                       "Nothing moves in the jig until you say so.")
        ttk.Label(self, textvariable=self.note, wraplength=820, justify="left").pack(fill="x", pady=4)
        side = ttk.Frame(self)
        side.pack(side="right", fill="y", padx=(6, 0))
        self.rows = ttk.Treeview(side, show="headings", columns=("piece", "x", "y", "turn", "reading", "use"), selectmode="browse", height=12)
        for key, title, width in (("piece", "", 90), ("x", "Move ←→", 70), ("y", "Move ↑↓", 70), ("turn", "Turn ↺↻", 60), ("reading", "Reading", 105), ("use", "Use", 40)):
            self.rows.heading(key, text=title)
            self.rows.column(key, width=width, anchor="w" if key in ("piece", "reading") else "center", stretch=False)
        self.rows.bind("<<TreeviewSelect>>", lambda _: self.show())
        self.rows.bind("<ButtonRelease-1>", self.toggle)
        self.use_button = ttk.Button(side, text="Use ticked moves", command=self.apply)
        self.undo_button = ttk.Button(side, text="Put them back", command=self.undo)
        self.folder_button = ttk.Button(side, text="Open these pictures", command=self.open_folder)
        for button in (self.folder_button, self.undo_button, self.use_button):      # first, so a small window never hides them
            button.pack(side="bottom", fill="x", pady=(2, 0))
        self.rows.pack(fill="y", expand=True)
        self.picture = tk.Label(self, background="#10181e", foreground="#edf3f4", justify="center")
        self.picture.pack(side="left", fill="both", expand=True)
        self.app.event_hooks.append(self.on_event)
        for left in FOLDER.glob("*/film.tmp"):       # Studio closed during a check; this film is of no more use
            try:
                left.unlink()
            except OSError:
                pass
        self.fill()
        self._after = self.after(200, self.tick)

    # ---------------------------------------------------------------- the check
    def targets_now(self):
        """Every enabled piece at the position on screen, as its own 1% check would trace it."""
        jig, layout, out = self.jig, self.jig.project.layout, []
        for i in layout.enabled():
            if not jig.project.layers.get(i) or layout.slots[i].done:
                continue
            if layout.card:
                path = cc.short_steps(layout.card_path(i))
                x, y = layout.centre(i)
                centre = (x + layout.slots[i].image_dx, y + layout.slots[i].image_dy)
                out.append(cc.Target(i, "Card", path, centre, layout.card_dots(i), card=tuple(layout.card), tilt=layout.slots[i].tilt))
                continue
            key, plans = jig.overview.get(i, (None, None))
            if key != jig.project.placement_key(i) or not plans:
                raise ValueError("Wait for the jig preview to finish, then run it again.")
            partner = plans[1][0] if len(plans) > 1 else None
            paths, message = outlines.jig_artwork_circle(plans[0][0], plans[0][2]["image_perimeter_border_mm"], partner)
            if len(paths) != 1:
                raise ValueError(f"Tin {i + 1}: {message}")
            path = np.array(paths[0], float)
            centre = tuple((path.min(0) + path.max(0)) / 2)
            out.append(cc.Target(i, "Tin", [tuple(p) for p in path], centre,
                                 diameter=layout.outside_diameter or min(layout.pitch_x, layout.pitch_y)))
        if not out:
            raise ValueError("There is nothing unfinished to check in this jig.")
        points = np.array([p for t in out for p in t.path] + [(0, 0)])
        if (np.ptp(points, 0) > tinjig.CONTROLLER_TRAVEL).any():
            raise ValueError("The outlines reach past the laser's travel. Adjust the layout.")
        return out

    def run(self):
        jig, app = self.jig, self.app
        if self.phase:
            return
        if app._picture_job_in_use():
            self.note.set("Wait for the laser to finish what it is doing.")
            return
        if not app.can_keep_live_jig_zero(jig.jig_ref()):
            self.note.set("Set the shared zero or recover it in Studio. Wait for the laser to become idle.")
            return
        if (jig.dirty or jig.file is None) and not jig.save():      # keeps the positions on screen
            self.note.set(jig.status.get())
            return
        try:
            targets = self.targets_now()
            FOLDER.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(FOLDER).free < ROOM:
                raise ValueError("The PC needs 3 GB free while it films. The film is deleted after measuring.")
        except (ValueError, OSError) as exc:
            self.note.set(str(exc))
            return
        noun, n = targets[0].noun.lower(), len(targets)
        how = (f"The 1% dot blinks at four spots inside each card, then goes round its edge once. {n} cards take about {max(1, round(n * .55))} minutes."
               if targets[0].dots else f"The 1% dot goes round each {noun} once. {n} {noun}s take about {max(1, round(n * .18))} minutes.")
        if not messagebox.askokcancel("Camera check", how + "\n\nWatch the head. It returns to job zero after the check.", parent=jig):
            return
        name = "".join(c if c.isalnum() or c in " -_" else "_" for c in jig.file.stem)[:40].strip()
        self.folder = FOLDER / f"{time.strftime('%Y-%m-%d_%H%M%S')} {name}"
        try:
            self.folder.mkdir(parents=True)
            self.film = cc.Film(self.folder / "film.tmp")
        except OSError as exc:
            self.note.set(f"The check could not start. {exc}")
            return
        self.targets, self.log = targets, cc.Log()
        self.keys = {t.index: jig.project.placement_key(t.index) for t in targets}
        self.layout_centres = [jig.project.layout.base(t.index) for t in targets]
        self.result, self.ticked, self.before, self.step = None, set(), {}, None
        self.fill()
        self.phase, self.since = "camera", cc.clock()
        self.note.set("Checking the GoPro picture…")
        self.camera = self.make_camera(self.film)
        self.camera.start()

    @staticmethod
    def make_camera(film):
        return cc.Camera(film)

    def start_laser(self):
        app = self.app
        same = all(self.jig.project.placement_key(i) == key for i, key in self.keys.items())
        if app._picture_job_in_use() or not same or not app.can_keep_live_jig_zero(self.jig.jig_ref()) or app.worker is None:
            self.fail("The jig or the laser changed. Nothing was moved. Run it again.")
            return
        worker = app.worker
        worker.context = app.setup_context()

        def progress(i, n, name, what):
            self.step = i, n, what
        self.phase = "laser"
        app.perim_running = True          # the same busy sign Studio's own checks use, so Stop check works too
        worker.submit("camera", cc.drive, self.targets, self.log, int(app.settings.get("perimeter_feed", 1500)),
                      cancel=worker.cancel, shutdown=worker.quit, progress=progress,
                      status=lambda st: app.events.put(("status", st)))
        app.refresh_laser_page()

    def on_event(self, ev):
        if self.phase != "laser":
            return
        if ev[0] == "done" and ev[1] == "camera":
            self.phase = "tail"           # the picture runs about half a second behind the laser
            self.since = cc.clock()
        elif ev[0] == "failed" and ev[1] == "camera":
            self.fail(f"The camera stopped: {self.camera.error}" if self.camera.error else
                      "Camera check stopped. The jig was not changed." if "cancelled" in ev[2] else f"Camera check stopped. {ev[2]}")
        elif ev[0] in ("link_lost", "disconnected"):
            self.fail("Camera check stopped: the laser disconnected.")

    def stop(self):
        if self.phase == "camera":
            self.fail("Camera check cancelled. Nothing was moved.")
        elif self.phase == "laser":
            self.app.stop_perimeter()
            self.note.set("Stopping. The head goes back to job zero.")

    def end_camera(self):
        if self.camera:
            self.camera.done.set()
            self.camera.join(3)
        self.camera = None

    def drop_film(self):
        if self.film is not None:
            try:
                self.film.close()
            except OSError:
                pass
        self.film = None

    def keep_film(self):
        """Only the latest unread film is kept."""
        try:
            for old in [*FOLDER.glob("*/film.kept"), *FOLDER.glob("*/film.json")]:
                old.unlink()
            self.film.keep(self.log, self.targets)
        except OSError:
            pass

    def fail(self, text):
        self.end_camera()
        self.drop_film()
        try:
            self.folder.rmdir()           # only ever the empty folder made for this check
        except OSError:
            pass
        self.phase = None
        self.note.set(text)

    def measure(self):
        self.end_camera()
        self.phase = "measuring"
        film, log, targets, folder, centres = self.film, self.log, self.targets, self.folder, self.layout_centres

        def work():
            try:
                shape = film.shape
                rec = cc.Recording(film, np.array(film.times), (shape[1] / 2, shape[0] / 2), log, targets)
                self.news.put(("result", cc.analyse(rec, folder, centres, lambda text: self.news.put(("note", text + "…")))))
            except Exception as exc:
                self.news.put(("failed", f"The pictures could not be measured. {exc}"))
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- every fifth of a second
    def tick(self):
        try:
            if self.phase == "camera":
                self.wait_for_camera()
            elif self.phase in ("laser", "tail"):
                if self.camera.error:
                    if self.phase == "laser":
                        self.app.stop_perimeter()
                    self.note.set(f"The camera stopped: {self.camera.error} The head goes back to job zero.")
                elif self.phase == "laser" and self.step and not self.app.worker.cancel.is_set():
                    i, n, what = self.step
                    self.note.set({"dots": f"Dot {i} of {n}", "tracing": f"Tracing, {100 * i // max(n, 1)}%"}.get(what, "Back to job zero")
                                  + f" · {len(self.film):,} pictures")
                if self.phase == "tail" and cc.clock() - self.since > 1.2:
                    if self.camera.error:
                        self.fail(f"The camera stopped before the end: {self.camera.error}")
                    else:
                        self.measure()
            while not self.news.empty():
                kind, value = self.news.get_nowait()
                if kind == "note":
                    self.note.set(value)
                elif kind == "live":
                    self.looking = False
                    self.tell_signal(value)
                    if self.wants_live():
                        self.put(value)
                else:
                    if kind == "failed" or not value.sure:
                        self.keep_film()
                    self.drop_film()
                    if kind == "failed":
                        self.fail(value)
                    else:
                        self.finish(value)
            self.look()
            self.buttons()
        finally:
            self._after = self.after(200, self.tick)

    def wait_for_camera(self):
        if self.camera.error:
            self.fail(f"{self.camera.error} Nothing was moved.")
        elif len(self.film) >= 8 and cc.clock() - self.since > 2:
            if self.film.shape[1] < cc.MIN_WIDTH:
                self.fail(f"The GoPro picture is only {self.film.shape[1]} dots wide. Maximize the receiver's window, then run it again.")
            else:
                self.start_laser()
        elif cc.clock() - self.since > 6:
            self.fail("The GoPro picture isn't changing. Check its live view. Nothing was moved.")

    def finish(self, result):
        self.phase, self.result, self.turns = None, result, result.turns
        self.ticked = {f.index for f in result.found if f.good and not f.lined_up
                       and f.flag in ("", "dots not seen")}     # its dots can hide behind the head; the moving line agrees
        self.fill()
        self.rows.selection_set(ALL)
        off = len(self.ticked)
        good = sum(f.good for f in result.found)
        self.note.set(result.summary() + ("" if not good else f" {off} would line up better if moved. Look, then use the ticked moves and run it again."
                                          if off else " Every clear one is lined up, as close as the camera can tell."))

    # ---------------------------------------------------------------- results
    def fill(self):
        self.rows.delete(*self.rows.get_children())
        self.rows.insert("", "end", LIVE, values=("Live view", "", "", "", "", ""))
        if self.result:
            self.rows.insert("", "end", ALL, values=("All together", "", "", "", "", ""))
            for f in self.result.found:
                self.rows.insert("", "end", str(f.index), values=self.values(f))
        else:
            self.rows.selection_set(LIVE)
        self.buttons()

    def values(self, f):
        if f.index in self.before:
            reading = "Moved"
        elif not f.good:
            reading = f.why.capitalize() or "Look at it"
        elif f.lined_up:
            reading = "Lined up"
        else:
            reading = "Off"
        if f.flag:
            reading = f.flag.capitalize()
        turn = "" if f.turn is None else arrow(f.turn, "↻", "↺") + ("°" if abs(f.turn) >= .05 else "")
        return f.name, arrow(f.dx, "←", "→"), arrow(f.dy, "↓", "↑"), turn, reading, "✓" if f.index in self.ticked else "–"

    def toggle(self, event):
        row = self.rows.identify_row(event.y)
        if self.phase or self.before or not row.isdigit() or self.rows.identify_column(event.x) != "#6":
            return
        i = int(row)
        f = next(f for f in self.result.found if f.index == i)
        if math.hypot(f.dx, f.dy) > cc.MAX_MOVE or not f.points or not self.result.sure:
            self.note.set(f"{f.name} wasn't found well enough to move.")
            return
        self.ticked ^= {i}
        self.rows.item(row, values=self.values(f))
        self.buttons()

    def apply(self):
        """Shift only the ticked prints, exactly as Move print would, and turn a card's artwork with its card.
        Saved with the jig, and undone with one button."""
        jig, moved, skipped = self.jig, {}, []
        if self.phase or self.before or not self.result:
            return
        for f in self.result.found:
            if f.index not in self.ticked or not self.result.sure:
                continue
            if jig.project.placement_key(f.index) != self.keys.get(f.index) or not jig.edit_allowed(f.index):
                skipped.append(f.name)
                continue
            slot = jig.project.layout.slots[f.index]
            moved[f.index] = slot.image_dx, slot.image_dy, slot.tilt, slot.image_turn
            slot.image_dx, slot.image_dy = round(slot.image_dx + f.dx, 6), round(slot.image_dy + f.dy, 6)
            if f.turn is not None and abs(f.turn) >= cc.TURN:
                slot.tilt, slot.image_turn = round(slot.tilt + f.turn, 3), round(slot.image_turn + f.turn, 3)
            jig.pending_preview.pop(f.index, None)
        if moved:
            self.before = moved
            self.after_keys = {i: jig.project.placement_key(i) for i in moved}
            self.ticked = set()
            jig.changed()
            self.fill()
        self.note.set((f"Moved {len(moved)}. Run the camera check again to see them." if moved else "Nothing was moved.")
                      + (f" Left alone because they changed since the check or are already printed: {', '.join(skipped)}." if skipped else ""))

    def undo(self):
        jig, back = self.jig, 0
        for i, back_to in self.before.items():
            if i < len(jig.project.layout.slots) and jig.project.placement_key(i) == self.after_keys[i] and jig.edit_allowed(i):
                slot = jig.project.layout.slots[i]
                slot.image_dx, slot.image_dy, slot.tilt, slot.image_turn = back_to
                jig.pending_preview.pop(i, None)
                back += 1
        left = len(self.before) - back
        self.before = {}
        if back:
            jig.changed()
        self.fill()
        self.note.set(f"Put {back} back where they were." + (f" {left} had been changed since and were left alone." if left else ""))

    def open_folder(self):
        if self.result:
            os.startfile(str(self.result.folder))

    def reset(self):
        """Another jig was opened: the old readings don't belong to it."""
        self.result, self.ticked, self.before, self.keys = None, set(), {}, {}
        self.fill()

    def buttons(self):
        def on(button, yes):
            button.state(["!disabled" if yes else "disabled"])
        on(self.run_button, not self.phase)
        on(self.stop_button, self.phase in ("camera", "laser"))
        on(self.use_button, not self.phase and self.result and self.ticked and not self.before)
        on(self.undo_button, not self.phase and self.before)
        on(self.folder_button, not self.phase and self.result)

    # ---------------------------------------------------------------- pictures
    def picked(self):
        got = self.rows.selection()
        return got[0] if got else LIVE

    def wants_live(self):
        return self.phase != "measuring" and (self.phase or self.picked() == LIVE)

    def look(self):
        """The live picture, only while this tab is open. Read away from the window, so nothing here can stall."""
        if self.looking or not self.winfo_viewable() or self.phase in ("tail", "measuring"):
            return
        self.looking = True
        film = self.film

        def work():
            try:
                shot = film[-1] if film is not None and len(film) else cc.live_picture()
                self.news.put(("live", shot))
            except Exception as exc:
                self.news.put(("live", str(exc) if isinstance(exc, cc.CameraError) else "No GoPro picture."))
        threading.Thread(target=work, daemon=True).start()

    def tell_signal(self, shot):
        """One plain line: is the GoPro's picture coming in?"""
        if isinstance(shot, str):
            self.fresh = None
            self.signal.set("GoPro: not receiving")
            return
        now, small = cc.clock(), shot[::9, ::9].copy()
        if self.fresh is None or not np.array_equal(small, self.fresh[0]):
            self.fresh = small, now
        if now - self.fresh[1] > 3:
            self.signal.set("GoPro: picture frozen")
        else:
            self.signal.set("GoPro: receiving" + ("" if shot.shape[1] >= cc.MIN_WIDTH else " · too small, maximize the receiver"))

    def put(self, shot):
        if isinstance(shot, str):
            self.picture.configure(image="", text=shot, wraplength=max(200, self.picture.winfo_width() - 40))
            self.shown = None
            return
        im = shot if isinstance(shot, Image.Image) else Image.fromarray(np.rot90(shot[..., ::-1], self.turns).copy())
        w, h = max(80, self.picture.winfo_width() - 4), max(80, self.picture.winfo_height() - 4)
        k = min(w / im.width, h / im.height)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.BILINEAR)
        self.shown = ImageTk.PhotoImage(im, master=self)
        self.picture.configure(image=self.shown, text="")

    def show(self):
        row = self.picked()
        if row == LIVE or not self.result or self.phase:
            return
        if row == ALL:
            file = self.result.folder / "all.png"
        else:
            f = next(f for f in self.result.found if str(f.index) == row)
            file = self.result.folder / f"{f.name.lower().replace(' ', '-')}-edge.png"
        try:
            with Image.open(file) as im:
                self.put(im.convert("RGB"))
        except OSError as exc:
            self.put(f"That picture could not be opened. {exc}")

    def close(self):
        self.after_cancel(self._after)
        if self.on_event in self.app.event_hooks:
            self.app.event_hooks.remove(self.on_event)
