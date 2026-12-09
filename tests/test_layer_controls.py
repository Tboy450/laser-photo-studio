"""Plank layer controls appear only for the Layered (pine plank) style. Demo mode, no serial access."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lps import jobs, machine
from lps.app import App


class LayerControls(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.patches = [patch.object(jobs, 'SETTINGS_FILE', folder / 'settings.json'),
                        patch.object(jobs, 'LOCK_FILE', folder / 'sender.lock'),
                        patch.object(jobs, 'JOBS_DIR', folder / 'Jobs'),
                        patch("lps.app_laser.DEMO_STATE", folder / "demo-state.json"),
                        patch.object(machine.SerialWire, 'open', side_effect=AssertionError('No real laser in UI tests'))]
        for p in self.patches:
            p.start()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, SimpleNamespace(demo=True, picture=None, perimeter=None))
        self.root.update_idletasks()

    def tearDown(self):
        for task in self.root.tk.call('after', 'info'):
            self.root.tk.call('after', 'cancel', task)
        self.root.destroy()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def shown(self):
        a = self.app
        return dict(rule=bool(a.rule_box.winfo_manager()),
                    powers=[bool(a.adv_rows[k][1].winfo_manager()) for k in a.LAYER_ONLY_FIELDS])

    def test_plank_preset_shows_layer_controls(self):
        self.app.select_material('pine-layers')
        self.assertEqual(self.shown(), dict(rule=True, powers=[True, True, True]))

    def test_other_materials_hide_them_and_plank_brings_them_back(self):
        a = self.app
        a.select_material('pine-layers')
        a._customised(tone_power=(260, 310, 360))
        for key in ('anodized-dots', 'black-tin-red-hill-21', 'pine-layer-count'):
            if not any(m.key == key for m in a.materials):
                continue
            a.select_material(key)
            layered = a.mat.style == 'layers'
            self.assertEqual(self.shown(), dict(rule=layered, powers=[layered] * 3), key)
        others = [m.key for m in a.materials if m.style != 'layers']
        a.select_material(others[0])
        self.assertEqual(self.shown(), dict(rule=False, powers=[False] * 3))
        a.select_material('pine-layers')
        self.assertTrue(self.shown()["rule"])
        self.assertEqual(a.adv_vars['tp1'][0].get(), f"{a.mat.tone_power[0] / 10:g}")

    def test_layer_power_rows_keep_their_grid_place(self):
        a = self.app
        a.select_material('pine-layers')
        rows = {k: int(a.adv_rows[k][1].grid_info()["row"]) for k in a.LAYER_ONLY_FIELDS}
        a.select_material([m.key for m in a.materials if m.style != 'layers'][0])
        a.select_material('pine-layers')
        self.assertEqual({k: int(a.adv_rows[k][1].grid_info()["row"]) for k in a.LAYER_ONLY_FIELDS}, rows)

    def test_hidden_controls_keep_their_place_when_shown_again(self):
        a = self.app
        a.select_material([m.key for m in a.materials if m.style != 'layers'][0])
        a.select_material('pine-layers')
        boxes = a.rule_box.master.pack_slaves()
        self.assertEqual(boxes.index(a.rule_box) + 1, boxes.index(a.thin_check))


if __name__ == '__main__':
    unittest.main()
