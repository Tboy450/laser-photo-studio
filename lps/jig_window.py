"""One board for tin artwork, alignment and the ordinary checked Studio runner."""
import copy
import math
import queue
import threading
from functools import lru_cache
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import jig_project, jobs, outlines, simulate, tinjig
from .jig_runlist import RunList
from .dialogs import FormDialog


class JigWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Flush tin jig · Laser Photo Studio")
        self.geometry("880x650")
        self.project = jig_project.Project(tinjig.flush_layout())
        self.index = 0
        self.file = None
        self.dirty = False
        self.checked = []
        self.overview = {}
        self.batch = None
        self.frame_proofs = {}
        self._preview_after = None
        self._monitor_after = None
        self._last_run_identity = None
        self._batch_states = {}
        self.check_stop = None
        self.carton_travel = None
        self.status = tk.StringVar(value="9 tins in three flush rows. 2 1/16 in outside diameter (52.3875 mm). "
                                         "Use Flush spacing to enter another diameter.")
        self.pocket_label = tk.StringVar()
        self.map_mode = tk.StringVar(value="Burn map")
        ttk.Label(self, text="1  Centre Tin 1 and set shared zero once.   2  Select a tin and adjust.   3  Frame, then Run.",
                  wraplength=820).pack(fill='x', padx=8, pady=5)
        bar = ttk.Frame(self, padding=5)
        bar.pack(fill="x")
        for name, action in (("New layout…", self.new), ("Open jig…", self.open), ("Save jig", self.save),
                             ("Save as…", lambda: self.save(True)), ("Flush spacing…", self.flush_spacing),
                             ("Layout…", self.edit_layout)):
            ttk.Button(bar, text=name, command=action).pack(side="left", padx=2)
        self.canvas = tk.Canvas(self, background="#20262b", height=210, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=6)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        footer = ttk.Frame(self, padding=6)
        footer.pack(fill="x")
        header = ttk.Frame(footer)
        header.pack(fill="x")
        ttk.Label(header, textvariable=self.pocket_label).pack(side="left")
        ttk.Button(header, text="Edit pocket…", command=self.edit_pocket).pack(side="right")
        self.layers = tk.Listbox(footer, height=3, exportselection=False)
        self.layers.pack(fill="x", pady=3)
        self.layers.bind("<<ListboxSelect>>", lambda _: self.display())
        art = ttk.Frame(footer)
        art.pack(fill='x', pady=3)
        ttk.Button(art, text='Choose logo…', command=self.choose_logo).pack(side='left')
        ttk.Button(art, text='Open logo folder', command=self.open_logo_folder).pack(side='left', padx=4)
        ttk.Label(art, text='Image width').pack(side='left', padx=(10, 3))
        self.width = tk.StringVar()
        ttk.Entry(art, textvariable=self.width, width=7).pack(side='left')
        ttk.Label(art, text='mm').pack(side='left', padx=3)
        ttk.Button(art, text='Resize', command=self.resize_artwork).pack(side='left')
        ttk.Button(art, text='Next tin →', command=self.next_tin).pack(side='right')
        row = ttk.Frame(footer)
        row.pack(fill="x")
        for name, action in (("Add job…", self.add), ("Use current checked job", self.add_current),
                             ("Remove layer", self.remove), ("Preview pocket", self.check)):
            ttk.Button(row, text=name, command=action).pack(side="left", padx=1)
        switch = ttk.Combobox(row, textvariable=self.map_mode, state="readonly", width=14,
                              values=["Burn map", "Image circle", "Travel"])
        switch.pack(side="right")
        switch.bind("<<ComboboxSelected>>", lambda _: self.display())
        carton = ttk.Frame(footer)
        carton.pack(fill="x", pady=2)
        ttk.Button(carton, text="Copy layers to empty pockets", command=self.fill_empty).pack(side="left")
        ttk.Button(carton, text="Preview travel", command=lambda: self.check(whole=True)).pack(side="left", padx=2)
        ttk.Button(carton, text="Run list…", command=self.open_run_list).pack(side="left", padx=2)
        ttk.Button(carton, text="Open selected layer in Check", command=self.open_selected).pack(side="right")
        alignment = ttk.Frame(footer)
        alignment.pack(fill="x", pady=2)
        self.adjust_mode = tk.StringVar(value="Nudge artwork")
        adjust_picker = ttk.Combobox(alignment, textvariable=self.adjust_mode, state="readonly", width=15,
                                    values=("Nudge artwork", "Jog laser head"))
        adjust_picker.pack(side="left", padx=2)
        self.artwork_step = tk.StringVar(value="0.25")
        self.step_picker = ttk.Combobox(alignment, textvariable=self.artwork_step, state="readonly", width=5,
                                       values=("0.05", "0.1", "0.25", "0.5", "1"))
        self.step_picker.pack(side="left")
        adjust_picker.bind("<<ComboboxSelected>>", self.update_adjustment_steps)
        ttk.Label(alignment, text="mm").pack(side="left", padx=2)
        for label, dx, dy in (("←", -1, 0), ("→", 1, 0), ("↑", 0, 1), ("↓", 0, -1)):
            ttk.Button(alignment, text=label, width=3,
                       command=lambda dx=dx, dy=dy: self.adjust_position(dx, dy)).pack(side="left")
        ttk.Button(alignment, text="Use head as tin centre", command=self.capture_centre).pack(side="right")
        self.dot_button = ttk.Button(alignment, text="Position dot (1%)", command=lambda: self.app.toggle_dot())
        self.dot_button.pack(side="right")
        actions = ttk.Frame(footer)
        actions.pack(fill="x", pady=2)
        ttk.Button(actions, text="Set shared zero…", command=self.set_shared_zero).pack(side="left")
        ttk.Button(actions, text="Go to zero", command=self.go_to_zero).pack(side="left")
        ttk.Button(actions, text="Frame circle (1%)", command=self.frame_selected).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="Frame artwork (1%)", command=lambda: self.frame_selected("sticker")).pack(side="left")
        ttk.Button(actions, text="Stop frame", command=lambda: self.app.stop_perimeter()).pack(side="left")
        ttk.Button(actions, text="Run selected tin…", command=self.run_selected).pack(side="right")
        run = ttk.Frame(footer)
        run.pack(fill='x', pady=3)
        self.run_buttons = {}
        for title, command in (('Pause', 'pause'), ('Resume', 'resume'), ('Stop after row', 'stop'), ('Emergency stop', 'estop')):
            button = ttk.Button(run, text=title, command=lambda cmd=command: self.control_run(cmd))
            button.pack(side='left', padx=2)
            self.run_buttons[command] = button
        ttk.Button(run, text='More setup…', command=self.toggle_details).pack(side='right')
        self.run_progress = ttk.Progressbar(footer, maximum=100)
        self.run_progress.pack(fill='x')
        self.run_text = tk.StringVar(value='No jig run in progress.')
        ttk.Label(footer, textvariable=self.run_text, wraplength=820).pack(anchor='w')
        self._detail_frames = (bar, row, carton)
        self._details_open = True
        self.toggle_details()
        ttk.Label(footer, textvariable=self.status, wraplength=720, justify="left").pack(anchor="w", pady=4)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.monitor_run()

    def toggle_details(self):
        self._details_open = not self._details_open
        for frame in self._detail_frames:
            if self._details_open:
                frame.pack(fill='x')
            else:
                frame.pack_forget()

    def choose_logo(self):
        from .sample_library import SampleLibrary
        self._logo_picker = SampleLibrary(self.app, choose_artwork=self.replace_logo)

    def open_logo_folder(self):
        from .sample_library import logo_directory
        import os
        try:
            folder = logo_directory(self.app.settings)
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError as exc:
            self.status.set(f'Could not open logo folder: {exc}')

    def edit_allowed(self):
        slot = self.project.layout.slots[self.index]
        if self.app._picture_job_in_use() or slot.done or not slot.enabled:
            self.status.set('Choose an unfinished tin and wait for the active operation to finish.')
            return False
        if self.batch:
            records = self.batch.records()
            if any(self.batch.entries[i].pocket == self.index for i in records):
                self.status.set('This tin has a recorded run. Keep its setup for recovery; use New batch for fresh tins.')
                return False
        return True

    def replace_logo(self, path):
        selected = self.layers.curselection()
        if not selected or not self.edit_allowed():
            return False
        if len(self.project.layers.get(self.index, [])) > 1:
            self.status.set('This tin has registered layers. Replace the matched set using More setup → Add job.')
            return False
        if self.file is None:
            self.status.set('Save this jig once before choosing its logo.')
            if not self.save():
                return False
        try:
            revised = jig_project.revised_layer(self.project.layers[self.index][selected[0]], artwork=path)
            candidate = copy.deepcopy(self.project)
            candidate.layers[self.index][selected[0]] = revised
            candidate.check(self.index)
            self.project = candidate
            self.changed()
            self.status.set('Logo changed. The print recipe, round tin and shared zero are retained. Review and frame this tin.')
            return True
        except Exception as exc:
            self.status.set(f'Logo was not changed. {exc}')
            return False

    def resize_artwork(self):
        if not self.edit_allowed():
            return
        try:
            width = float(self.width.get())
            candidate = copy.deepcopy(self.project)
            candidate.layers[self.index] = [jig_project.revised_layer(layer, width=width)
                                            for layer in candidate.layers.get(self.index, [])]
            if not candidate.layers[self.index]:
                raise ValueError('Assign a logo first.')
            candidate.check(self.index)
            self.project = candidate
            self.changed()
            self.status.set('Image resized proportionally, including its padding. Tin and zero retained. Frame the new size.')
        except Exception as exc:
            self.status.set(f'Size was not changed. {exc}')

    def ensure_batch(self):
        if self.file is None:
            raise ValueError('Save the jig first.')
        if self.batch is None or self.batch.jig != self.file.resolve():
            self.batch = RunList.latest(self.file) or RunList.create(self.file)
        expected = [(i, n, layer.digest) for i in self.project.layout.queue()
                    for n, layer in enumerate(self.project.layers.get(i, []))]
        actual = [(row.pocket, row.layer, row.digest) for row in self.batch.entries]
        if actual != expected:
            records = self.batch.records()
            if not records:
                self.batch = RunList.create(self.file)
            else:
                # Updating unprinted artwork keeps the existing batch identity and completed rows.
                from .jig_runlist import Entry
                entries = list(self.batch.entries)
                for idx, row in enumerate(entries):
                    layers = self.project.layers.get(row.pocket, [])
                    if idx not in records and row.layer < len(layers):
                        layer = layers[row.layer]
                        entries[idx] = Entry(row.pocket, row.layer, layer.name, layer.digest)
                if {(p, n) for p, n, _ in expected} != {(r.pocket, r.layer) for r in entries}:
                    raise ValueError('The batch layout changed. Review its run list before starting another tin.')
                self.batch.entries = entries
                jobs.write_json(self.batch.file, dict(version=1, jig=str(self.batch.jig), batch=self.batch.batch,
                                                     entries=[vars(row) for row in entries]))
        return self.batch

    def next_tin(self):
        indices = [i for i in self.project.layout.queue() if self.project.layers.get(i)]
        if not indices:
            return
        for i in indices[indices.index(self.index)+1:] + indices[:indices.index(self.index)+1] if self.index in indices else indices:
            if self._batch_states.get(i) != 'Finished':
                self.select(i)
                return
        self.status.set('All tins in this batch are finished. Choose New batch for fresh tins.')

    def control_run(self, command):
        folder = getattr(self.app, 'active_folder', None)
        ref = (jobs.read_json(Path(folder) / 'job.json', {}) or {}).get('jig_reference') if folder else None
        if not ref or not self.file or ref.get('file') != str(self.file.resolve()):
            self.status.set('There is no active run for this jig.')
            return
        if command == 'resume':
            self.app.resume_run()
        else:
            self.app.control(command)

    def monitor_run(self):
        app = self.app
        folder = getattr(app, 'active_folder', None)
        state = getattr(app, 'run_state', None) or {}
        identity = (folder, state.get('phase'))
        if identity != self._last_run_identity:
            self._last_run_identity = identity
            doc = jobs.read_json(Path(folder) / 'job.json', {}) if folder else {}
            self._run_ref = (doc or {}).get('jig_reference') or {}
            if self.batch:
                records = self.batch.records()
                self._batch_states = {row.pocket: self.batch.status(i, self.project, records)
                                      for i, row in enumerate(self.batch.entries)}
                self.draw()
        mine = bool(self.file and getattr(self, '_run_ref', {}).get('file') == str(self.file.resolve()))
        phase = state.get('phase') if mine else None
        owned = mine and folder == getattr(app, 'owned_run_folder', None)
        allowed = {'pause': phase == 'running', 'resume': phase == 'paused' or phase == 'stopped' and bool(state.get('resume')),
                   'stop': phase in ('running', 'paused', 'waiting_photo'),
                   'estop': phase in ('running', 'paused', 'waiting_photo', 'connecting')}
        for cmd, button in self.run_buttons.items():
            button.state(['!disabled'] if owned and allowed[cmd] else ['disabled'])
        self.run_progress.configure(value=100 * state.get('progress', 0) if mine else 0)
        self.dot_button.configure(text='Dot OFF' if getattr(app, 'dot_on', False) else 'Position dot (1%)')
        if mine:
            self.run_text.set(f"Tin {self._run_ref['pocket']+1} · {phase} · {state.get('progress', 0)*100:.0f}% sent. "
                              + state.get('message', ''))
        else:
            self.run_text.set('No run for this jig. Select a tin, frame its placement, then Run selected tin.')
        self._monitor_after = self.after(500, self.monitor_run)

    def open_run_list(self):
        from .jig_runlist_window import RunListWindow
        if (self.dirty or self.file is None) and not self.save():
            return
        old = getattr(self, "_run_list", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        self._run_list = RunListWindow(self)
        self.batch = self._run_list.batch

    def close(self):
        if self.may_replace():
            self.cancel_check()
            for timer in (self._preview_after, self._monitor_after):
                if timer:
                    self.after_cancel(timer)
            self.destroy()

    def may_replace(self):
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel("Tin jig", "Save your jig changes?", parent=self)
        return answer is False or (answer is True and self.save())

    def save(self, choose=False):
        path = self.file if not choose else None
        path = path or filedialog.asksaveasfilename(parent=self, title="Save tin jig", defaultextension=".lpsjig",
                                                    filetypes=[("Studio tin jig", "*.lpsjig")])
        if not path:
            return False
        try:
            self.project.save(path)
        except OSError as exc:
            self.status.set(str(exc))
            return False
        self.file, self.dirty = Path(path), False
        self.title(f"Tin jig · {self.file.name}")
        self.status.set(f"Saved {self.file}")
        return True

    def open(self, path=None):
        path = path or filedialog.askopenfilename(parent=self, title="Open tin jig",
                                                 filetypes=[("Studio tin jig", "*.lpsjig")])
        if not path:
            return
        try:
            project = jig_project.Project.read(path)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.status.set(f"Could not open the jig. {exc}")
            return
        if self.may_replace():
            self.project, self.file, self.index, self.dirty = project, Path(path), 0, False
            self.batch = RunList.latest(self.file)
            self.overview.clear()
            self.frame_proofs.clear()
            self.title(f"Tin jig · {self.file.name}")
            self.refresh("Select a tin, then frame it or preview the job.")

    def new(self):
        picker = tk.Toplevel(self)
        picker.title("New tin layout")
        selected = tk.StringVar(picker, value=self.project.layout.name if self.project.layout.name in tinjig.PRESETS else "6 (3 x 2)")
        ttk.Combobox(picker, values=list(tinjig.PRESETS), textvariable=selected, state="readonly", width=36).pack(padx=10,pady=8)
        def create():
            name = selected.get()
            picker.destroy()
            if self.may_replace():
                diameter = self.project.layout.outside_diameter or self.project.layout.pitch_x
                self.project = jig_project.Project(tinjig.flush_layout(name, diameter))
                self.batch = None
                self.overview.clear()
                self.frame_proofs.clear()
                self.file, self.index, self.dirty = None, 0, True
                self.title("Tin jig · New layout")
                self.refresh(f"Flush rows. Tin outside diameter and both centre spacings are {diameter:g} mm.")
        ttk.Button(picker, text="Create layout", command=create).pack(pady=6)
        picker.transient(self)
        picker.grab_set()

    def flush_spacing(self):
        layout = self.project.layout
        diameter = layout.outside_diameter or layout.pitch_x
        values = FormDialog(self, "Flush tin spacing",
            [("diameter","Tin outside diameter (mm)",diameter,"float")],
            intro="Touching tins in straight rows use one outside diameter between centres in both directions. "
                  "Existing individual pocket adjustments are retained.").result
        if values:
            try:
                if any(s.done for s in layout.slots):
                    raise ValueError("Completed pockets lock the layout.")
                d = values["diameter"]
                self.project.layout = tinjig.Layout.from_dict(dict(layout.to_dict(), outside_diameter=d,
                    pitch_x=d, pitch_y=d, stagger_x=0))
                self.changed()
                self.status.set(f"Flush spacing set to {d:g} mm on both axes.")
            except ValueError as exc:
                self.status.set(str(exc))

    def edit_layout(self):
        layout = self.project.layout
        fields = [("pitch_x", "Horizontal centre spacing (mm)", layout.pitch_x, "float"),
                  ("pitch_y", "Vertical centre spacing (mm)", layout.pitch_y, "float"),
                  ("group_dx", "Whole jig X offset (mm)", layout.group_dx, "float"),
                  ("group_dy", "Whole jig Y offset (mm)", layout.group_dy, "float"),
                  ("stagger_x", "Every second row X offset (mm)", layout.stagger_x, "float"),
                  ("zero", "Shared job zero", layout.zero, ["slot1", "centre"]),
                  ("flip_alternate_rows", "Turn pictures 180° in every second row", layout.flip_alternate_rows, "bool")]
        values = FormDialog(self, "Layout", fields, intro="Job zero stays at the saved reference. Measure centre to centre.").result
        if values:
            try:
                updated = tinjig.Layout.from_dict(dict(layout.to_dict(), **values))
                if any(s.done for s in layout.slots):
                    raise ValueError("Completed pockets lock the layout.")
                self.project.layout = updated
                self.changed()
            except ValueError as exc:
                self.status.set(str(exc))

    def edit_pocket(self):
        layout = self.project.layout
        slot = layout.slots[self.index]
        x,y = layout.centre(self.index)
        fields = [("enabled", "Include this pocket in the layout", slot.enabled, "bool"),
                  ("x","Pocket centre X from jig zero (mm)",x,"float"),("y","Pocket centre Y from jig zero (mm)",y,"float"),
                  ("image_dx", "Artwork offset X (mm)", slot.image_dx, "float"),
                  ("image_dy", "Artwork offset Y (mm)", slot.image_dy, "float"),
                  ("circle_border", "Circle inset per side (mm)", slot.circle_border, "str"),
                  ("angle","Picture clockwise (degrees)",90*layout.rotation(self.index),["0","90","180","270"])]
        values = FormDialog(self,"Edit pocket",fields,
            intro="Artwork offsets leave the lid centre fixed. A blank circle inset uses the guide saved with the job.").result
        if values:
            try:
                angle=int(values["angle"])
                if angle not in (0,90,180,270):
                    raise ValueError("Use 0, 90, 180 or 270 degrees.")
                if not all(math.isfinite(values[key]) for key in ("image_dx", "image_dy")):
                    raise ValueError("Enter finite artwork offsets.")
                border = values["circle_border"].strip()
                if border and (not math.isfinite(float(border)) or float(border) < 0):
                    raise ValueError("Enter a non-negative circle inset, or leave it blank.")
                layout.nudge([self.index],values["x"]-x,values["y"]-y)
                slot.image_dx, slot.image_dy = values["image_dx"], values["image_dy"]
                slot.circle_border = border
                slot.enabled = values["enabled"]
                slot.rot = (angle//90 - (layout.rotation(self.index)-slot.rot)) % 4
                self.changed()
            except ValueError as exc:
                self.status.set(str(exc))

    def add_path(self, path):
        try:
            slot = self.project.layout.slots[self.index]
            if slot.done or not slot.enabled:
                raise ValueError("Choose an enabled, unfinished pocket.")
            layer = jig_project.Layer.checked(path)
            items = self.project.layers.setdefault(self.index, [])
            if layer in items:
                raise ValueError("This layer is already assigned to this pocket.")
            items.append(layer)
            self.changed()
        except Exception as exc:
            self.status.set(f"Could not add the layer. {exc}")

    def add(self):
        path = filedialog.askopenfilename(parent=self, title="Assign a saved Studio job",
            initialdir=self.app._picker_folder("job"), filetypes=[("Studio picture job","*.lpsjob job.json")])
        if path:
            self.add_path(path)

    def add_current(self):
        try:
            folder = self.app.save_current_job(quiet=True) if self.app.picture is not None else None
        except OSError as exc:
            self.status.set(f"Could not save the current picture job. {exc}")
            return
        if folder:
            self.add_path(folder)
        else:
            self.status.set("Open a picture, choose its material and size, then check the job in Step 4.")

    def remove(self):
        selected = self.layers.curselection()
        if selected:
            self.project.layers[self.index].pop(selected[0])
            self.changed()

    def fill_empty(self):
        layers = self.project.layers.get(self.index)
        empty = [i for i in self.project.layout.queue() if not self.project.layers.get(i)]
        if not layers or not empty:
            self.status.set("Assign a layer to the selected pocket and leave at least one other pocket empty.")
            return
        if messagebox.askyesno("Copy pocket layers", f"Copy these {len(layers)} layer(s) into {len(empty)} empty pockets?", parent=self):
            for i in empty:
                self.project.layers[i] = layers.copy()
            self.changed()

    def changed(self):
        self.dirty = True
        self.refresh("Jig edited. Preview or frame this pocket to check the new placement.")

    def adjust_position(self, dx, dy):
        if self.adjust_mode.get() == "Nudge artwork":
            self.nudge_artwork(dx, dy)
            return
        if self.app._picture_job_in_use():
            self.status.set("Wait for the laser to finish moving.")
            return
        step = float(self.artwork_step.get())
        self.app.jog(dx * step, dy * step, move_picture=False)

    def update_adjustment_steps(self, _event=None):
        if self.adjust_mode.get() == "Jog laser head":
            self.step_picker.configure(values=("0.05", "0.1", "0.25", "0.5", "1", "5", "10", "25", "50"))
            self.artwork_step.set("5")
        else:
            self.step_picker.configure(values=("0.05", "0.1", "0.25", "0.5", "1"))
            self.artwork_step.set("0.25")

    def jig_ref(self):
        layout = self.project.layout
        return dict(file=str(self.file.resolve()) if self.file else None,
                    datum=[layout.zero, layout.rows, layout.cols, layout.pitch_x, layout.pitch_y, layout.stagger_x])

    def capture_centre(self):
        app = self.app
        if self.index == 0 and self.project.layout.zero == "slot1":
            self.status.set("Tin 1 is the shared reference. Use Set shared zero while the head is at its centre.")
            return
        if app._picture_job_in_use() or not app.can_keep_live_jig_zero(self.jig_ref()):
            self.status.set("Verify the shared zero and wait for the head to be idle at the selected tin’s centre.")
            return
        old_x, old_y = self.project.layout.centre(self.index)
        x, y = app.last_status.wpos[:2]
        try:
            self.project.layout.nudge([self.index], x - old_x, y - old_y)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.changed()
        self.status.set(f"Tin {self.index + 1} centre recorded at X {x:.2f}, Y {y:.2f} mm. Shared zero retained.")

    def set_shared_zero(self):
        if self.index != 0 and self.project.layout.zero == "slot1":
            self.status.set("Select tin 1 to set the shared zero. Use head as tin centre for the other tins.")
            return
        if self.open_selected(frame=True):
            self.app.set_origin()

    def go_to_zero(self):
        if self.app._picture_job_in_use() or not self.app.can_keep_live_jig_zero(self.jig_ref()):
            self.status.set("Verify the shared jig zero and wait for the laser to become idle.")
            return
        self.app.go_origin()

    def nudge_artwork(self, dx, dy):
        slot = self.project.layout.slots[self.index]
        if not self.project.layers.get(self.index) or not self.edit_allowed():
            self.status.set("Choose an unfinished, assigned pocket and wait for the laser to finish moving.")
            return
        step = float(self.artwork_step.get())
        slot.image_dx = round(slot.image_dx + dx * step, 6)
        slot.image_dy = round(slot.image_dy + dy * step, 6)
        self.changed()
        # Keep the artwork visible while the selected tin's new preview is checked.

    def frame_selected(self, mode="image"):
        app = self.app
        if not app.can_keep_live_jig_zero(self.jig_ref()):
            self.status.set("Set the shared zero or recover it in Studio. Wait for the laser to become idle.")
            return
        if not self.open_selected(frame=True):
            return
        app.run_perimeter(mode, parent=self, require_circle=(mode == "image"))
        if not app.perim_running:
            self.status.set('Frame not started. ' + self.frame_message())
            return
        pocket = self.index + 1
        key = app.check_key(mode)
        self.status.set(f"Framing pocket {pocket}.")
        def finish():
            if app.perim_running:
                self.after(100, finish)
            elif app.completed_checks.get(mode) == key:
                self.remember_frame(mode)
                self.status.set(f"Pocket {pocket} frame complete. Head is back at the shared zero.")
            else:
                self.status.set(f"Pocket {pocket} frame did not complete. " + self.frame_message())
        self.after(100, finish)

    def run_selected(self):
        selected = self.layers.curselection()
        app = self.app
        ref = (app.source_provenance or {}).get("jig_reference") or {}
        if app._picture_job_in_use() or not selected:
            self.status.set('Choose a tin and wait for the active operation to finish.')
            return
        if (self.dirty or self.file is None) and not self.save():
            return
        try:
            batch = self.ensure_batch()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.status.set(str(exc))
            return
        if (self.dirty or ref.get("file") != self.jig_ref()["file"]
                or ref.get("pocket") != self.index or ref.get("layer") != selected[0]
                or ref.get("key") != self.project.placement_key(self.index)
                or (ref.get('run_list') or {}).get('batch') != batch.batch):
            if not self.open_selected(frame=True):
                return
        if not app.ready_items()[4][0]:
            self.status.set("Frame the selected tin at its current placement before running it.")
            return
        app.start_engraving(parent=self)

    def frame_message(self):
        return str(self.app.perim_lbl.cget('text')) + ' ' + getattr(self.app, '_said', ('',))[0]

    def frame_identity(self):
        app = self.app
        st = app.last_status
        if not app.can_keep_live_jig_zero(self.jig_ref()) or app.connection_rebooted:
            return None
        return (self.project.placement_key(self.index), jig_project.command_digest(app.job),
                app.origin_count, id(app.worker), tuple(getattr(st, 'wco', None) or ()))

    def remember_frame(self, mode):
        ref = (self.app.source_provenance or {}).get('jig_reference') or {}
        # A click in another pocket during a check must not give that pocket credit.
        if ref.get('pocket') != self.index:
            return
        identity = self.frame_identity()
        if identity:
            self.frame_proofs[(self.index, ref.get('layer', 0), mode)] = identity

    def restore_frame(self, layer):
        identity = self.frame_identity()
        if identity:
            for mode in ('image', 'sticker'):
                if self.frame_proofs.get((self.index, layer, mode)) == identity:
                    self.app.completed_checks[mode] = self.app.check_key(mode)

    def open_selected(self, frame=False):
        selected = self.layers.curselection()
        if not selected:
            self.status.set("Choose a tin with an assigned layer.")
            return
        if self.app._picture_job_in_use():
            self.status.set("Finish the current Studio operation before opening another job.")
            return
        if (self.dirty or self.file is None) and not self.save():
            return
        try:
            batch = self.ensure_batch()
            row = batch.row_for(self.index, selected[0])
            if row is None:
                raise ValueError('This layer is not in the current batch. Review the run list.')
            folder = batch.prepare(row)
            if self.app.open_saved_job(folder):
                self.restore_frame(selected[0])
                self.app.goto(4 if frame else 3)
                if not frame:
                    self.app.root.lift()
                zero = "pocket 1's centre" if self.project.layout.zero == "slot1" else "the jig centre"
                self.app.say(f"Pocket {self.index+1} loaded. Use {zero} as shared jig zero. Verify travel before Start.", "ok")
                return True
        except Exception as exc:
            self.status.set(f"Could not prepare this pocket. {exc}")

    def select(self, i):
        selected = self.layers.curselection()
        if selected:
            for mode in ('image', 'sticker'):
                if (hasattr(self.app, 'completed_checks') and
                        self.app.completed_checks.get(mode) == self.app.check_key(mode)):
                    self.remember_frame(mode)
        self.index = i
        self.refresh("Choose a framing check or preview this pocket.")

    def refresh(self, message=None):
        self.cancel_check()
        self.carton_travel = None
        self.overview = {i: value for i, value in self.overview.items()
                         if i < len(self.project.layout.slots) and value[0] == self.project.placement_key(i)}
        self.checked = self.overview.get(self.index, (None, []))[1]
        self.layers.delete(0, "end")
        for n,layer in enumerate(self.project.layers.get(self.index, []), 1):
            self.layers.insert("end", f"{n}. {layer.name}")
        if self.layers.size():
            self.layers.select_set(0)
        x,y = self.project.layout.centre(self.index)
        layout = self.project.layout
        datum = "pocket 1" if layout.zero == "slot1" else "jig centre"
        state = "" if layout.slots[self.index].enabled else " (off)"
        slot = layout.slots[self.index]
        self.pocket_label.set(f"Pocket {self.index+1}{state} · X {x:g}, Y {y:g} mm from {datum} · picture {90*layout.rotation(self.index)}°"
                              f" · artwork offset {slot.image_dx:+g}, {slot.image_dy:+g} mm")
        if message:
            self.status.set(message)
        self.draw()
        if self._preview_after:
            self.after_cancel(self._preview_after)
        if self.project.layers:
            self._preview_after = self.after(160, self.check)

    def cancel_check(self):
        if self.check_stop is not None:
            self.check_stop.set()
            self.check_stop = None

    def check(self, whole=False):
        if self._preview_after:
            self.after_cancel(self._preview_after)
            self._preview_after = None
        self.cancel_check()
        stop = self.check_stop = threading.Event()
        events = queue.SimpleQueue()
        project, selected = copy.deepcopy(self.project), self.index
        self.carton_travel = None
        self.draw()
        self.status.set("Checking pocket placements and command travel offline…")
        def work():
            read = lru_cache(maxsize=4)(jig_project.Layer.read)
            bounds = [0., 0., 0., 0.]
            pockets = [i for i in project.layout.enabled() if project.layers.get(i)]
            pockets.sort(key=lambda i: i != selected)
            cached = dict(self.overview)
            warnings = set()
            try:
                if not pockets:
                    raise ValueError("Assign a job to at least one pocket first.")
                for i in pockets:
                    if stop.is_set():
                        return
                    key = project.placement_key(i)
                    plans = cached[i][1] if i in cached and cached[i][0] == key else project.check(i, read)
                    events.put(('pocket', i, key, plans))
                    for job, report, _ in plans:
                        t = report["travel"]
                        bounds = [min(bounds[0], t[0]), min(bounds[1], t[1]),
                                  max(bounds[2], t[2]), max(bounds[3], t[3])]
                        if project.neighbouring_pockets(i, job.piece["w"]):
                            warnings.add(i+1)
                events.put(('done', bounds, len(pockets), sorted(warnings)))
            except Exception as exc:
                events.put(('error', str(exc)))
        def finish():
            if stop.is_set():
                return
            try:
                event = events.get_nowait()
            except queue.Empty:
                self.after(80, finish)
                return
            if event[0] == 'pocket':
                _, i, key, plans = event
                if key == self.project.placement_key(i):
                    self.overview[i] = (key, plans)
                    if i == self.index:
                        self.checked = plans
                        self.display()
                    self.draw()
                self.after(1, finish)
                return
            self.check_stop = None
            if event[0] == 'error':
                self.status.set(f"Preview stopped. {event[1]}")
                return
            _, bounds, count, warnings = event
            if whole:
                self.carton_travel = bounds
                self.map_mode.set("Travel")
                a,b,d,e = bounds
                tx,ty=tinjig.CONTROLLER_TRAVEL
                fit = "Exceeds controller travel." if d-a>tx or e-b>ty else "Check available travel and cord slack from your physical zero."
                self.carton_summary = (f"{count} assigned pocket(s) checked. Full travel from jig zero: X {a:.2f} to {d:.2f}, "
                                f"Y {b:.2f} to {e:.2f} mm. {fit}" +
                                (f" Lid diameter exceeds pocket spacing at {len(warnings)} pocket(s)." if warnings else ""))
                self.status.set(self.carton_summary)
            else:
                self.display()
            self.draw()
        threading.Thread(target=work, daemon=True).start()
        self.after(80, finish)

    def display(self):
        selected = self.layers.curselection()
        if self.carton_travel and self.map_mode.get() == "Travel":
            self.status.set(self.carton_summary)
        elif self.checked and selected:
            job,report,_ = self.checked[selected[0]]
            self.width.set(f'{job.geom.art_w:.2f}')
            x0,y0,x1,y1=report["travel"]
            near=self.project.neighbouring_pockets(self.index, job.piece["w"])
            warning = (" This lid diameter overlaps pocket(s) "+", ".join(map(str,near))+" at the entered spacing." if near else "")
            self.status.set(f"{job.name} · {report['locations']:,} marked cells · {job.material.power/10:g}% · {job.material.feed:g} mm/min · "
                            f"{job.material.pitch:g} mm rows. Travel including jig zero: X {min(0,x0):.2f} to {max(0,x1):.2f}, "
                            f"Y {min(0,y0):.2f} to {max(0,y1):.2f} mm. Check cord reach on the bed.{warning}")
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        w,h=max(c.winfo_width(),10),max(c.winfo_height(),10)
        layout = self.project.layout
        centers = [layout.centre(i) for i in range(len(layout.slots))]
        r = (layout.outside_diameter or min(layout.pitch_x, layout.pitch_y)) / 2
        x0,y0 = min(0,min(x for x,y in centers)-r), min(0,min(y for x,y in centers)-r)
        x1,y1 = max(0,max(x for x,y in centers)+r), max(0,max(y for x,y in centers)+r)
        selected=self.layers.curselection()
        job,report,provenance = self.checked[selected[0]] if self.checked and selected else (None,None,None)
        boxes = [job.geom.piece_rect,report["travel"]] if job else []
        if self.carton_travel:
            boxes.append(self.carton_travel)
        for box in boxes:
            x0,y0,x1,y1=min(x0,box[0]),min(y0,box[1]),max(x1,box[2]),max(y1,box[3])
        scale=max(.01,min((w-32)/(x1-x0 or 1),(h-32)/(y1-y0 or 1)))
        def xy(x,y):
            return (w/2+(x-(x0+x1)/2)*scale,h/2-(y-(y0+y1)/2)*scale)
        for i,(x,y) in enumerate(centers):
            tag=f"pocket{i}"
            color="#f8bb54" if i==self.index else "#8da1ad" if layout.slots[i].enabled else "#46515b"
            c.create_oval(*xy(x-r,y+r),*xy(x+r,y-r),outline=color,fill="#293945",width=2,tags=tag)
            c.tag_bind(tag,"<Button-1>",lambda _,i=i:self.select(i))
        self.preview_images = []
        for i, (_, plans) in self.overview.items():
            if not plans:
                continue
            chosen = selected[0] if i == self.index and selected and selected[0] < len(plans) else 0
            shown = plans[chosen][0]
            g = shown.geom
            burn = simulate.laser_input(shown).convert('L')
            # Light marks on the dark board; untouched pixels expose the round stock below.
            alpha = burn.point(lambda v: 255-v)
            bitmap = Image.new('RGBA', burn.size, (238, 230, 211, 0))
            bitmap.putalpha(alpha)
            bitmap = bitmap.resize((max(1,round(g.art_w*scale)), max(1,round(g.art_h*scale))))
            photo = ImageTk.PhotoImage(bitmap, master=self)
            self.preview_images.append(photo)
            c.create_image(*xy(g.x0,g.yt), image=photo, anchor='nw', tags=f'pocket{i}')
        if self.carton_travel and self.map_mode.get() == "Travel":
            a,b,d,e=self.carton_travel
            c.create_rectangle(*xy(a,e),*xy(d,b),outline="#6fe0fb",dash=(4,2))
        elif job:
            mode = self.map_mode.get()
            if mode == "Travel":
                a,b,d,e=report["travel"]
                c.create_rectangle(*xy(min(0,a),max(0,e)),*xy(max(0,d),min(0,b)),outline="#6fe0fb",dash=(4,2))
            elif mode == 'Image circle':
                partner=next((peer for peer,_,_ in self.checked if peer is not job),None)
                paths,message=outlines.circular_image_guide(job,provenance["image_perimeter_border_mm"],partner)
                for path in paths:
                    c.create_line(*(v for pt in path for v in xy(*pt)),fill="#6fe0fb",width=2)
                if not paths:
                    self.status.set(message)
        for i, (x, y) in enumerate(centers):
            state = self._batch_states.get(i, '')
            c.create_text(*xy(x, y-r), text=f'Tin {i+1}' + (f' · {state}' if state else ''),
                          anchor='s', fill='#f8bb54' if i == self.index else '#ffffff', tags=f'pocket{i}')
        zx,zy=xy(0,0)
        c.create_line(zx-6,zy,zx+6,zy,fill="#ff8648")
        c.create_line(zx,zy-6,zx,zy+6,fill="#ff8648")
