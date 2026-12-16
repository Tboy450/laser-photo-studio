"""Offline checks for long edges and the closing move of an image perimeter."""
import math
import re
import threading
import unittest

from lps import machine


class PlannerDouble:
    """A bounded planner model, not a serial connection or real laser."""
    reset_seen = False

    def __init__(self, lost_endpoint=None, stop=None):
        self.xy = (0, 0)
        self.target = self.xy
        self.long_block = False
        self.followers = 0
        self.power = 0
        self.mode = "M5"
        self.lost_endpoint = lost_endpoint
        self.stop = stop
        self.moves = []

    def realtime(self, _):
        pass

    def settings(self):
        return machine.EXPECTED_SETTINGS

    def modal(self):
        return f"[GC:G1 {self.mode} F1500 S{self.power}]"

    def query_status(self):
        mode = "Run" if self.long_block else "Idle"
        x, y = self.xy
        return machine.parse_status(f"<{mode}|WPos:{x},{y},0|FS:0,0>")

    def command(self, line):
        fields = dict(re.findall(r"([XYFS])(-?[0-9.]+)", line))
        self.power = int(float(fields.get("S", self.power)))
        for mode in ("M4", "M5"):
            if mode in line:
                self.mode = mode
        if "X" not in fields or "Y" not in fields:
            return
        x, y, feed = map(float, (fields["X"], fields["Y"], fields["F"]))
        xy = (x, y)
        lit = self.mode == "M4" and self.power > 0
        if lit and self.long_block:
            self.followers += 1
            if self.followers > 4:
                raise machine.ControllerError("no answer: simulated full motion planner")
        self.moves.append((xy, lit))
        if lit:
            if math.dist(self.target, xy) * 60 / feed >= 2:
                self.long_block = True
            if xy == self.lost_endpoint:
                return
        self.target = xy

    def wait_idle(self, timeout=120, poll=.15, cancel=None, status=None):
        if self.stop is not None and self.long_block and cancel is not None:
            self.stop.set()
        if cancel is not None and cancel.is_set():
            raise machine.ControllerError("cancelled")
        self.xy = self.target
        self.long_block = False
        self.followers = 0
        st = self.query_status()
        if status:
            status(st)
        return st


class PerimeterTest(unittest.TestCase):
    def test_long_side_does_not_starve_out_the_closing_edge(self):
        # Long side followed by many short contour steps; then a long closure.
        start = (3, 150)
        path = [start, (93, 150), (93, 1)]
        path.extend((93 - i / 10, 1) for i in range(1, 12))
        path.extend([(3, 1), start])
        g = PlannerDouble()
        events = []
        machine.trace_outline(g, [path], feed=1500, progress=lambda *e: events.append(e))
        self.assertEqual(g.moves, [(start, False), *[(p, True) for p in path[1:]], ((0, 0), False)])
        self.assertEqual(events[-1], (len(path)-1, len(path)-1, "origin", "done"))

    def test_acknowledged_but_unreached_endpoint_cannot_pass_the_check(self):
        start = (4, 8)
        g = PlannerDouble(lost_endpoint=start)
        events = []
        with self.assertRaisesRegex(machine.ControllerError, "endpoint could not be confirmed"):
            machine.trace_outline(g, [[start, (14, 8), (14, 2), (4, 2), start]],
                                  progress=lambda *e: events.append(e))
        self.assertFalse(any(e[-1] == "done" for e in events))
        self.assertEqual((g.mode, g.power), ("M5", 0))

    def test_cancel_during_a_long_edge_leaves_laser_off(self):
        cancel = threading.Event()
        g = PlannerDouble(stop=cancel)
        events = []
        with self.assertRaisesRegex(machine.ControllerError, "cancelled"):
            machine.trace_outline(g, [[(3,150), (93,150), (93,1), (3,1), (3,150)]],
                                  cancel=cancel, progress=lambda *e: events.append(e))
        self.assertEqual([p for p, lit in g.moves if lit], [(93,150)])
        self.assertEqual((g.mode, g.power), ("M5", 0))

    def test_unlit_outline_stays_unlit(self):
        g = PlannerDouble()
        machine.trace_outline(g, [[(2,2), (5,2), (5,5), (2,5), (2,2)]], illuminate=False)
        self.assertFalse(any(lit for _, lit in g.moves))
