"""Undo / redo in the main window. Isolated settings, demo mode, no real serial access."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from lps import jobs, machine
from lps.app import App


class UndoRedo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.patches = [patch.object(jobs, 'SETTINGS_FILE', self.folder / 'settings.json'),
                        patch.object(jobs, 'LOCK_FILE', self.folder / 'sender.lock'),
                        patch.object(jobs, 'JOBS_DIR', self.folder / 'Jobs'),
                        patch("lps.app_laser.DEMO_STATE", self.folder / "demo-state.json"),
                        patch.object(machine.SerialWire, 'open', side_effect=AssertionError('No real laser in UI tests'))]
        for p in self.patches:
            p.start()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, SimpleNamespace(demo=True, picture=None, perimeter=None))
        self.app.select_material('anodized-dots')
        # A wide picture shows whether size and orientation really come back.
        pic = Image.new('L', (900, 500), 255)
        ImageDraw.Draw(pic).rectangle((100, 100, 500, 400), fill=0)
        self.picture = self.folder / 'badge.png'
        pic.save(self.picture, dpi=(600, 600))
        self.app.open_picture(self.picture)
        self.settle()
        # Tristan's kraft badge case: "Whole image" fit with a chosen picture width.
        self.app.fit_var.set('whole')
        self.app.art_w = 15.0
        self.app.sync_place_fields()
        self.app.changed(0)
        self.settle()

    def tearDown(self):
        for task in self.root.tk.call('after', 'info'):
            self.root.tk.call('after', 'cancel', task)
        self.root.destroy()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def settle(self):
        """Let the rebuild finish, then file the pending history step."""
        a = self.app
        end = time.monotonic() + 15
        while time.monotonic() < end:
            self.root.update()
            if a.job is not None and not a.layout_pending:
                break
            time.sleep(.01)
        else:
            self.fail('Preview did not finish rebuilding')
        if a._hist_after:
            self.root.after_cancel(a._hist_after)
            a._history_commit()

    def check(self):
        """Run Studio's own check, as the Check and Laser tabs do."""
        a = self.app
        a.check_job()
        end = time.monotonic() + 15
        while time.monotonic() < end and not (a.report and a.compiled_gen == a.gen):
            self.root.update()
            time.sleep(.01)
        return a.report

    def state(self):
        a = self.app
        return (a.rotate, a.mirror, a.art_w, a.fit_var.get(), a.dx, a.dy, a.picture.size, a.mat.power)

    def test_turn_left_then_undo_restores_size_and_orientation(self):
        a = self.app
        before = self.state()
        a.turn(-1)
        self.settle()
        self.assertEqual(a.rotate, 3)
        self.assertAlmostEqual(a.art_w, 15.0 * 500 / 900, places=2)   # size kept, now on its side
        self.assertEqual(a.undo(), "break")
        self.settle()
        self.assertEqual(self.state(), before)
        self.assertIn("Undid: Turn", a._said[0])
        self.assertIsNone(a.report, "undo must drop the old check so Run waits for a new one")
        self.assertTrue(self.check()["ok"])

    def test_turn_keeps_the_chosen_size(self):
        """Dec 9: turning the 38.1 mm kraft badge snapped it back to filling the tag."""
        a = self.app
        g = a.job.geom
        w0, h0 = g.art_w, g.art_h
        a.turn(-1)
        self.settle()
        g = a.job.geom
        self.assertAlmostEqual(g.art_w, h0, delta=0.2)
        self.assertAlmostEqual(g.art_h, w0, delta=0.2)
        a.turn(1)
        self.settle()
        self.assertAlmostEqual(a.job.geom.art_w, w0, delta=0.2)

    def test_turn_still_fits_the_piece(self):
        a = self.app
        a.art_w = 1000.0                    # far wider than the piece
        a.sync_place_fields()
        a.changed(0)
        self.settle()
        a.turn(-1)
        self.settle()
        x0, y0, x1, y1 = a.job.burn_bbox()
        pw, ph = a.piece['w'], a.piece['h']
        self.assertLessEqual(x1 - x0, pw + 0.01)
        self.assertLessEqual(y1 - y0, ph + 0.01)

    def test_redo_brings_the_turn_back(self):
        a = self.app
        a.turn(-1)
        self.settle()
        turned = self.state()
        a.undo()
        self.settle()
        a.redo()
        self.settle()
        self.assertEqual(self.state(), turned)
        self.assertEqual(a.redo(), "break")
        self.assertIn("Nothing to redo", a._said[0])

    def test_power_change_undoes_to_previous_power(self):
        a = self.app
        old = a.mat.power
        a._customised(power=200)
        self.settle()
        self.assertEqual(a.mat.power, 200)
        a.undo()
        self.settle()
        self.assertEqual(a.mat.power, old)
        self.assertEqual(a.adv_vars['power'][0].get(), f"{old / 10:g}")
        self.assertIsNone(a.report)
        self.assertTrue(self.check()["ok"])

    def test_new_edit_clears_redo(self):
        a = self.app
        a.turn(-1)
        self.settle()
        a.undo()
        self.settle()
        a.flip()
        self.settle()
        self.assertEqual(a._redo, [])
        a.redo()
        self.assertIn("Nothing to redo", a._said[0])

    def test_slider_drag_is_one_step(self):
        a = self.app
        start = len(a._undo)
        for value in range(1, 20):
            a.v_bright.set(value)
            a.changed()
        self.settle()
        self.assertEqual(len(a._undo), start + 1)

    def test_blocked_while_laser_running(self):
        a = self.app
        a.turn(-1)
        self.settle()
        with patch.object(jobs, 'active_runner', return_value={'pid': 1}):
            self.assertEqual(a.undo(), "break")
        self.assertEqual(a.rotate, 3)
        self.assertIn("while the laser is running", a._said[0])
        a.perim_running = True
        a.undo()
        self.assertEqual(a.rotate, 3)
        a.perim_running = False

    def test_opening_another_picture_starts_fresh_history(self):
        a = self.app
        a.turn(-1)
        self.settle()
        self.assertTrue(a._undo)
        other = self.folder / 'other.png'
        Image.new('L', (400, 400), 0).save(other, dpi=(600, 600))
        a.open_picture(other)
        self.settle()
        self.assertEqual(a._undo, [])
        a.undo()
        self.assertIn("Nothing to undo", a._said[0])

    def test_keyboard_shortcuts_are_bound(self):
        for seq in ("<Control-z>", "<Control-y>", "<Control-Z>", "<Control-Y>"):
            self.assertTrue(self.root.bind(seq), seq)


if __name__ == '__main__':
    unittest.main()
