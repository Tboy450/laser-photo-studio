"""Row edits are exercised against buffered simulated motion; no serial device."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

from lps import jobs, planner, presets, recovery, row_recipe, verify
from lps.fakegrbl import FakeController, FakeWire, coverage
from lps.runner import Runner


class RowEditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name) / "picture"
        lock = patch.object(jobs, "LOCK_FILE", Path(directory.name) / "sender.lock")
        lock.start()
        self.addCleanup(lock.stop)
        pixels = np.full((32, 120), 255, dtype="uint8")
        pixels[:, 8:20] = pixels[:, 89:109] = 0
        art = Image.fromarray(pixels)
        self.mat = next(m for m in presets.BUILTIN if m.key == "slate").copy(
            style="floyd", negative=False, power=450, feed=3800, row_feed=6000, interlace=2,
            scan_direction="alternating", pitch=.15, fast_blank_gaps=True, blank_guard_mm=.5,
            blank_min_fast_mm=.5, blank_feed=5500)
        stock = dict(name="Test stock", shape="rect", w=35., h=20., margins=[0.]*4, origin="center")
        placement = dict(fit="whole", art_w=18., dx=0., dy=0.)
        self.job = planner.build_job(art, self.mat, planner.Placement(stock, **placement))
        planner.compile_job(self.job)
        jobs.save_job(self.job, verify.verify_job(self.job), picture=art, extra=dict(placement=placement),
                      folder=self.folder)
        self.doc = jobs.read_json(self.folder / "job.json")
        self.body = self.job.passes[0].commands
        self.h = row_recipe.heads(self.body)
        self.row = 9
        idx, y = self.h[self.row]
        self.point = recovery.endpoint_before(self.body, idx)
        idle = SimpleNamespace(idle_off=True, wpos=self.point)
        self.check = row_recipe.checkpoint(self.doc, self.body, idx, self.point, idle, [])
        self.settings = self.check["settings"]

    def edges(self, body):
        pos = None
        result = []
        for cmd in body:
            m = recovery.MOVE.fullmatch(cmd)
            if m:
                xy = (float(m[1]), float(m[2]))
                if int(m[4]):
                    result.append((pos, xy))
                pos = xy
        return result

    def test_edits_individually_and_together_keep_all_mark_edges(self):
        updates = dict(power=420, feed=4200, row_feed=4500, fast_blank_gaps=False,
                       blank_feed=5900, blank_guard_mm=1.7, blank_min_fast_mm=50.)
        for change in [{k:v} for k,v in updates.items()] + [updates]:
            with self.subTest(change=change):
                _, body, _ = row_recipe.prepare(self.folder, [], self.check, dict(self.settings, **change))
                i = self.check["index"]
                self.assertEqual(body[:i], self.body[:i])
                self.assertNotEqual(body[i:], self.body[i:])
                self.assertEqual(self.edges(body), self.edges(self.body))

    def test_second_edit_after_index_shift(self):
        first, body, _ = row_recipe.prepare(self.folder, [], self.check, dict(self.settings, fast_blank_gaps=False))
        next_row = self.row + 5
        i, y = row_recipe.heads(body)[next_row]
        self.assertNotEqual(i, self.h[next_row][0])
        check = dict(self.check, row=next_row, index=i, y=y)
        _, changed, _ = row_recipe.prepare(self.folder, [first], check, dict(self.settings, power=300))
        self.assertEqual(changed[:i],body[:i])
        self.assertEqual(self.edges(changed),self.edges(self.body))

    def test_unconfirmed_position_or_armed_middle_has_no_edit(self):
        i = self.check["index"]
        for index, off, pos in [(i, False,self.point),(i,True,(99,99)),(i+4,True,self.point)]:
            self.assertIsNone(row_recipe.checkpoint(self.doc,self.body,index,self.point,
                              SimpleNamespace(idle_off=off,wpos=pos),[]))

    def test_buffered_hold_stop_edit_and_finish(self):
        # Leave time for a queued move to remain pending even when CI pauses
        # the Python thread between successive controller polls.
        ctrl = FakeController(speedup=20.)
        ctrl.take_output()
        jobs.write_json(self.folder / "run.json", dict(expected_start=[0.,0.], park=[0.,0.]))
        runner = Runner(self.folder, wire=FakeWire(ctrl), settle=0.)
        poll = runner.check_control
        triggered = []
        def operate():
            if not triggered and runner.state["sent"] > 20 and runner.g and runner.g.pending:
                triggered.append("pause")
                jobs.send_control(self.folder, "pause")
                runner.next_ctl = 0
            elif triggered == ["pause"] and runner.paused:
                triggered.append("stop")
                jobs.send_control(self.folder, "stop")
                runner.next_ctl = 0
            return poll()
        with patch.object(runner, "check_control", side_effect=operate):
            self.assertEqual(runner.run(), "stopped")
        self.assertEqual(triggered, ["pause", "stop"])
        stopped = jobs.read_json(self.folder / "state.json")
        spec = stopped["resume"]
        check = spec["row_checkpoint"]
        change = dict(check["settings"], power=420,feed=4200,row_feed=4500,fast_blank_gaps=False)
        _, body, digest = row_recipe.prepare(self.folder, [],check,change)
        spec["edit_remaining"] = dict(settings=change,digest=digest,
                                     travel=row_recipe.bounds(body,check["index"],spec["expected_start"]))
        before = len(ctrl.burns)
        self.assertGreater(before,0)
        jobs.write_json(self.folder / "run.json",spec)
        self.assertEqual(Runner(self.folder,wire=FakeWire(ctrl),settle=0.).run(),"complete")
        self.assertGreater(len(ctrl.burns),before)
        self.assertEqual({(burn[4], burn[5]) for burn in ctrl.burns[:before]}, {(450, 3800)})
        self.assertEqual({(burn[4], burn[5]) for burn in ctrl.burns[before:]}, {(420, 4200)})
        np.testing.assert_allclose(coverage(ctrl,self.job.geom),self.job.passes[0].cells>0,atol=1e-6)
        times=jobs.read_json(self.folder / "timing.json")["passes"]
        self.assertEqual(times[-1]["recipe_change"]["previous"], check["settings"])
        self.assertEqual(times[-1]["effective_recipe"],change)
        self.assertEqual(jobs.read_body(self.folder/self.doc["passes"][0]["file"]),self.body)

    def test_preview_refusal_and_unchanged_resume_through_dialog(self):
        from lps.dialogs import RecoveryDialog
        from unittest.mock import Mock
        dialog = Mock()
        dialog.ready.return_value = True
        dialog.res = dict(start_index=self.check["index"], row_checkpoint=self.check, kept_position=True)
        dialog.folder, dialog.state, dialog.point = self.folder, {}, self.point
        dialog.recipe_fields = {}
        for key, value in self.settings.items():
            if key != "fast_blank_gaps":
                field = Mock()
                field.get.return_value = str(value / 10 if key == "power" else value)
                dialog.recipe_fields[key] = field
        dialog.fast_gaps.get.return_value = True
        dialog.recipe_fields["feed"].get.return_value = "4200"
        with patch("lps.dialogs.messagebox.askokcancel", return_value=False) as confirm:
            RecoveryDialog.resume(dialog)
            self.assertIn("4200 mm/min", confirm.call_args.args[1])
            self.assertIn("Y ", confirm.call_args.args[1])
            dialog.app.launch.assert_not_called()
        dialog.recipe_fields["feed"].get.return_value = "3800"
        with patch("lps.dialogs.messagebox.askokcancel", return_value=True):
            RecoveryDialog.resume(dialog)
        self.assertNotIn("edit_remaining", dialog.app.launch.call_args.args[1])

    def test_fault_cannot_start_a_new_recipe_and_bad_digest_keeps_clean_checkpoint(self):
        spec = dict(row_checkpoint=self.check, start_index=self.check["index"], start_pass=0,
                    kept_position=True, expected_start=list(self.point))
        settings = dict(self.settings, power=400)
        edited = dict(spec, edit_remaining=dict(settings=settings,digest="stale",travel=[]))
        for phase in ("dropout","stopped"):
            jobs.write_json(self.folder/"state.json", dict(phase=phase,resume=spec))
            jobs.write_json(self.folder/"run.json", edited)
            runner = Runner(self.folder)
            with patch.object(runner,"connect",side_effect=AssertionError("No serial connection")) as connect:
                result = runner.run()
                connect.assert_not_called()
            self.assertEqual(result,"fault" if phase=="dropout" else "stopped")
            if phase=="stopped":
                self.assertEqual(jobs.read_json(self.folder/"state.json")["resume"],spec)

    def test_edited_stream_can_recover_the_same_effective_program_after_dropout(self):
        edit, body, _ = row_recipe.prepare(self.folder, [], self.check, dict(self.settings, row_feed=4500))
        after = self.check["index"] + 12
        point = recovery.endpoint_before(body, after)
        spec = recovery.resume_spec(body, 0, after, point)
        spec["row_changes"] = [edit]
        jobs.write_json(self.folder/"run.json",spec)
        runner = Runner(self.folder)
        self.assertEqual(runner.load_passes()[0], body)
        runner.last_written = after - 1
        runner.last_xy = point
        runner.state["phase"] = "running"
        self.assertEqual(runner.dropout("synthetic link loss",[body]),"dropout")
        saved = jobs.read_json(self.folder/"state.json")["resume"]
        self.assertNotIn("row_checkpoint",saved)
        self.assertEqual(saved["row_changes"],[edit])
        self.assertEqual(saved["start_index"],after)
