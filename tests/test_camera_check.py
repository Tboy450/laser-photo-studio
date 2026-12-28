"""The GoPro check's measuring, on drawn pictures with known answers. No camera, laser or window."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lps import camera_check as cc
from lps.tinjig import card_shape

MIDDLE = np.array([550., 310.])


def bed():
    seen = np.array([(410., 40.), (410., 580.), (740., 170.), (740., 440.)])
    return cc.BedMap(cc._plane((seen - MIDDLE) / 100, np.array([(-40., -80.), (100., -80.), (-40., 80.), (100., 80.)])), middle=MIDDLE)


def picture(view, shapes):
    y, x = np.mgrid[:620, :1100]
    mm = view.mm(np.stack([x, y], -1).astype(float))
    out = np.full((620, 1100, 3), 170, np.float32)
    for centre, tilt, size in shapes:
        d = mm - centre
        if np.isscalar(size):
            inside = np.hypot(*np.moveaxis(d, -1, 0)) < size / 2
        else:
            c, s = np.cos(np.radians(tilt)), np.sin(np.radians(tilt))
            inside = (np.abs(d @ np.array([[c, -s], [s, c]])) < np.array(size[:2]) / 2).all(-1)
        out[inside] = 35
    return cc._blur(cc._blur(out, .8, 0), .8, 1)


class CameraCheckTests(unittest.TestCase):
    def test_map_ignores_a_reflection(self):
        view = bed()
        mm = np.array([(x, y) for x in (-30, 0, 30, 60, 90) for y in (-60, -20, 20, 60)], float)
        px = view.px(mm)
        px[7] += (60, -40)
        found = cc.map_from_still_dots(px, mm, np.arange(len(mm)) // 4, MIDDLE)
        np.testing.assert_allclose(found.mm(view.px(np.array([[10., 10.], [80., -50.]]))), [[10, 10], [80, -50]], atol=.05)
        self.assertEqual(found.used[0], len(mm) - 1)

    def test_tin_and_card_edges_are_found(self):
        view = bed()
        tin = cc.RoundEdge(picture(view, [((2.4, -3.1), 0, 52.4)]), view, 26.2)
        centre, points, _ = tin.settle(tin.search((0, 0)), 1.2)
        np.testing.assert_allclose(centre, (2.4, -3.1), atol=.15)
        self.assertGreater(points, 90)
        size = (85.7, 54., 3.2)
        card = cc.CardEdge(picture(view, [((31.2, 1.6), 1.2, size)]), view, size)
        found, points, _ = card.settle(*card.search((30, 0), 0))
        np.testing.assert_allclose(found[:2], (31.2, 1.6), atol=.15)
        self.assertAlmostEqual(found[2], 1.2, delta=.2)

    def test_lap_fills_in_where_reports_stop(self):
        path = card_shape(80, 50, 3)
        run = np.r_[0, np.cumsum(np.hypot(*np.diff(np.array(path), axis=0).T))]
        t = np.arange(.1, .75 * run[-1] / 25, .16)
        at = [np.interp(t * 25, run, np.array(path)[:, k]) for k in (0, 1)]
        lap = cc.Lap(np.stack([t, *at], 1), cc.short_steps(path))
        self.assertAlmostEqual(lap.t1, run[-1] / 25, delta=.05)
        self.assertAlmostEqual(lap.speed, 25, delta=.1)

    def test_picture_is_found_in_a_small_or_large_receiver_window(self):
        for (h, w), (top, left, ph, pw), spare in (((560, 816), (80, 34, 421, 748), 200), ((860, 1540), (120, 220, 619, 1100), 0)):
            window = np.zeros((h + spare, w + spare, 3), np.uint8)
            window[:h, :w] = cc.BACKDROP
            window[:30, :w] = 243                                   # title
            window[50:62, 320:490:3] = (221, 242, 163)              # status line
            window[h - 58:h, :w] = cc.BUTTON_BAR
            window[h - 46:h - 12, w - 130:w - 24] = (219, 232, 158)
            window[top:top + ph, left:left + pw] = np.random.default_rng(2).integers(0, 90, (ph, pw, 3))
            self.assertEqual(cc.picture_box(window), (top, top + ph, left, left + pw))
        window[120:739, 220:1320] = cc.BACKDROP
        with self.assertRaises(cc.CameraError):
            cc.picture_box(window)

    def test_small_readings_count_as_lined_up(self):
        base = dict(index=0, name="Tin 1", good=True, why="", points=100, of=120, fit=.2)
        self.assertTrue(cc.Found(dx=.5, dy=1.2, turn=None, **base).lined_up)
        self.assertFalse(cc.Found(dx=.5, dy=1.2, turn=.1, **base).lined_up)


if __name__ == "__main__":
    unittest.main()
