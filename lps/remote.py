"""Background control: lets Claude (or a script on this PC) press a few safe buttons without the mouse.

A request is one small file in DATA_DIR/Remote, named <Studio's process id>-<any id>.json:
    {"command": "status", "at": <time.time()>}
Studio looks four times a second, does it on its own window thread, and writes <same name>.reply.
Only the commands listed in Remote exist. A request older than MAX_AGE is thrown away, so nothing left behind can run
later. The ones that matter go through Studio's own buttons and checks, and the request must also say what a person
would have said to the popup:
    run_camera_check  "bed_clear": true
    set_zero          "head_on_mark": true
    start_burn        "approved": true (the user said to run it now) and "name": the open jig's file name, or the
                      picture job's name when no jig is open, so an older jig can't be burned by mistake"""
import json
import os
import time
from contextlib import contextmanager
from tkinter import messagebox

from . import __version__, jobs
from .presets import DATA_DIR

FOLDER = DATA_DIR / "Remote"
MAX_AGE = 10.0                   # seconds
EVERY = 250                      # ms


class Refused(Exception):
    pass


@contextmanager
def answered(allow=()):
    """While a command runs, no popup may wait for a click. A question titled in `allow` is answered yes, because the
    request already said so; any other is answered no and its text goes back in the reply."""
    said, kept = [], {}

    def tell(title=None, message=None, **_):
        said.append(f"{title}: {message}")
        return "ok"

    def ask(title=None, message=None, **_):
        if title in allow:
            return True
        said.append(f"{title}: {message}")
        return False
    for name in ("showinfo", "showwarning", "showerror"):
        kept[name] = tell
    for name in ("askyesno", "askokcancel", "askretrycancel", "askquestion", "askyesnocancel"):
        kept[name] = ask
    with patched(*((messagebox, name, stand_in) for name, stand_in in kept.items())):
        yield said


@contextmanager
def patched(*changes):
    old = [(where, name, getattr(where, name)) for where, name, _ in changes]
    try:
        for where, name, new in changes:
            setattr(where, name, new)
        yield
    finally:
        for where, name, real in old:
            setattr(where, name, real)


@contextmanager
def start_confirmed(app):
    """Studio's "the laser will be active" window, answered yes: the request already carries the user's go-ahead.
    Like that window it lets the laser's position come in again first; Studio then checks it as always."""
    from . import app_laser, jig_window

    class Yes:
        def __init__(self, master, summary, pause_default, multi):
            end = time.monotonic() + 3
            while app.status_stale() and time.monotonic() < end:
                app.root.update()
                time.sleep(.02)
            self.result = dict(pause_between=bool(pause_default and multi))
    with patched((jig_window, "StartDialog", Yes), (app_laser, "StartDialog", Yes)):
        yield


