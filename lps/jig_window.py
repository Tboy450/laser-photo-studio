"""One board for tin artwork, alignment and the ordinary checked Studio runner."""
import copy
import math
import queue
import threading
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import jig_project, jobs, outlines, simulate, tinjig
from .camera_tab import CameraTab
from .jig_runlist import RunList
from .dialogs import FormDialog, StartDialog
from .resume_tab import ResumeTab
from .ui_common import paint


class JigWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Flush tin jig · Laser Photo Studio")
        self.geometry("880x690")
        paint(self, background="bg")
        self.project = jig_project.Project(tinjig.flush_layout())
        self.index = 0
        self.file = None
        self.dirty = False
        self.checked = []
        self.overview = {}
        self.pending_preview = {}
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
        self.map_mode = tk.StringVar(value="Image circle")
        self._words, self._noun = [], None
        # The run's progress, its Stop buttons and the message line stay in view under every tab.
        foot = ttk.Frame(self, padding=(12, 0, 12, 4))
        foot.pack(side='bottom', fill='x')
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True, padx=6, pady=(6, 2))
        self.board, self.setup_page = ttk.Frame(self.tabs), ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.board, text='Tin jig')
        self.camera = CameraTab(self, self.tabs)
        self.tabs.add(self.camera, text='Camera check')
        self.tabs.add(self.setup_page, text='Jig settings')
        self.resume_tab = ResumeTab(self, self.tabs)
        self.tabs.add(self.resume_tab, text='Resume')
        self.tabs.bind('<<NotebookTabChanged>>', self.tab_changed)
        self.word(ttk.Label(self.board, wraplength=820), "Align each {t} → check its {c} → Run jig prints the whole layout as one raster.  Jig settings → centre {T} 1 once.").pack(fill='x', padx=8, pady=5)
        ttk.Label(self.setup_page, textvariable=self.pocket_label, wraplength=820).pack(anchor='w')
        setup_tabs = ttk.Notebook(self.setup_page)
        setup_tabs.pack(fill='both', expand=True, pady=(6, 0))
        laser_setup, layout_setup, layer_setup = (ttk.Frame(setup_tabs, padding=8) for _ in range(3))
        for page, name in ((laser_setup, 'Laser and zero'), (layout_setup, 'Layout and files'), (layer_setup, 'Layers')):
            setup_tabs.add(page, text=name)
        bar = ttk.Frame(layout_setup, padding=5)
        bar.pack(fill="x")
        for name, action in (("New layout…", self.new), ("Open jig…", self.open), ("Save jig", self.save),
                             ("Save as…", lambda: self.save(True)), ("Flush spacing…", self.flush_spacing),
                             ("Layout…", self.edit_layout)):
            ttk.Button(bar, text=name, command=action).pack(side="left", padx=2)
        self.canvas = tk.Canvas(self.board, background="#20262b", height=210, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=6)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        footer = ttk.Frame(self.board, padding=6)
        footer.pack(fill="x")
        header = ttk.Frame(footer)
        header.pack(fill="x")
        ttk.Label(header, textvariable=self.pocket_label).pack(side="left")
        self.word(ttk.Button(layout_setup, command=self.edit_pocket), "Edit selected {t}…").pack(anchor='w')
        self.layers = tk.Listbox(footer, height=1, exportselection=False)
        self.layers.pack(fill="x", pady=3)
        self.layers.bind("<<ListboxSelect>>", lambda _: self.display())
        art = ttk.Frame(footer)
        art.pack(fill='x', pady=3)
        ttk.Button(art, text='Choose logo…', command=self.choose_logo).pack(side='left')
        ttk.Button(layer_setup, text='Open shared logo folder', command=self.open_logo_folder).pack(anchor='w', pady=4)
        ttk.Label(art, text='Image width').pack(side='left', padx=(10, 3))
        self.width = tk.StringVar()
        ttk.Entry(art, textvariable=self.width, width=7).pack(side='left')
        ttk.Label(art, text='mm').pack(side='left', padx=3)
        ttk.Button(art, text='Resize', command=self.resize_artwork).pack(side='left')
        self.word(ttk.Button(art, command=self.next_tin), 'Next {t} →').pack(side='right')
        row = ttk.Frame(layer_setup)
        row.pack(fill="x")
        for name, action in (("Add job…", self.add), ("Use current checked job", self.add_current),
                             ("Remove layer", self.remove)):
            ttk.Button(row, text=name, command=action).pack(side="left", padx=1)
        carton = ttk.Frame(layer_setup)
        carton.pack(fill="x", pady=2)
        ttk.Button(carton, text="Copy layers to empty pockets", command=self.fill_empty).pack(side="left")
        ttk.Button(carton, text="Preview travel", command=lambda: self.check(whole=True)).pack(side="left", padx=2)
        ttk.Button(carton, text="Run list…", command=self.open_run_list).pack(side="left", padx=2)
        ttk.Button(carton, text="Open selected layer in Check", command=self.open_selected).pack(side="right")
        alignment = ttk.Frame(footer)
        alignment.pack(fill="x", pady=2)
        ttk.Label(alignment, text='Move print').pack(side='left', padx=(0, 4))
        self.artwork_step = tk.StringVar(value="0.25")
        self.step_picker = ttk.Combobox(alignment, textvariable=self.artwork_step, state="readonly", width=5,
                                       values=("0.05", "0.1", "0.25", "0.5", "1"))
        self.step_picker.pack(side="left")
        ttk.Label(alignment, text="mm").pack(side="left", padx=2)
        for label, dx, dy in (("←", -1, 0), ("→", 1, 0), ("↑", 0, 1), ("↓", 0, -1)):
            ttk.Button(alignment, text=label, width=3,
                       command=lambda dx=dx, dy=dy: self.nudge_artwork(dx, dy)).pack(side="left")
        self.word(ttk.Label(laser_setup), 'Connect in Studio, centre {T} 1, then set shared zero once.\n'
                  'These arrows move the laser head; the main board arrows move the print.').pack(anchor='w')
        ttk.Button(laser_setup, text='Connection…', command=self.show_connection).pack(anchor='w', pady=4)
        head = ttk.Frame(laser_setup)
        head.pack(fill='x', pady=4)
        self.head_step = tk.StringVar(value='5')
        ttk.Label(head, text='Move laser head').pack(side='left')
        ttk.Combobox(head, textvariable=self.head_step, state='readonly', width=5,
                     values=('0.05', '0.1', '0.25', '0.5', '1', '5', '10', '25', '50')).pack(side='left')
        ttk.Label(head, text='mm').pack(side='left')
        for label, dx, dy in (("←", -1, 0), ("→", 1, 0), ("↑", 0, 1), ("↓", 0, -1)):
            ttk.Button(head, text=label, width=3, command=lambda dx=dx, dy=dy: self.jog_head(dx, dy)).pack(side='left')
        self.dot_button = ttk.Button(laser_setup, text="Position dot (1%)", command=lambda: self.app.toggle_dot())
        self.dot_button.pack(anchor='w', pady=4)
        self.word(ttk.Button(laser_setup, command=self.set_shared_zero), "Set shared zero at {T} 1…").pack(anchor='w')
        ttk.Button(laser_setup, text="Go to shared zero", command=self.go_to_zero).pack(anchor='w')
        self.word(ttk.Button(laser_setup, command=self.capture_centre), "Use head as selected {t} centre").pack(anchor='w')
        actions = ttk.Frame(footer)
        actions.pack(fill="x", pady=2)
        self.frame_kind = tk.StringVar(value='Artwork circle (1%)')
        self.frame_picker = ttk.Combobox(actions, textvariable=self.frame_kind, state='readonly', width=15,
                                         values=('Artwork circle (1%)', 'Tin circle (1%)'))
        self.frame_picker.pack(side='left')
        self.frame_button = ttk.Button(actions, text="Check perimeter…", command=self.check_perimeter)
        self.frame_button.pack(side="left", padx=4)
        self.stop_frame_button = ttk.Button(actions, text="Stop check", command=lambda: self.app.stop_perimeter())
        self.run_jig_button = self.word(ttk.Button(actions, command=self.run_jig), "Run jig — all {t}s…")
        self.run_jig_button.pack(side="right")
        self.word(ttk.Button(layer_setup, command=self.run_selected), "Run selected {t} only…").pack(anchor='w', pady=4)
        run = ttk.Frame(foot)
        self.run_controls = run
        self.run_buttons = {}
        for title, command in (('Pause', 'pause'), ('Resume', 'resume'), ('Stop after row', 'stop'), ('Emergency stop', 'estop')):
            button = ttk.Button(run, text=title, command=lambda cmd=command: self.control_run(cmd))
            button.pack(side='left', padx=2)
            self.run_buttons[command] = button
        self.run_progress = ttk.Progressbar(foot, maximum=100)
        self.run_progress.pack(fill='x')
        self.run_text = tk.StringVar(value='No jig run in progress.')
        ttk.Label(foot, textvariable=self.run_text, wraplength=820).pack(anchor='w')
        ttk.Label(foot, textvariable=self.status, wraplength=720, justify="left").pack(anchor="w", pady=4)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.monitor_run()

    @property
    def t(self):
        return self.project.layout.noun.lower()

    def word(self, widget, text):
        """Wording that follows the open jig: round tins or cards."""
        self._words.append((widget, text))
        return widget

    def apply_words(self):
        noun = self.project.layout.noun
        if noun == self._noun:
            return
        self._noun, card = noun, noun == 'Card'
        for widget, text in self._words:
            widget.configure(text=text.format(T=noun, t=noun.lower(), c='outline' if card else 'circles'))
        self.tabs.tab(self.board, text=f'{noun} jig')
        kinds = ('Card outline (1%)', 'Artwork box (1%)', 'Card dots (1%)') if card else ('Artwork circle (1%)', 'Tin circle (1%)')
        self.frame_picker.configure(values=kinds)
        self.frame_kind.set(kinds[0])
        self.map_mode.set('Card outline' if card else 'Image circle')

    def tab_changed(self, _=None):
        if self.tabs.select() == str(self.resume_tab):
            self.resume_tab.opened()

    def show_connection(self):
        self.app.goto(4)
        self.app.root.lift()

    def jog_head(self, dx, dy):
        if self.app._picture_job_in_use():
            self.status.set('Wait for the current movement to finish.')
            return
        step = float(self.head_step.get())
        self.app.jog(dx * step, dy * step, move_picture=False)

    def check_perimeter(self):
        if self.project.layout.card:
            kind = self.frame_kind.get()
            self.frame_selected('image' if kind.startswith('Artwork') else 'card_dots' if kind.startswith('Card dots') else 'card_outline')
            return
        self.frame_selected('tin_circle' if self.frame_kind.get().startswith('Tin') else 'art_circle')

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

    def edit_allowed(self, index=None):
        index = self.index if index is None else index
        slot = self.project.layout.slots[index]
        if self.app._picture_job_in_use() or slot.done or not slot.enabled:
            self.status.set(f'Choose an unfinished {self.t} and wait for the active operation to finish.')
            return False
        if self.batch:
            records = self.batch.records()
            if any(self.batch.entries[i].pocket == index for i in records):
                self.status.set(f'This {self.t} has a recorded run. Keep its setup for recovery; use New batch for fresh {self.t}s.')
                return False
        return True

    def replace_logo(self, path):
        selected = self.layers.curselection()
        if not selected or not self.edit_allowed():
            return False
        if len(self.project.layers.get(self.index, [])) > 1:
            self.status.set(f'This {self.t} has registered layers. Replace the matched set using Jig settings → Layers.')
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
            self.pending_preview.pop(self.index, None)
            self.changed()
            self.status.set(f'Logo changed. The print recipe, {self.t} and shared zero are retained. Review and frame this {self.t}.')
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
            self.pending_preview.pop(self.index, None)
            self.changed()
            self.status.set(f'Image resized proportionally, including its padding. {self.t.capitalize()} and zero retained. Frame the new size.')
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
                    raise ValueError(f'The batch layout changed. Review its run list before starting another {self.t}.')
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
        self.status.set(f'All {self.t}s in this batch are finished. Choose New batch for fresh {self.t}s.')

    def control_run(self, command):
        folder = getattr(self.app, 'active_folder', None)
        doc = (jobs.read_json(Path(folder) / 'job.json', {}) or {}) if folder else {}
        ref = doc.get('jig_reference') or doc.get('jig_batch')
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
        identity = (folder, state.get('phase'), state.get('pass_index'), tuple(state.get('completed', [])))
        if identity != self._last_run_identity:
            self._last_run_identity = identity
            doc = jobs.read_json(Path(folder) / 'job.json', {}) if folder else {}
            self._run_ref = (doc or {}).get('jig_reference') or (doc or {}).get('jig_batch') or {}
            if self.batch:
                records = self.batch.records()
                self._batch_states = {row.pocket: self.batch.status(i, self.project, records)
                                      for i, row in enumerate(self.batch.entries)}
                self.draw()
        mine = bool(self.file and getattr(self, '_run_ref', {}).get('file') == str(self.file.resolve()))
        phase = state.get('phase') if mine else None
        owned = mine and folder == getattr(app, 'owned_run_folder', None)
        allowed = {'pause': phase == 'running', 'resume': phase == 'paused' or phase in ('stopped', 'dropout', 'fault') and bool(state.get('resume')),
                   'stop': phase in ('running', 'paused', 'waiting_photo'),
                   'estop': phase in ('running', 'paused', 'waiting_photo', 'connecting')}
        for cmd, button in self.run_buttons.items():
            button.state(['!disabled'] if owned and allowed[cmd] else ['disabled'])
        if owned and any(allowed.values()):
            if not self.run_controls.winfo_manager():
                self.run_controls.pack(fill='x', pady=3, before=self.run_progress)
        else:
            self.run_controls.pack_forget()
        if getattr(app, 'perim_running', False):
            self.stop_frame_button.pack(side='left')
        else:
            self.stop_frame_button.pack_forget()
        self.run_progress.configure(value=100 * state.get('progress', 0) if mine else 0)
        self.dot_button.configure(text='Dot OFF' if getattr(app, 'dot_on', False) else 'Position dot (1%)')
        if mine:
            label = (state.get('pass_title', 'Whole jig') if 'entries' in self._run_ref
                     else f"{self.project.layout.noun} {self._run_ref['pocket']+1}")
            self.run_text.set(f"{label} · {phase} · {state.get('progress', 0)*100:.0f}% sent. "
                              + state.get('message', ''))
        else:
            self.run_text.set(f'Align and check each {self.t}, then Run jig scans the whole layout as one raster.')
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
            self.camera.close()
            self.resume_tab.drop()
            for timer in (self._preview_after, self._monitor_after):
                if timer:
                    self.after_cancel(timer)
            self.destroy()

    def may_replace(self):
        if self.camera.phase:
            self.status.set('Wait for the camera check to finish, or stop it first.')
            return False
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel(f"{self.project.layout.noun} jig", "Save your jig changes?", parent=self)
        return answer is False or (answer is True and self.save())

    def save(self, choose=False):
        path = self.file if not choose else None
        path = path or filedialog.asksaveasfilename(parent=self, title=f"Save {self.t} jig", defaultextension=".lpsjig",
                                                    filetypes=[("Studio jig", "*.lpsjig")])
        if not path:
            return False
        try:
            self.project.save(path)
        except OSError as exc:
            self.status.set(str(exc))
            return False
        self.file, self.dirty = Path(path), False
        self.title(f"{self.project.layout.noun} jig · {self.file.name}")
        self.status.set(f"Saved {self.file}")
        return True

    def open(self, path=None):
        path = path or filedialog.askopenfilename(parent=self, title="Open jig",
                                                 filetypes=[("Studio jig", "*.lpsjig")])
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
            self.pending_preview.clear()
            self.frame_proofs.clear()
            self.camera.reset()
            self.resume_tab.drop()
            self.tabs.select(self.board)
            self.title(f"{self.project.layout.noun} jig · {self.file.name}")
            self.refresh(f"Select a {self.t}, then frame it or preview the job.")

    def new(self):
        picker = tk.Toplevel(self)
        picker.title("New tin layout")
        selected = tk.StringVar(picker, value=self.project.layout.name if self.project.layout.name in tinjig.PRESETS else "6 (3 x 2)")
        ttk.Combobox(picker, values=list(tinjig.PRESETS), textvariable=selected, state="readonly", width=36).pack(padx=10,pady=8)
        def create():
            name = selected.get()
            picker.destroy()
            if self.may_replace():
                diameter = 52.3875 if self.project.layout.card else self.project.layout.outside_diameter or self.project.layout.pitch_x
                self.project = jig_project.Project(tinjig.flush_layout(name, diameter))
                self.batch = None
                self.overview.clear()
                self.pending_preview.clear()
                self.frame_proofs.clear()
                self.camera.reset()
                self.resume_tab.drop()
                self.tabs.select(self.board)
                self.file, self.index, self.dirty = None, 0, True
                self.title("Tin jig · New layout")
                self.refresh(f"Flush rows. Tin outside diameter and both centre spacings are {diameter:g} mm.")
        ttk.Button(picker, text="Create layout", command=create).pack(pady=6)
        picker.transient(self)
        picker.grab_set()

    def flush_spacing(self):
        layout = self.project.layout
        if layout.card:
            self.status.set('Flush spacing is for round tins. Use Layout… for card spacing.')
            return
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
                  ("image_dx", "Print alignment X (mm)", slot.image_dx, "float"),
                  ("image_dy", "Print alignment Y (mm)", slot.image_dy, "float"),
                  ("circle_border", "Circle inset per side (mm)", slot.circle_border, "str"),
                  ("angle","Picture clockwise (degrees)",90*layout.rotation(self.index),["0","90","180","270"])]
        intro = "Artwork offsets leave the lid centre fixed. A blank circle inset uses the guide saved with the job."
        if layout.card:
            fields = [f for f in fields if f[0] != "circle_border"]
            fields.append(("tilt", "Card turn, counter-clockwise (degrees)", slot.tilt, "float"))
            intro = "The card outline follows the print alignment. Changing the card turn turns the artwork with it."
        values = FormDialog(self,"Edit pocket",fields, intro=intro).result
        if values:
            try:
                angle=int(values["angle"])
                if angle not in (0,90,180,270):
                    raise ValueError("Use 0, 90, 180 or 270 degrees.")
                if not all(math.isfinite(values[key]) for key in ("image_dx", "image_dy")):
                    raise ValueError("Enter finite artwork offsets.")
                border = values.get("circle_border", "").strip()
                if border and (not math.isfinite(float(border)) or float(border) < 0):
                    raise ValueError("Enter a non-negative circle inset, or leave it blank.")
                turn = values.get("tilt", slot.tilt)
                if not math.isfinite(turn) or abs(turn) > 15 or abs(slot.image_turn + turn - slot.tilt) > 15:
                    raise ValueError("Enter a card turn between -15 and 15 degrees.")
                layout.nudge([self.index],values["x"]-x,values["y"]-y)
                slot.image_turn, slot.tilt = round(slot.image_turn + turn - slot.tilt, 3), turn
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
            layer = jig_project.Layer.checked(path, card=bool(self.project.layout.card))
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

    def jig_ref(self):
        layout = self.project.layout
        return dict(file=str(self.file.resolve()) if self.file else None,
                    datum=[layout.zero, layout.rows, layout.cols, layout.pitch_x, layout.pitch_y, layout.stagger_x])

    def capture_centre(self):
        app = self.app
        if self.index == 0 and self.project.layout.zero == "slot1":
            self.status.set(f"{self.project.layout.noun} 1 is the shared reference. Use Set shared zero while the head is at its centre.")
            return
        if app._picture_job_in_use() or not app.can_keep_live_jig_zero(self.jig_ref()):
            self.status.set(f"Verify the shared zero and wait for the head to be idle at the selected {self.t}’s centre.")
            return
        old_x, old_y = self.project.layout.centre(self.index)
        x, y = app.last_status.wpos[:2]
        try:
            self.project.layout.nudge([self.index], x - old_x, y - old_y)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        # Capturing an absolute centre replaces the earlier alignment estimate;
        # adding it to that estimate would move the same print twice.
        slot = self.project.layout.slots[self.index]
        slot.image_dx = slot.image_dy = 0.
        self.pending_preview.pop(self.index, None)
        self.changed()
        self.status.set(f"{self.project.layout.noun} {self.index + 1} centre recorded at X {x:.2f}, Y {y:.2f} mm. Shared zero retained.")

    def set_shared_zero(self):
        if self.index != 0 and self.project.layout.zero == "slot1":
            self.status.set(f"Select {self.t} 1 to set the shared zero. Use head as {self.t} centre for the other {self.t}s.")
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
        previous = self.overview.get(self.index, (None, self.pending_preview.get(self.index, [])))[1]
        preview = []
        for job, report, provenance in previous:
            shown = copy.copy(job)
            shown.geom = replace(job.geom, x0=job.geom.x0 + dx * step, yt=job.geom.yt + dy * step)
            preview.append((shown, report, provenance))
        if preview:
            self.pending_preview[self.index] = preview
        slot.image_dx = round(slot.image_dx + dx * step, 6)
        slot.image_dy = round(slot.image_dy + dy * step, 6)
        self.changed()
        # pending_preview is display-only; it never grants a frame/run check.

    def frame_selected(self, mode="art_circle"):
        app = self.app
        self.map_mode.set('Card outline' if mode == 'card_outline' else 'Card dots' if mode == 'card_dots' else 'Artwork box' if mode == 'image' else 'Tin circle' if mode == 'tin_circle' else 'Image circle' if mode == 'art_circle' else 'Burn map')
        if not app.can_keep_live_jig_zero(self.jig_ref()):
            self.status.set("Set the shared zero or recover it in Studio. Wait for the laser to become idle.")
            return
        if not self.open_selected(frame=True):
            return
        app.run_perimeter(mode, parent=self)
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

    def run_jig(self):
        """One reviewed send; no UI timer starts the next tin after a fault."""
        from . import jig_batch
        app = self.app
        if app._picture_job_in_use():
            self.status.set('Wait for the active operation to finish.')
            return
        if (self.dirty or self.file is None) and not self.save():
            return
        try:
            current = (app.source_provenance or {}).get('jig_reference') or {}
            # Save As can change a filename without moving the shared datum.
            if (not app.can_keep_live_jig_zero(current) or current.get('datum') != self.jig_ref()['datum']
                    or app.connection_rebooted):
                raise ValueError(f'Connect and verify the shared {self.project.layout.noun} 1 zero before starting the jig.')
            if math.hypot(*app.last_status.wpos[:2]) > .05:
                raise ValueError('Return to the shared zero before starting. The zero has not been changed.')
            context = (app.origin_count, id(app.worker), tuple(app.last_status.wco or ()))
            batch = self.ensure_batch()
            self.status.set(f'Preparing all {self.t}s from their saved aligned commands…')
            self.update_idletasks()
            folder = jig_batch.prepare(batch)
            doc = jobs.read_json(folder / 'job.json')
            answer = StartDialog(self, jig_batch.review(doc), False, False).result
            if not answer:
                self.status.set('Jig start cancelled. Alignment retained.')
                return
            jig_batch.validate(folder, self)
            now = (app.origin_count, id(app.worker), tuple(app.last_status.wco or ()))
            if (context != now or app._picture_job_in_use() or not app.can_keep_live_jig_zero(current)
                    or math.hypot(*app.last_status.wpos[:2]) > .05):
                raise ValueError('The connection or shared zero changed during review. Check it before starting.')
            app.launch(folder, dict(start_pass=0, start_index=0, lead=[], expected_start=[0.,0.],
                                   pause_between=False, park=[0.,0.], completed=[]), fresh_context=True)
            self.status.set(f'Whole jig sent to the normal runner. Pause and Stop apply to all remaining {self.t}s.'
                            if app.active_folder == folder else 'Jig did not start. Review the Studio message.')
        except Exception as exc:
            self.status.set(f'Jig not started. {exc}')

    def run_selected(self):
        selected = self.layers.curselection()
        app = self.app
        ref = (app.source_provenance or {}).get("jig_reference") or {}
        if app._picture_job_in_use() or not selected:
            self.status.set(f'Choose a {self.t} and wait for the active operation to finish.')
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
            self.status.set(f"Frame the selected {self.t} at its current placement before running it.")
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
            for mode in ('image', 'sticker', 'art_circle', 'tin_circle', 'card_outline', 'card_dots'):
                if self.frame_proofs.get((self.index, layer, mode)) == identity:
                    self.app.completed_checks[mode] = self.app.check_key(mode)

    def open_selected(self, frame=False):
        selected = self.layers.curselection()
        if not selected:
            self.status.set(f"Choose a {self.t} with an assigned layer.")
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
            for mode in ('image', 'sticker', 'art_circle', 'tin_circle', 'card_outline', 'card_dots'):
                if (hasattr(self.app, 'completed_checks') and
                        self.app.completed_checks.get(mode) == self.app.check_key(mode)):
                    self.remember_frame(mode)
        self.index = i
        self.refresh("Choose a framing check or preview this pocket.")

    def refresh(self, message=None):
        self.apply_words()
        self.cancel_check()
        self.carton_travel = None
        self.overview = {i: value for i, value in self.overview.items()
                         if i < len(self.project.layout.slots) and value[0] == self.project.placement_key(i)}
        self.checked = self.overview.get(self.index, (None, []))[1]
        self.layers.delete(0, "end")
        for n,layer in enumerate(self.project.layers.get(self.index, []), 1):
            self.layers.insert("end", f"{n}. {layer.name}")
        self.layers.configure(height=max(1, min(3, self.layers.size())))
        if self.layers.size():
            self.layers.select_set(0)
        x,y = self.project.layout.centre(self.index)
        layout = self.project.layout
        datum = "pocket 1" if layout.zero == "slot1" else "jig centre"
        state = "" if layout.slots[self.index].enabled else " (off)"
        slot = layout.slots[self.index]
        self.pocket_label.set(f"Pocket {self.index+1}{state} · X {x:g}, Y {y:g} mm from {datum} · picture {90*layout.rotation(self.index)}°"
                              f" · print alignment {slot.image_dx:+g}, {slot.image_dy:+g} mm"
                              + (f" · card turned {slot.tilt:+g}°" if layout.card and slot.tilt else ""))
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
                    self.pending_preview.pop(i, None)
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
                                (f" {'Card size' if self.project.layout.card else 'Lid diameter'} exceeds pocket spacing at {len(warnings)} pocket(s)." if warnings else ""))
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
            warning = ((" This card overlaps pocket(s) " if self.project.layout.card else " This lid diameter overlaps pocket(s) ")+", ".join(map(str,near))+" at the entered spacing." if near else "")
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
        rx, ry = (layout.card[0] / 2, layout.card[1] / 2) if layout.card else (r, r)
        x0,y0 = min(0,min(x for x,y in centers)-rx), min(0,min(y for x,y in centers)-ry)
        x1,y1 = max(0,max(x for x,y in centers)+rx), max(0,max(y for x,y in centers)+ry)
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
            if layout.card:
                c.create_polygon(*(v for pt in layout.card_path(i) for v in xy(*pt)),outline=color,fill="#293945",width=2,tags=tag)
            else:
                c.create_oval(*xy(x-r,y+r),*xy(x+r,y-r),outline=color,fill="#293945",width=2,tags=tag)
            c.tag_bind(tag,"<Button-1>",lambda _,i=i:self.select(i))
        self.preview_images = []
        visible = dict(self.pending_preview)
        visible.update({i: plans for i, (_, plans) in self.overview.items()})
        for i, plans in visible.items():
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
            elif mode == 'Card outline' and layout.card:
                c.create_line(*(v for pt in layout.card_path(self.index) for v in xy(*pt)),fill="#6fe0fb",width=2)
            elif mode == 'Card dots' and layout.card:
                for x, y in layout.card_dots(self.index):
                    c.create_oval(*xy(x-1.2,y+1.2),*xy(x+1.2,y-1.2),outline="#6fe0fb",width=2)
            elif mode == 'Artwork box' and layout.card:
                a,b,d,e = job.burn_bbox()
                c.create_rectangle(*xy(a,e),*xy(d,b),outline="#6fe0fb",width=2)
            elif mode in ('Image circle', 'Tin circle'):
                partner=next((peer for peer,_,_ in self.checked if peer is not job),None)
                if mode == 'Tin circle':
                    paths = outlines.circle_path(*layout.centre(self.index), r)
                    message = 'Saved tin outside diameter and centre.'
                else:
                    paths,message=outlines.jig_artwork_circle(job,provenance["image_perimeter_border_mm"],partner)
                for path in paths:
                    c.create_line(*(v for pt in path for v in xy(*pt)),fill="#6fe0fb",width=2)
                if not paths:
                    self.status.set(message)
        for i, (x, y) in enumerate(centers):
            state = self._batch_states.get(i, '')
            spot, anchor = xy(x, y-ry), 's'
            if layout.card and layout.slots[i].col in (0, layout.cols-1):  # beside the card, clear of its artwork
                left = layout.slots[i].col == 0
                sx, sy = xy(x + (-rx if left else rx), y)
                spot, anchor = (sx - 8 if left else sx + 8, sy), 'e' if left else 'w'
            c.create_text(*spot, text=f'{layout.noun} {i+1}' + (f' · {state}' if state else ''),
                          anchor=anchor, fill='#f8bb54' if i == self.index else '#ffffff', tags=f'pocket{i}')
        zx,zy=xy(0,0)
        c.create_line(zx-6,zy,zx+6,zy,fill="#ff8648")
        c.create_line(zx,zy-6,zx,zy+6,fill="#ff8648")
