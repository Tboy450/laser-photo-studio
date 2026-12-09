"""Undo and redo for the main Studio window (Ctrl+Z, Ctrl+Y / Ctrl+Shift+Z).

History records the editable job only: turn and mirror, size and placement, piece, print settings and
picture adjustments. Undo and redo never talk to the laser, never move the head and never change job zero.
They stay off while a job or perimeter trace is running. After each undo or redo the job is rebuilt
and re-checked through ``changed()``, exactly like any other edit, so Run stays blocked until the
check passes again.
"""
import copy

from . import imaging, jobs

HISTORY_LIMIT = 50
COMMIT_DELAY_MS = 400      # one slider drag or a burst of typing becomes one step
LOOK_VARS = (("brightness", "v_bright"), ("contrast", "v_contrast"), ("gamma", "v_gamma"),
             ("sharpen", "v_sharpen"), ("autolevel", "v_auto"), ("negative", "v_neg"),
             ("black_point", "v_black"), ("white_point", "v_white"))
LABELS = (("rotate", "Turn"), ("mirror", "Mirror"), ("art_w", "Picture size"), ("fit", "Fit"),
          ("keep", "Keep proportions"), ("dx", "Move"), ("dy", "Move"), ("piece", "Piece size"),
          ("mat", "Print settings"), ("look", "Picture adjustments"), ("cuts", "Layer tone cuts"),
          ("border", "Image border"), ("grid", "Test grid"))


class HistoryMixin:
    def _history_init(self):
        self._undo, self._redo = [], []
        self._hist_state = self._hist_doc = self._hist_after = None
        self._hist_restoring = False
        self._hist_note = ""

    def _history_bind(self):
        self.root.bind("<Control-z>", self.undo)
        self.root.bind("<Control-Z>", self._ctrl_shift_z)      # Shift held (or Caps Lock)
        self.root.bind("<Control-y>", self.redo)
        self.root.bind("<Control-Y>", self.redo)

    def _ctrl_shift_z(self, event=None):
        return self.redo(event) if event is not None and event.state & 0x1 else self.undo(event)

    # ------------------------------------------------------------ recording
    def _history_doc(self):
        return id(self.picture_raw), str(self.picture_path)

    def _history_capture(self):
        return dict(rotate=self.rotate, mirror=self.mirror, art_w=self.art_w, dx=self.dx, dy=self.dy,
                    fit=self.fit_var.get(), keep=bool(self.proportions_var.get()),
                    piece=copy.deepcopy(self.piece), piece_key=self.piece_key, piece_user_set=self.piece_user_set,
                    mat=copy.deepcopy(self.mat), base_mat=self.base_mat,
                    snap=self._job_material_snapshot, snap_key=self._snapshot_preset_key,
                    look={k: getattr(self, a).get() for k, a in LOOK_VARS},
                    cuts=[v.get() for v in self.v_cut], border=self.image_border.get(),
                    grid=copy.deepcopy(self.grid_spec))

    @staticmethod
    def _history_label(before, after):
        seen = []
        for key, name in LABELS:
            if before.get(key) != after.get(key) and name not in seen:
                seen.append(name)
        return ", ".join(seen) or "Edit"

    def _history_reset(self):
        """Start a fresh history at the current state (new picture or job opened)."""
        if self._hist_after:
            self.root.after_cancel(self._hist_after)
            self._hist_after = None
        self._undo.clear()
        self._redo.clear()
        self._hist_doc = self._history_doc()
        self._hist_state = self._history_capture()
        self._history_buttons()

    def _history_touch(self):
        """Called from changed(): record this edit once the burst of changes settles."""
        if self._hist_restoring or self._closing:
            return
        if self._hist_after:
            self.root.after_cancel(self._hist_after)
        self._hist_after = self.root.after(COMMIT_DELAY_MS, self._history_commit)

    def _history_commit(self):
        self._hist_after = None
        if self._closing:
            return
        if self._hist_state is None or self._history_doc() != self._hist_doc:
            self._history_reset()        # a different picture or job: undo never crosses into it
            return
        snap = self._history_capture()
        if snap == self._hist_state:
            return
        self._undo.append((self._hist_state, self._history_label(self._hist_state, snap)))
        del self._undo[:-HISTORY_LIMIT]
        self._redo.clear()
        self._hist_state = snap
        self._history_buttons()

    # ------------------------------------------------------------ undo / redo
    def _history_blocked(self):
        return bool(jobs.active_runner() or getattr(self, "perim_running", False))

    def undo(self, event=None):
        return self._history_step(self._undo, self._redo, "Undid", "undo")

    def redo(self, event=None):
        return self._history_step(self._redo, self._undo, "Redid", "redo")

    def _history_step(self, source, target, verb, word):
        if self._history_blocked():
            self.say(f"Can't {word} while the laser is running. Stop or finish the job first.", "warn")
            return "break"
        if self._hist_after:             # a pending edit becomes its own step before stepping back
            self.root.after_cancel(self._hist_after)
            self._history_commit()
        if not source:
            self.say(f"Nothing to {word}.", "info")
            return "break"
        state, label = source.pop()
        target.append((self._hist_state, label))
        self._hist_state = state
        self._history_apply(state)
        self._history_buttons()
        self._hist_note = f"{verb}: {label}. "
        self.say(f"{verb}: {label}. The job is rebuilding and will be checked again before it can run.", "ok")
        return "break"

    def _history_apply(self, s):
        self._hist_restoring = True
        try:
            old, self._loading = self._loading, True
            try:
                self.rotate, self.mirror = s["rotate"], s["mirror"]
                self.art_w, self.dx, self.dy = s["art_w"], s["dx"], s["dy"]
                self.fit_var.set(s["fit"])
                self.proportions_var.set(s["keep"])
                self.piece = copy.deepcopy(s["piece"])
                self.piece_key, self.piece_user_set = s["piece_key"], s["piece_user_set"]
                self.mat, self.base_mat = copy.deepcopy(s["mat"]), s["base_mat"]
                self._job_material_snapshot, self._snapshot_preset_key = s["snap"], s["snap_key"]
                for key, attr in LOOK_VARS:
                    getattr(self, attr).set(s["look"][key])
                for var, value in zip(self.v_cut, s["cuts"]):
                    var.set(value)
                self.image_border.set(s["border"])
                self.grid_spec = copy.deepcopy(s["grid"])
                if self.picture_raw is not None:
                    self.picture = imaging.orient(self.picture_raw, self.rotate, self.mirror)
                    w, h = self.picture.size
                    self.pic_info.configure(
                        text=f"{self.picture_path.name}  -  {w} x {h} pixels"
                             f"{'  (turned)' if self.rotate else ''}{'  (mirrored)' if self.mirror else ''}")
            finally:
                self._loading = old
            self._show_material()
            self.sync_place_fields()
            self.show_saved_size()
            self.changed()
        finally:
            self._hist_restoring = False

    def _history_buttons(self):
        for button, stack in ((getattr(self, "undo_btn", None), self._undo),
                              (getattr(self, "redo_btn", None), self._redo)):
            if button is not None:
                button.state(["!disabled"] if stack else ["disabled"])
