"""The jig window's Resume tab: the ordinary resume steps for this jig's interrupted run, without a separate window."""
from pathlib import Path
from tkinter import ttk

from . import jobs
from .dialogs import RecoverySteps


def jig_file(folder):
    """The saved jig a run belongs to, or None."""
    doc = jobs.read_json(Path(folder) / "job.json", {}) or {}
    return (doc.get("jig_batch") or doc.get("jig_reference") or {}).get("file")


class ResumeSteps(RecoverySteps, ttk.Frame):
    def __init__(self, tab, folder, state):
        super().__init__(tab)
        self.tab = tab
        self.build(tab.app, folder, state)

    def lift(self, *_):
        self.tab.bring_up()

    def close(self):
        super().close()
        self.tab.closed()

    def resume(self):
        super().resume()
        if not self.winfo_exists():          # sent: back to the board, where its progress shows
            self.tab.jig.tabs.select(self.tab.jig.board)


class ResumeTab(ttk.Frame):
    def __init__(self, jig, master):
        super().__init__(master)
        self.jig, self.app = jig, jig.app
        self.steps = self.folder = None
        self.idle = ttk.Frame(self, padding=14)
        self.idle.pack(fill="both", expand=True)
        self.text = ttk.Label(self.idle, wraplength=800, justify="left")
        self.text.pack(anchor="w")
        self.button = ttk.Button(self.idle, text="Open the resume steps", command=self.open)

    def holds(self, folder):
        return bool(self.jig.file and jig_file(folder) == str(self.jig.file.resolve()))

    def last_run(self):
        """This jig's newest run that really started."""
        owned = self.app.owned_run_folder
        if owned and self.holds(owned):
            return Path(owned)
        for folder in jobs.latest_jobs(200):
            if (folder / "state.json").exists() and self.holds(folder):
                return folder

    def opened(self):
        """The tab was picked."""
        if self.steps is None:
            self.look()
            if self.folder:
                self.open()

    def look(self):
        from .run_history import interrupted
        self.folder = None
        self.button.pack_forget()
        if self.app._picture_job_in_use():
            self.text.configure(text="The laser is busy. If a run stops part way, its resume steps open here.")
            return
        run = self.last_run() if self.jig.file else None
        state = (jobs.read_json(run / "state.json", {}) or {}) if run else {}
        if interrupted(state):
            self.folder = run
            self.text.configure(text="This jig's last run stopped part way.")
            self.button.pack(anchor="w", pady=8)
        else:
            self.text.configure(text="Nothing to resume. " + ("This jig's last run finished." if state.get("phase") == "complete"
                                                              else "This jig has no interrupted run.")
                                     + " Older runs are in Studio's History.")

    def open(self):
        self.app.open_recovery(self.folder)

    def show(self, folder, state):
        self.idle.pack_forget()
        self.steps = ResumeSteps(self, folder, state)
        self.steps.pack(fill="both", expand=True)
        self.bring_up()
        return self.steps

    def bring_up(self):
        self.jig.tabs.select(self)
        self.jig.deiconify()
        self.jig.lift()

    def closed(self):
        self.steps = None
        self.idle.pack(fill="both", expand=True)
        self.look()

    def drop(self):
        """Another jig was opened, or the window is closing."""
        if self.steps is not None:
            self.steps.close()
