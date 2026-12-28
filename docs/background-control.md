# Background control

Lets Claude, or a script on the same PC, work Studio without the mouse and without its window coming forward.
From Git Bash, with Studio open:

    tools/studio-press.sh status

## The process

1. `status` first. Check that the right jig file is open and saved, and see whether the laser is connected and the zero is set.
2. `connect`, then `keep_zero` to use the saved jig zero. Nothing moves. Use `set_zero --head-on-mark` only when the head is over the mark, because it replaces the saved zero.
3. `run_camera_check --bed-clear` traces every piece at 1% while the camera films. The head moves. Ask for `status` until `check` is empty, then read `result.json` and look at `all.png` in the check's folder.
4. `start_burn --approved --name "<open jig's file name>"` only when the person has said to run it now. Studio's own checks still apply.
5. The mouse is only for what these commands can't do, such as switching tabs.

## Why it doesn't click

Studio's tabs and buttons are drawn by Tk. Windows lists them as unnamed panes with nothing to press, so background click tools refuse them. Yes/OK message boxes are standard Windows ones and do accept background clicks.

## How it works

- A request is a small file in Studio's data folder, under `Remote`. Studio looks four times a second and does it on its own window thread.
- Only the commands listed in `lps/remote.py` exist. A request older than 10 seconds is refused.
- While a job runs, only `status` works.
- Each command shows in Studio's message line and goes in `Remote/log.txt`.