class Remote:
    def __init__(self, app):
        self.app, self.pid = app, os.getpid()
        self.commands = {"status": self.status, "connect": self.connect, "disconnect": self.disconnect,
                         "keep_zero": self.keep_zero, "set_zero": self.set_zero,
                         "start_burn": self.start_burn, "run_camera_check": self.run_camera_check, "stop_check": self.stop_check}
        try:
            FOLDER.mkdir(parents=True, exist_ok=True)
            for left in FOLDER.glob(f"{self.pid}-*"):        # an older Studio that had this same process id
                left.unlink()
        except OSError:
            pass
        app.root.after(EVERY, self.look)

    # ---------------------------------------------------------------- requests
    def look(self):
        try:
            if not self.app._closing:
                for file in sorted(FOLDER.glob(f"{self.pid}-*.json")):
                    self.answer(file)
        except OSError:
            pass
        finally:
            self.app.root.after(EVERY, self.look)

    def answer(self, file):
        try:
            request = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            request = None
        file.unlink()                    # taken away first: if this fails nothing is done, and it can never run twice
        name = request.get("command") if isinstance(request, dict) else None
        try:
            reply = dict(ok=True, message=self.do(request))
        except Refused as exc:
            reply = dict(ok=False, message=str(exc))
        except Exception as exc:
            reply = dict(ok=False, message=f"{type(exc).__name__}: {exc}")
        reply.update(command=name, status=self.status_now())
        if name != "status":
            self.note(name, reply)
        jobs.write_json(file.with_suffix(".reply"), reply)

    def do(self, request):
        if not isinstance(request, dict):
            raise Refused("The request could not be read.")
        at, name = request.get("at"), request.get("command")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not -2 <= time.time() - at <= MAX_AGE:
            raise Refused("The request is too old. Nothing was done.")
        if not isinstance(name, str) or name not in self.commands:
            raise Refused("There is no such command.")
        if name != "status" and jobs.active_runner():
            raise Refused("A job is running. Use the buttons in Studio.")
        return self.commands[name](request)

    def note(self, name, reply):
        """What was asked shows in Studio's message line and is kept in a small log."""
        text = f"Claude, in the background: {str(name)[:40]}. {reply['message']}"
        self.app.say(text.split("\n")[0][:200], "ok" if reply["ok"] else "warn")
        try:
            with open(FOLDER / "log.txt", "a", encoding="utf-8") as log:
                log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {'done' if reply['ok'] else 'refused'} {text!r}\n")
        except OSError:
            pass

    def jig(self):
        window = getattr(self.app, "_jig_window", None)
        return window if window is not None and window.winfo_exists() else None

    # ---------------------------------------------------------------- commands
    def status(self, _):
        return "Studio is open."

    def status_now(self):
        app, jig = self.app, self.jig()
        st = app.last_status if app.connected else None
        out = dict(version=__version__, pid=self.pid, demo=bool(app.demo.get()), port=app.port_var.get(), connected=bool(app.connected),
                   connecting=app.worker is not None and not app.connected, laser=app.conn_lbl.cget("text"), state=st.state if st else None,
                   position=list(st.wpos[:2]) if st and st.wpos else None, zero_set=bool(app.origin_set),
                   busy=bool(app._picture_job_in_use()), job_running=bool(jobs.active_runner()), jig=None)
        if jig:
            tab = jig.camera
            out["jig"] = dict(file=str(jig.file or ""), unsaved=bool(jig.dirty), check=tab.phase, note=tab.note.get(),
                              folder=str(tab.result.folder) if tab.result else None)
        return out

    def connect(self, _):
        if self.app.worker is not None:
            raise Refused("Studio is already connected or connecting.")
        with answered() as said:
            self.app.connect()
        if self.app.worker is None:
            raise Refused("Not connected. " + " ".join(said))
        return "Connecting. Nothing moves."

    def disconnect(self, _):
        if self.app.worker is None:
            raise Refused("The laser is already disconnected.")
        if self.app._picture_job_in_use() or (self.jig() and self.jig().camera.phase in ("camera", "laser")):
            raise Refused("The laser is busy. Stop the check first.")
        with answered():
            self.app.disconnect()
        return "Disconnecting. The laser keeps its zero while it stays powered."

    def keep_zero(self, _):
        if not self.app.connected:
            raise Refused("Connect to the laser first.")
        if self.app._picture_job_in_use():
            raise Refused("The laser is busy. Nothing was changed.")
        jig = self.jig()
        with answered() as said:
            if jig and not self.jig_loaded(jig) and not self.load_tin_1(jig):       # a fresh Studio has no tin loaded yet
                raise Refused(" ".join(said) or jig.status.get())
            before = getattr(self.app, "_said", None)
            self.app.keep_saved_jig_zero()
        if said or getattr(self.app, "_said", None) is not before:      # Studio only speaks here when it can't prove the zero
            raise Refused(" ".join(said) or self.app._said[0])
        return "Keeping the saved jig zero. Nothing moves."

    def jig_loaded(self, jig):
        ref = (self.app.source_provenance or {}).get("jig_reference") or {}
        return jig.file is not None and ref.get("datum") == jig.jig_ref()["datum"]

    def load_tin_1(self, jig):
        if jig.file is None or jig.dirty:
            jig.status.set("Save the jig first.")
            return False
        self.pick_tin_1(jig)
        return bool(jig.open_selected(frame=True))

    @staticmethod
    def pick_tin_1(jig):
        if jig.index != 0 and jig.project.layout.zero == "slot1":
            jig.select(0)
        if not jig.layers.curselection() and jig.layers.size():
            jig.layers.selection_set(0)

    def set_zero(self, request):
        """Makes the spot under the head X0 Y0. Nothing moves. With a jig open it is tin 1's centre, as its own button does."""
        if request.get("head_on_mark") is not True:
            raise Refused("The request must say the head is over the mark, because this replaces the saved zero.")
        app, jig = self.app, self.jig()
        if not app.connected:
            raise Refused("Connect to the laser first.")
        st = app.last_status
        if app._picture_job_in_use() or st is None or st.state != "Idle" or app.status_stale():
            raise Refused("The laser is busy. The zero was not changed.")
        worker, sent = app.worker, []
        submit = worker.submit

        def watch(name, *args, **kw):
            sent.append(name)
            return submit(name, *args, **kw)
        with answered(allow=("Set job zero",)) as said, patched((worker, "submit", watch)):
            if jig:
                self.pick_tin_1(jig)
                jig.set_shared_zero()
            else:
                app.set_origin()
        if "origin" not in sent:
            raise Refused(" ".join(said) or (jig.status.get() if jig else "") or "The zero was not changed.")
        return "Setting job zero at the head's spot. Nothing moves."

    def start_burn(self, request):
        """Run jig, or Start engraving when no jig is open. Every check Studio makes before a start still applies."""
        if request.get("approved") is not True:
            raise Refused("The request must say the user approved this burn.")
        app, jig = self.app, self.jig()
        if jig and jig.file is None:
            raise Refused("Save the jig first.")
        name = jig.file.name if jig else app.job.name if app.job else None
        if name is None or request.get("name") != name:
            raise Refused(f"Not started. The request names {request.get('name')!r}, but Studio has {name!r} open.")
        if jig and jig.dirty:
            raise Refused("Not started. The jig has unsaved changes.")
        if jig and jig.camera.phase:
            raise Refused("Not started. A camera check is still going.")
        before = getattr(app, "_said", None)
        with answered() as said, start_confirmed(app):
            jig.run_jig() if jig else app.start_engraving()
        now = getattr(app, "_said", None)
        if now is before or not now[0].startswith("Job started"):
            raise Refused("Not started. " + (" ".join(said) or (jig.status.get() if jig else now[0] if now else "")))
        return f"The burn has started: {name}."

    def run_camera_check(self, request):
        """The 1% outline check only: the same button, with its "watch the head" question answered in the request."""
        jig = self.jig()
        if jig is None or jig.file is None:
            raise Refused("Open a saved jig first.")
        if request.get("bed_clear") is not True:
            raise Refused("The request must say the bed is clear, because the head moves.")
        if jig.camera.phase:
            raise Refused("A check is already running.")
        with answered(allow=("Camera check",)) as said:
            jig.camera.run()
        if jig.camera.phase != "camera":
            raise Refused(" ".join(said) or jig.camera.note.get())
        return "The 1% camera check is starting."

    def stop_check(self, _):
        jig = self.jig()
        if jig is not None and jig.camera.phase in ("camera", "laser"):
            jig.camera.stop()
        elif self.app.perim_running:
            self.app.stop_perimeter()
        else:
            raise Refused("No check is running.")
        return "Stopping the check. The head goes back to job zero."
