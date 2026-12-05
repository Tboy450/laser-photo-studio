"""Reopen the standard material test grid using its saved patch settings."""
from pathlib import Path
from dataclasses import fields
from math import isfinite

from . import picture_jobs, planner, presets, swatch_strip, verify


def read(folder, doc):
    folder = Path(folder)
    if folder.is_file():
        folder = folder.parent
    grid = doc["grid"]
    strip = isinstance(grid, dict) and grid.get("kind") == "notched-strip"
    if (doc.get("app") != "Laser Photo Studio" or not isinstance(grid, dict) or
            not strip and set(grid) != {"powers", "speeds", "patch", "gap", "content"}):
        raise ValueError("This saved test has no supported editable swatch definition.")
    material = doc["material"]
    if set(material) - {field.name for field in fields(presets.Material)}:
        raise ValueError("The saved test uses unsupported material settings.")
    mat = presets.Material.from_dict(material)
    place = doc["placement"]
    layout = planner.Placement(doc["piece"], **place)
    if strip:
        job = swatch_strip.build(mat, layout, grid, doc["name"])
    else:
        powers, speeds = grid["powers"], grid["speeds"]
        if (not powers or not speeds or any(not 0 < p <= 100 for p in powers) or
                any(type(f) is not int or not 1 <= f <= planner.MAX_FEED for f in speeds) or
                grid["content"] not in ("solid", "solid+ramp") or
                not all(isfinite(v) and v > 0 for v in (mat.pitch, grid["patch"], grid["gap"]))):
            raise ValueError("The saved test grid has invalid patch settings.")
        job = planner.build_test_grid(mat, layout, powers, speeds, grid["patch"], grid["gap"], grid["content"],
                                      name=doc["name"])
    planner.compile_job(job)
    report = verify.verify_job(job)
    picture_jobs.check_saved_passes(doc, folder, job, report)
    look = {k: getattr(mat, k) for k in picture_jobs.LOOK_KEYS}
    provenance = dict(folder=str(folder.resolve()), keep_proportions=doc.get("keep_proportions", False),
                      defaults_used=[], source=doc.get("source_provenance") or {})
    return None, None, job, report, look, place, provenance
