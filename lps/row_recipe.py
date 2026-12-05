"""Rebuild a checked raster suffix by physical row, preserving the executed prefix."""
from __future__ import annotations

import hashlib
from dataclasses import replace
from math import isfinite

import numpy as np

from . import picture_jobs, planner, presets, recovery, verify

LABELS = {"power": "Power (%)", "feed": "Engraving speed (mm/min)", "row_feed": "Row return (mm/min)",
          "fast_blank_gaps": "Faster blank gaps", "blank_feed": "Blank travel (mm/min)",
          "blank_guard_mm": "Gap offset on each side (mm)", "blank_min_fast_mm": "Shortest fast middle (mm)"}


def values(material):
    return {key: getattr(material, key) for key in LABELS}


def candidate(doc):
    passes = doc.get("passes", [])
    return (len(passes) == 1 and passes[0].get("kind") == "rows" and
            bool(doc.get("placement")) and not doc.get("grid") and "jig_reference" not in doc)


def heads(body):
    """Start and physical Y of each nonempty row in the actual scheduled order."""
    return [(i - 2, recovery.xy(body[i - 1])[1]) for i, cmd in enumerate(body)
            if cmd == "M4 S0" and i >= 2 and body[i - 2] == "M5 S0" and recovery.xy(body[i - 1])]


def uniform_marks(body):
    first = None
    for cmd in body:
        m = recovery.MOVE.fullmatch(cmd)
        if m and int(m[4]):
            setting = (int(m[3]), int(m[4]))
            if first and first != setting:
                return None
            first = setting
    return first


def checkpoint(doc, body, index, point, status, changes):
    if (not candidate(doc) or not point or not status.idle_off or not status.wpos or
            max(abs(a-b) for a, b in zip(point, status.wpos[:2])) > 0.02):
        return None
    for row, (start, y) in enumerate(heads(body)):
        # The sender may already have completed the next row's beam-off reposition.
        if start <= index <= start + 2:
            if changes:
                active = changes[-1]["settings"]
            else:
                active = values(presets.Material.from_dict(doc["material"]))
                powered = uniform_marks(body)
                if powered is None:
                    return None
                active["feed"], active["power"] = powered
            return dict(row=row, y=y, index=start, settings=active, source=doc["passes"][0]["sha256"])
    return None


def summary(settings):
    gap = (f"{settings['blank_feed']} mm/min, {settings['blank_guard_mm']:g} mm offset, "
           f"{settings['blank_min_fast_mm']:g} mm minimum middle" if settings["fast_blank_gaps"] else "off")
    return (f"{settings['power']/10:g}% at {settings['feed']} mm/min; "
            f"return {settings['row_feed']} mm/min; faster blank gaps {gap}")


def parse(fields, enabled):
    out = {"fast_blank_gaps": bool(enabled)}
    for key, text in fields.items():
        n = float(text)
        if key == "power":
            n *= 10
        if not isfinite(n):
            raise ValueError("Enter finite numbers for the remaining rows.")
        if key in ("power", "feed", "blank_feed", "row_feed"):
            if abs(n-round(n)) > 1e-8 or not 1 <= round(n) <= (1000 if key == "power" else planner.MAX_FEED):
                raise ValueError("Use 0.1–100% power and whole speeds from 1 to 6000 mm/min.")
            n = round(n)
        out[key] = n
    return out


def rebuild(folder, changes):
    _, _, job, _, _, _, _ = picture_jobs.read(folder)
    if len(job.passes) != 1 or job.passes[0].kind != "rows" or job.passes[0].row_feeds is not None:
        raise ValueError("Editing needs a single raster with one engraving speed.")
    p = job.passes[0]
    if len(set(map(int, p.cells[p.cells > 0]))) != 1:
        raise ValueError("This pass has several mark powers. Use its saved recipe to resume.")
    body = p.commands
    ys = [y for _, y in heads(body)]
    schedule = p.order if p.order is not None else range(job.geom.rows)
    occupied = p.cells.any(axis=1)
    order = [r for r in schedule if occupied[r]]
    if len(order) != len(ys):
        raise ValueError("The saved raster row order could not be recovered.")
    previous = -1
    for change in changes:
        row, setting = change["row"], change["settings"]
        if (type(row) is not int or not 0 <= row < len(ys) or row < previous or
                change["y"] != ys[row] or set(setting) != set(LABELS)):
            raise ValueError("Changed recipe does not match the verified row.")
        power, feed = setting["power"], setting["feed"]
        if (type(setting["fast_blank_gaps"]) is not bool or
                any(type(setting[k]) is not int or not 1 <= setting[k] <= limit for k, limit in
                    (("power", 1000), ("feed", planner.MAX_FEED), ("row_feed", planner.MAX_FEED),
                     ("blank_feed", planner.MAX_FEED)))):
            raise ValueError("Invalid power or travel speed.")
        remaining = order[row:]
        cells = np.zeros_like(p.cells)
        cells[remaining] = (p.cells[remaining] > 0) * power
        part = replace(p, order=remaining, cells=cells, feed=feed)
        material = job.material.copy(**setting)
        reverse = material.scan_direction == "alternating" and row % 2 == 1
        part.commands = planner.compile_rows(part, job.geom, material, start_reversed=reverse)
        report = verify.verify_pass(replace(job, material=material), part)
        if not report["ok"] or [y for _, y in heads(part.commands)] != ys[row:]:
            raise ValueError("The remaining raster failed verification.")
        cut = heads(body)[row][0]
        body = body[:cut] + part.commands
        previous = row
    return body


def bounds(body, index, point):
    x, y = point[:2]
    left, right = min(0., x), max(0., x)
    bottom, top = min(0., y), max(0., y)
    for cmd in body[index:]:
        xy = recovery.xy(cmd)
        if xy:
            x, y = xy
            left, right = min(left, x), max(right, x)
            bottom, top = min(bottom, y), max(top, y)
    return [left, bottom, right, top]


def prepare(folder, previous, current, settings):
    change = dict(row=current["row"], y=current["y"], settings=settings)
    body = rebuild(folder, [*previous, change])
    start = heads(body)[current["row"]][0]
    if start != current["index"]:
        raise ValueError("The saved row boundary changed. Reopen Resume.")
    digest = hashlib.sha256("\n".join(body[start:]).encode("ascii")).hexdigest()
    return change, body, digest
