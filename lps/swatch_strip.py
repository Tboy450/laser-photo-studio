"""One editable row of calibration swatches, each processed and checked at its own pitch."""
from itertools import product
from math import gcd, isfinite

import numpy as np

from . import planner, verify


def description(grid):
    def numbers(key):
        return ", ".join(f"{v:g}" for v in grid[key])
    return (f"Left to right: power ({numbers('powers')}%), then speed ({numbers('speeds')} mm/min), "
            f"then spacing ({numbers('pitches')} mm) for each pair of power and speed.")


def build(material, place, grid, name):
    if material.passes != 1 or material.style not in ("floyd", "stucki", "threshold"):
        raise ValueError("Select Floyd–Steinberg, Stucki or Black & white and one pass for a notched strip.")
    if set(grid) != {"kind", "powers", "speeds", "pitches", "patch", "gap", "height"}:
        raise ValueError("Missing or unsupported notched strip settings.")
    width, gap = grid["patch"], grid["gap"]
    powers, speeds, pitches = grid["powers"], grid["speeds"], grid["pitches"]
    if (not all(isfinite(v) for v in (width, gap, grid["height"])) or width <= 0 or gap < 0 or
            not powers or not speeds or not pitches or any(not 1 <= p * 10 <= 1000 or abs(p * 10 - round(p * 10)) > 1e-8 for p in powers) or
            any(type(f) is not int or not 1 <= f <= planner.MAX_FEED for f in speeds) or
            any(not isfinite(v) or v < .001 or v > width for v in pitches)):
        raise ValueError("Check the patch dimensions, powers, whole speeds and row spacings.")
    count = len(powers) * len(speeds) * len(pitches)
    step = width + gap
    rect = planner.piece_rect(place.piece)
    face = planner.usable_rect(place.piece)
    center_y = rect[1] + grid["height"] + place.dy
    first_x = (face[0] + face[2] - step * (count - 1)) / 2 + place.dx
    if count * width + (count - 1) * gap > face[2] - face[0] + .001:
        raise ValueError("The strip is wider than the usable face. Reduce the patch size, gap or number of swatches.")
    if count > 1000 or count * round(width / min(pitches)) * 20 > 4000000:
        raise ValueError("This strip exceeds the preview capacity. Use fewer swatches or a wider spacing.")
    tiles = []
    for index, (power, speed, pitch) in enumerate(product(powers, speeds, pitches)):
        x = round(first_x + index * step, 3)
        rows = round(width / pitch)
        g = planner.Geometry(pitch, 20, rows, x - width / 2, center_y + rows * pitch / 2,
                             None, rect, face, width / 20, pitch)
        gray = np.zeros((rows, 20), dtype=np.uint8)
        for r in range(rows):
            if abs(g.row_y(r) - center_y) < width / 6:
                gray[r, 15:] = 255
        allowed = planner.allowed_cells(g, place.piece)
        if np.any((gray == 0) & ~allowed):
            raise ValueError(f"Swatch {index + 1} reaches a margin or no-burn zone. Adjust Size or strip placement.")
        tile = planner.plan_cells(gray, material.copy(power=round(power * 10), feed=speed, pitch=pitch),
                                  g, allowed, f"Swatch {index + 1}", place.piece)
        tiles.append(tile)

    # Display only rows that actually receive powered motion. Each tile keeps its
    # original sampling grid for verification and motion.
    col_um = round(width / 20 * 1000)
    if col_um < 1 or abs(col_um / 1000 - width / 20) > .000001:
        raise ValueError("Choose a patch width divisible into 20 columns at the controller precision of 0.001 mm.")
    left = tiles[0].geom.x0
    x_offsets = [round((t.geom.x0 - left) * 1000) for t in tiles]
    dx = gcd(col_um, *x_offsets)
    ys = [[round(t.geom.row_y(r) * 1000) for r in range(t.geom.rows)] for t in tiles]
    top = max(v[0] for v in ys)
    dy = gcd(*(top - v for group in ys for v in group)) or round(min(pitches) * 1000)
    cols = (x_offsets[-1] + 20 * col_um) // dx
    rows = (top - min(v[-1] for v in ys)) // dy + 1
    if rows * cols > 8000000:
        raise ValueError("The requested spacings need too many display cells. Use a coarser spacing.")
    view = planner.Geometry(material.pitch, cols, rows, left, (top + dy / 2) / 1000, None,
                            rect, face, dx / 1000, dy / 1000)
    cells = np.zeros((rows, cols), dtype=np.int16)
    for t, y, offset in zip(tiles, ys, x_offsets):
        block = np.repeat(t.passes[0].cells, col_um // dx, axis=1)
        start = offset // dx
        cells[[(top - v) // dy for v in y], start:start + block.shape[1]] = block
    p = planner.PassPlan("STRIP", f"{count} notched swatches", description(grid), "swatches", cells,
                         feed=material.feed, tiles=tiles)
    return planner.JobPlan(name, material, view, place.piece, [p])


def end_commands(job):
    return ["M5 S0", f"G1 X0.000 Y0.000 F{job.material.hop_feed} S0", "M5 S0"]


def commands(job, p):
    out = []
    for tile in p.tiles:
        planner.compile_job(tile)
        out.extend(tile.passes[0].commands)
    return out + end_commands(job)


def verify_strip(job, p, cmds):
    body = p.commands if cmds is None else cmds
    count = segments = offset = 0
    bounds = [(0., 0., 0., 0.)]
    problems = []
    for tile in p.tiles:
        part = tile.passes[0]
        chunk = body[offset:offset + len(part.commands)]
        r = verify.verify_pass(tile, part, chunk)
        if chunk != part.commands or not r["ok"]:
            problems.append(f"{tile.name}: saved moves differ from its checked patch settings.")
        offset += len(part.commands)
        count += r["cells"]
        segments += r["segments"]
        if r["travel"]:
            bounds.append(r["travel"])
    if body[offset:] != end_commands(job):
        problems.append("Unexpected moves at the end of the swatch strip.")
    travel = (min(v[0] for v in bounds), min(v[1] for v in bounds),
              max(v[2] for v in bounds), max(v[3] for v in bounds))
    return dict(ok=not problems, problems=problems, travel=travel, cells=count, segments=segments)
