"""Background control: only the listed commands, never stale, and no burn without approval. Simulated laser and camera.
Set LPS_TEST_JIG to a .lpsjig to include the whole jig path; it is copied first and never written to."""
import json
import os
import shutil
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import messagebox
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from lps import app_laser, camera_check as cc, camera_tab, dialogs, jig_window, jobs, machine, position_memory, remote
from lps.app import App


class PretendCamera(threading.Thread):
    def __init__(self, film):
        super().__init__(daemon=True)
        self.film, self.done, self.error = film, threading.Event(), None

    def run(self):
        n = 0
        while not self.done.wait(.03):
            n += 1
            self.film.add(cc.clock(), np.full((620, 1100, 3), n % 200, np.uint8))


class RemoteControl(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        f = self.folder = Path(self.tmp.name)
        self.patches = [patch.object(jobs, "SETTINGS_FILE", f / "settings.json"), patch.object(jobs, "LOCK_FILE", f / "sender.lock"),
                        patch.object(remote, "FOLDER", f / "Remote"), patch.object(camera_tab, "FOLDER", f / "Checks"),
                        patch.object(position_memory, "memory_path", lambda port="COM4", demo=False: f / "position.json"),
                        patch("lps.app_laser.DEMO_STATE", f / "demo-state.json"),
                        patch.object(jobs, "running_processes", return_value=[]),
                        patch.object(jobs, "active_runner", return_value=None),
                        patch.object(camera_tab.CameraTab, "make_camera", staticmethod(PretendCamera)),
                        patch.object(machine.SerialWire, "open", side_effect=AssertionError("No real laser in tests"))]
        for p in self.patches:
            p.start()
        self.popups = {name: getattr(messagebox, name) for name in ("showinfo", "askyesno", "askokcancel")}
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, SimpleNamespace(demo=True, picture=None, perimeter=None))
        self.n = 0

    def tearDown(self):
        if self.app.worker:
            self.app.disconnect(wait=True)
        for task in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", task)
        self.root.destroy()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def until(self, done, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            if done():
                return
            time.sleep(.01)
        self.fail("timed out")

    def ask(self, command, at=None, **more):
        self.n += 1
        file = remote.FOLDER / f"{os.getpid()}-{self.n:03d}.json"
        jobs.write_json(file, dict(command=command, at=time.time() if at is None else at, **more))
        reply = file.with_suffix(".reply")
        self.until(reply.exists)
        self.assertFalse(file.exists())
        for name, real in self.popups.items():
            self.assertIs(getattr(messagebox, name), real)      # Studio's own popups are back
        self.assertIs(jig_window.StartDialog, dialogs.StartDialog)
        self.assertIs(app_laser.StartDialog, dialogs.StartDialog)
        return json.loads(reply.read_text(encoding="utf-8"))

    def test_only_these_commands_exist(self):
        self.assertEqual(set(self.app.remote.commands), {"status", "connect", "disconnect", "keep_zero", "set_zero",
                                                          "start_burn", "run_camera_check", "stop_check"})
        with patch.object(self.app, "start_engraving") as burn, patch.object(self.app, "set_origin") as zero:
            self.assertFalse(self.ask("start_burn", name="x")["ok"])                      # nobody approved it
            self.assertFalse(self.ask("start_burn", name="x", approved="yes")["ok"])
            self.assertFalse(self.ask("start_burn", at=time.time() - 11, name="x", approved=True)["ok"])
            self.assertFalse(self.ask("start_burn", name="not this one", approved=True)["ok"])
            self.assertFalse(self.ask("set_zero")["ok"])
            self.assertFalse(self.ask("set_zero", head_on_mark=True)["ok"])               # not connected
            for name in ("start_engraving", "run", "run_jig", "set_origin", "do", "__init__", "", None, 5, ["connect"]):
                self.assertFalse(self.ask(name)["ok"], name)
            burn.assert_not_called()
            zero.assert_not_called()

    def test_old_future_or_broken_requests_do_nothing(self):
        with patch.object(self.app, "connect") as connect:
            for at in (time.time() - 11, time.time() + 60, "now", True, float("nan")):
                self.assertFalse(self.ask("connect", at=at)["ok"], at)
            file = remote.FOLDER / f"{os.getpid()}-bad.json"
            file.write_text("{not json", encoding="utf-8")
            self.until(file.with_suffix(".reply").exists)
            connect.assert_not_called()

    def test_another_windows_request_is_left_alone(self):
        other = remote.FOLDER / "1-001.json"
        jobs.write_json(other, dict(command="connect", at=time.time()))
        self.ask("status")
        self.assertTrue(other.exists())
        self.assertIsNone(self.app.worker)

    def test_a_running_job_is_never_touched(self):
        with patch.object(jobs, "active_runner", return_value={"pid": 1, "job": str(self.folder)}), patch.object(self.app, "disconnect") as off:
            for name in ("connect", "disconnect", "keep_zero", "set_zero", "start_burn", "run_camera_check", "stop_check"):
                self.assertIn("job is running", self.ask(name, bed_clear=True, approved=True, head_on_mark=True)["message"])
            off.assert_not_called()
            self.assertTrue(self.ask("status")["ok"])

    def test_a_question_is_answered_no_and_reported(self):
        self.app.demo.set(False)
        with patch.object(jobs, "running_processes", return_value=["LaserGRBL"]):
            got = self.ask("connect")
        self.assertFalse(got["ok"])
        self.assertIn("One program at a time", got["message"])
        self.assertIsNone(self.app.worker)

    def test_connect_and_disconnect(self):
        self.assertFalse(self.ask("disconnect")["ok"])
        self.assertFalse(self.ask("keep_zero")["ok"])
        self.assertTrue(self.ask("connect")["ok"])
        self.until(lambda: self.app.connected)
        self.assertFalse(self.ask("connect")["ok"])
        self.assertFalse(self.ask("run_camera_check", bed_clear=True)["ok"])      # no jig is open
        self.assertFalse(self.ask("stop_check")["ok"])
        self.until(lambda: not self.app._picture_job_in_use())
        self.assertTrue(self.ask("disconnect")["ok"])
        self.until(lambda: self.app.worker is None)
        self.assertIn("done", (remote.FOLDER / "log.txt").read_text(encoding="utf-8"))

    @unittest.skipUnless(os.environ.get("LPS_TEST_JIG"), "no jig given")
    def test_whole_jig_path(self):
        file = Path(shutil.copy(os.environ["LPS_TEST_JIG"], self.folder / "jig.lpsjig"))
        self.app.open_tin_jig(file)
        jig = self.app._jig_window
        self.until(lambda: jig.overview and all(jig.overview.get(i, (None,))[0] == jig.project.placement_key(i) for i in jig.project.layout.enabled()), 40)
        self.ask("connect")
        self.until(lambda: self.app.connected)
        self.assertFalse(self.ask("run_camera_check", bed_clear=True)["ok"])       # the zero was not set
        self.assertFalse(self.ask("keep_zero")["ok"])                              # and there is none to keep
        self.assertFalse(self.app.origin_set)
        self.until(lambda: not self.app._picture_job_in_use())
        with patch.object(jobs, "launch_runner") as fire:
            self.assertFalse(self.ask("start_burn", name="jig.lpsjig", approved=True)["ok"])       # no zero yet
            fire.assert_not_called()
        jig.select(3)                                                              # it goes to tin 1 by itself
        got = self.ask("set_zero", head_on_mark=True)
        self.assertTrue(got["ok"], got)
        self.until(lambda: self.app.origin_set and not self.app._picture_job_in_use())
        self.assertEqual(jig.index, 0)
        self.ask("disconnect")
        self.until(lambda: self.app.worker is None)
        self.ask("connect")
        self.until(lambda: self.app.connected)
        self.assertFalse(self.app.origin_set)
        self.app.source_provenance = None                                          # as after a restart: no tin is loaded
        jig.select(4)
        got = self.ask("keep_zero")
        self.assertTrue(got["ok"], got)
        self.until(lambda: self.app.origin_set and not self.app._picture_job_in_use())
        self.assertFalse(self.ask("run_camera_check")["ok"])                       # nobody said the bed is clear
        self.assertIsNone(jig.camera.phase)
        got = self.ask("run_camera_check", bed_clear=True)
        self.assertTrue(got["ok"], got)
        self.until(lambda: jig.camera.phase == "laser" and self.app.worker.busy)
        self.assertFalse(self.ask("disconnect")["ok"])                             # never under a moving head
        self.assertTrue(self.ask("stop_check")["ok"])
        self.until(lambda: jig.camera.phase is None and not self.app._picture_job_in_use(), 40)
        self.assertEqual(self.ask("status")["status"]["position"], [0, 0])
        self.burn_the_jig(jig)

    def burn_the_jig(self, jig):
        with patch.object(jobs, "launch_runner", return_value=4242) as fire:
            for wrong in (dict(name="jig.lpsjig"), dict(name="old jig.lpsjig", approved=True), dict(approved=True)):
                self.assertFalse(self.ask("start_burn", **wrong)["ok"])
            jig.dirty = True
            self.assertIn("unsaved", self.ask("start_burn", name="jig.lpsjig", approved=True)["message"])
            jig.dirty = False
            fire.assert_not_called()
            got = self.ask("start_burn", name="jig.lpsjig", approved=True)
            self.assertTrue(got["ok"], got)
            fire.assert_called_once()
            folder, spec = fire.call_args.args
        self.assertTrue(spec["demo"])
        running = {"pid": 4242, "job": str(folder)}
        with patch.object(jobs, "active_runner", return_value=running):
            self.assertFalse(self.ask("start_burn", name="jig.lpsjig", approved=True)["ok"])       # never twice


if __name__ == "__main__":
    unittest.main()
