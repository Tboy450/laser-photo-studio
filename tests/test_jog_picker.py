"""Exercise the main Laser page's jog picker and arrow callbacks without a display."""
from functools import partial
import tkinter as tk
import unittest
from unittest.mock import Mock, call, patch

from lps import app_laser


class JogPicker(unittest.TestCase):
    def test_main_laser_jog_exposes_and_uses_fine_step(self):
        tcl = tk.Tcl()
        ui = Mock()
        ttk = Mock()
        ui.StringVar = partial(tk.StringVar, master=tcl)
        ui.BooleanVar = partial(tk.BooleanVar, master=tcl)
        app = app_laser.LaserMixin()
        app.settings = {"port": ""}
        app.refresh_ports = Mock()
        app._nudge_pad = Mock()
        app.nudge = Mock()
        app.jog = Mock()
        with patch.multiple(app_laser, tk=ui, ttk=ttk, ToolTip=Mock(), wrap_label=Mock(),
                            moves_note=Mock(), link=Mock()):
            app.init_machine_state()
            app.page_laser(Mock())

        picker, = (c.kwargs for c in ttk.Combobox.call_args_list
                   if c.kwargs.get("textvariable") is app.jog_step)
        self.assertEqual(tuple(picker["values"]), ("0.05", "0.1", "0.5", "1", "5", "10", "50"))
        self.assertEqual(picker["state"], "readonly")
        self.assertEqual(app.jog_step.get(), "1")
        app.jog_step.set(picker["values"][0])
        buttons = {c.kwargs["text"]: c.kwargs["command"] for c in ttk.Button.call_args_list}
        for direction in ("Right", "Left", "Up", "Down"):
            buttons[direction]()
        self.assertEqual(app.jog.call_args_list, [
            call(0.05, 0), call(-0.05, 0), call(0, 0.05), call(0, -0.05),
        ])
