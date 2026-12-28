"""A local jig plan refers to checked Studio jobs. No controller is acquired here."""
from __future__ import annotations

import copy
import json
import math
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from PIL import Image

from . import imaging, job_package, jobs, picture_jobs, planner, tinjig, verify


def command_digest(job):
    body = [[p.key, p.commands] for p in job.passes]
    return hashlib.sha256(json.dumps(body, separators=(",", ":")).encode()).hexdigest()


def revised_layer(layer, *, artwork=None, width=None):
    """Save a new ordinary source job; changing art never adopts another job's recipe."""
    raw, _, source, _, look, placement, provenance = layer.read()
    position = dict(placement)
    extra_source = dict(original_job=layer.path, original_sha256=layer.digest)
    name = source.name
    if artwork is not None:
        path = Path(artwork)
        if path.name.lower() == 'job.json' or path.suffix.lower() == '.lpsjob':
            picked = job_package.import_job(path) if path.suffix.lower() == '.lpsjob' else path
            raw = picture_jobs.read(picked)[0]
        else:
            raw = imaging.load_picture(path)
        name = path.parent.name if path.name.lower() == 'job.json' else path.stem
        extra_source.update(original_picture=str(path.resolve()), original_picture_sha256=jobs.sha256(path))
        position.update(fit='whole', art_w=source.geom.art_w)
    if width is not None:
        if not math.isfinite(width) or width <= 0:
            raise ValueError('Enter an image width greater than zero.')
        position.update(fit='whole', art_w=width)
    job = planner.compile_job(planner.build_job(raw, source.material,
        planner.Placement(copy.deepcopy(source.piece), **position), look, name=name,
        legacy_round_margins=True))
    if width is not None and abs(job.geom.art_w - width) > source.material.pitch / 2 + 1e-6:
        raise ValueError(f'The usable face limits this image to {job.geom.art_w:.2f} mm wide. '
                         'The requested width was not applied.')
    report = verify.verify_job(job)
    if not report['ok'] or not report['locations']:
        raise ValueError(verify.summary_text(report))
    folder = jobs.save_job(job, report, picture=raw, extra=dict(placement=position, look=look,
        keep_proportions=True, image_perimeter_border_mm=provenance['image_perimeter_border_mm'],
        pair_check_required=provenance.get('pair_check_required', False), source_provenance=extra_source))
    return Layer.checked(folder, card=source.piece.get('shape') != 'circle')


def rotated_placement(source, placement, rotation, slot):
    dx, dy = placement.get("dx", 0), placement.get("dy", 0)
    for _ in range(rotation):
        dx, dy = dy, -dx
    result = dict(placement, dx=dx, dy=dy)
    if rotation % 2 and placement.get("art_w"):
        if placement["fit"] in ("whole", "art-exact", "saved-whole"):
            result["art_w"] = source.geom.art_h
        elif placement["fit"] == "marks":
            bounds = source.burn_bbox()
            result["art_w"] = bounds[3] - bounds[1]
    return result


def turned_picture(raw, cells, size, pitch, turn, blank):
    """The picture turned about its middle (degrees counter-clockwise) onto a canvas of size cells, at the same scale."""
    (cols, rows), (wide, high) = cells, size
    kx, ky = raw.width / cols, raw.height / rows
    k = min(16, max(1, math.ceil(max(kx, ky) - 1e-9)))
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    move = (kx * c / k, -kx * s / k, kx * (cols - wide * c + high * s) / 2,
            ky * s / k, ky * c / k, ky * (rows - wide * s - high * c) / 2)

    def turned(im, how, fill):
        return im.transform((wide * k, high * k), Image.Transform.AFFINE, move, how, fillcolor=fill)
    if "A" in raw.getbands() or "transparency" in raw.info:
        full = raw.convert("RGBA")
        solid = Image.new("RGBA", full.size, (blank,) * 3 + (255,))
        solid.alpha_composite(full)
        out = turned(solid.convert("RGB"), Image.Resampling.BICUBIC, (blank,) * 3)
        out.putalpha(turned(full.getchannel("A"), Image.Resampling.BILINEAR, 0))
        return out
    flat = raw if raw.mode == "L" else raw.convert("RGB")
    return turned(flat, Image.Resampling.BICUBIC, blank if flat.mode == "L" else (blank,) * 3)


def placed_artwork(layout, index, raw, source, look, placement):
    """One pocket's picture, piece and placement: quarter turns first, then a card's own small turn."""
    slot, rotation, g = layout.slots[index], layout.rotation(index), source.geom
    image = imaging.orient(raw, rotation, False)
    where = rotated_placement(source, placement, rotation, slot)
    cells = (g.rows, g.cols) if rotation % 2 else (g.cols, g.rows)
    turn = slot.image_turn
    if not turn:
        return image, source.piece, where, cells
    if where.get("fit") != "whole" or source.piece.get("keepouts"):
        raise ValueError("This picture can't be turned. Set its size as an ordinary whole picture without keep-out areas.")
    card = tinjig.card_piece(*layout.card, slot.tilt)
    piece = dict(source.piece, w=card["w"], h=card["h"], outline=card["outline"])
    x0, y0, x1, y1 = planner.usable_rect(piece)
    c, s = abs(math.cos(math.radians(turn))), abs(math.sin(math.radians(turn)))

    def room(n, other, usable):                     # an even number of cells more, so nothing moves by half a cell
        more = 2 * math.ceil((n * c + other * s - n) / 2 - 1e-9)
        while more and (n + more) * g.pitch > usable:
            more -= 2
        while (n + more) * g.pitch > usable + 1e-9:
            more -= 2
        return n + more
    size = room(cells[0], cells[1], x1 - x0), room(cells[1], cells[0], y1 - y0)
    blank = 0 if look.get("negative", source.material.negative) else 255
    image = turned_picture(image, cells, size, g.pitch, turn, blank)
    dx, dy = where.get("dx", 0), where.get("dy", 0)
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    where.update(art_w=size[0] * g.pitch, dx=dx * c - dy * s, dy=dx * s + dy * c)
    return image, piece, where, size


@dataclass(frozen=True)
class Layer:
    path: str
    digest: str
    name: str

    @classmethod
    def checked(cls, path, card=False):
        path = Path(path).resolve()
        if path.is_dir():
            path /= "job.json"
        folder = job_package.import_job(path) if path.suffix.lower() == ".lpsjob" else path
        if folder.name.lower() != "job.json":
            raise ValueError("Select a Studio .lpsjob or job.json.")
        _, _, job, _, _, _, provenance = picture_jobs.read(folder)
        if provenance.get("jig_reference"):
            raise ValueError("Assign the original layer job. This copy has already been placed in a jig.")
        if card and (job.piece.get("shape") == "circle" or not job.piece.get("outline")):
            raise ValueError("Choose a job made for this card shape.")
        if not card and job.piece.get("shape") != "circle":
            raise ValueError("Choose a job with a round tin in Size.")
        return cls(str(path), jobs.sha256(path), job.name)

    def read(self):
        path = Path(self.path)
        if jobs.sha256(path) != self.digest:
            raise ValueError(f"{self.name} changed on disk. Remove and add the intended version.")
        return picture_jobs.read(job_package.import_job(path) if path.suffix.lower() == ".lpsjob" else path)

    def verify_files(self):
        path = Path(self.path)
        if jobs.sha256(path) != self.digest:
            raise ValueError(f"{self.name} changed. Assign the revised layer and check the pocket again.")
        if path.suffix.lower() == ".lpsjob":
            return  # The verified picture and passes are all in the hashed archive.
        doc = json.loads(path.read_text(encoding="utf-8"))
        image = doc.get("editable_picture", {})
        if not image.get("sha256"):
            self.read()
            return
        for record in (image, *doc["passes"]):
            if jobs.sha256(picture_jobs.contained(path.parent, record["file"])) != record["sha256"]:
                raise ValueError(f"A saved file in {self.name} changed. Check the original job.")


@dataclass
class Project:
    layout: tinjig.Layout
    layers: dict[int, list[Layer]] = field(default_factory=dict)

    def save(self, path):
        jobs.write_json(path, dict(version=1, layout=self.layout.to_dict(),
                                   layers={str(i): [vars(item) for item in layers]
                                           for i, layers in self.layers.items()}))

    @classmethod
    def read(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if set(data) != {"version", "layout", "layers"} or data["version"] != 1:
            raise ValueError("Unsupported tin jig file.")
        layout = tinjig.Layout.from_dict(data["layout"])
        layers = {}
        for key, items in data["layers"].items():
            i = int(key)
            if str(i) != key or not 0 <= i < len(layout.slots):
                raise ValueError("A layer refers to a missing pocket.")
            layers[i] = [Layer(**v) for v in items]
        return cls(layout, layers)

    def check(self, index, read=Layer.read):
        layers = self.layers.get(index, [])
        if not layers:
            raise ValueError("Assign a checked Studio job to this pocket first.")
        checked = []
        for item in layers:
            raw, _, source, _, look, placement, provenance = read(item)
            slot = self.layout.slots[index]
            if slot.circle_border:
                provenance = dict(provenance, image_perimeter_border_mm=slot.circle_border)
            rotation = self.layout.rotation(index)
            image, own_piece, positioned, expected = placed_artwork(self.layout, index, raw, source, look, placement)
            piece = tinjig.tin_piece(self.layout, index, own_piece)
            job = planner.build_job(image, source.material, planner.Placement(piece, **positioned), look,
                                    name=f"Pocket {index + 1} - {source.name}", legacy_round_margins=True)
            if (job.geom.cols, job.geom.rows) != expected:
                raise ValueError("Turning this image changes its raster size. Review its rotated size in Studio first.")
            if not rotation and not slot.image_turn and (len(job.passes) != len(source.passes) or any(
                    not np.array_equal(a.cells, b.cells) for a, b in zip(job.passes, source.passes))):
                raise ValueError("The aligned print did not retain its original burn map. The print was not prepared.")
            planner.compile_job(job)
            report = verify.verify_job(job)
            if not report["ok"] or not report["locations"]:
                raise ValueError(f"Pocket {index + 1}: {verify.summary_text(report)}")
            if checked:
                differences = picture_jobs.registration_conflicts(checked[0][0], job)
                if differences:
                    raise ValueError("Layers do not register. " + " ".join(differences))
            checked.append((job, report, provenance))
        return checked

    def placement_key(self, index, *, legacy_alignment=False):
        slot = self.layout.slots[index]
        values = [self.layout.zero, self.layout.centre(index), self.layout.rotation(index),
                  slot.enabled, slot.done, [vars(item) for item in self.layers.get(index, [])]]
        if slot.image_dx or slot.image_dy:
            values.append([slot.image_dx, slot.image_dy])
            if not legacy_alignment:
                values.append("rigid-print-alignment-v1")
        if slot.circle_border:
            values.append(slot.circle_border)
        if self.layout.card:
            values.append([list(self.layout.card), slot.tilt])
            if slot.image_turn:
                values.append(["artwork-turn-v1", slot.image_turn])
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()

    def prepare(self, path, index, layer_number, *, run_list=None):
        if self.layout.slots[index].done:
            raise ValueError("This pocket is marked complete.")
        if self.read(path).placement_key(index) != self.placement_key(index):
            raise ValueError("Save the jig before preparing this pocket.")
        originals = {item: item.read() for item in self.layers[index]}
        job, report, provenance = self.check(index, originals.__getitem__)[layer_number]
        x, y, u, v = report["travel"]
        tw, th = tinjig.CONTROLLER_TRAVEL
        if max(0,u)-min(0,x) > tw or max(0,v)-min(0,y) > th:
            raise ValueError("This pocket exceeds controller travel from jig zero. Adjust Layout.")
        layer = self.layers[index][layer_number]
        raw, _, source, _, look, placement, _ = originals[layer]
        layout = self.layout
        image, _, positioned, _ = placed_artwork(layout, index, raw, source, look, placement)
        datum = [layout.zero, layout.rows, layout.cols, layout.pitch_x, layout.pitch_y, layout.stagger_x]
        ref = dict(file=str(Path(path).resolve()), pocket=index, key=self.placement_key(index), datum=datum,
                   layer=layer_number, commands=command_digest(job))
        if run_list is not None:
            ref.update(run_list=run_list, layer_digest=layer.digest)
        return jobs.save_job(job, report, picture=image, extra=dict(
            placement=positioned, look=look,
            keep_proportions=provenance["keep_proportions"],
            image_perimeter_border_mm=provenance["image_perimeter_border_mm"],
            pair_check_required=bool(provenance.get("pair_check_required") and len(self.layers[index]) < 2),
            source_provenance=dict(original_job=layer.path, original_sha256=layer.digest),
            jig_reference=ref))

    def neighbouring_pockets(self, index, diameter):
        """Occupied-space warning assumes other enabled pockets carry the same outside diameter."""
        here = self.layout.centre(index)
        if self.layout.card:
            w, h = self.layout.card[:2]
            return [i + 1 for i in self.layout.enabled() if i != index
                    and abs(here[0] - self.layout.centre(i)[0]) < w and abs(here[1] - self.layout.centre(i)[1]) < h]
        return [i + 1 for i in self.layout.enabled() if i != index
                and math.dist(here, self.layout.centre(i)) < diameter - 1e-7]


def same_datum(a, b):
    """Save As alone does not change a jig frame. Different setups still do."""
    if not a.get('datum') or a.get('datum') != b.get('datum'):
        return False
    if a.get('file') == b.get('file'):
        return True
    try:
        left, right = Project.read(a['file']), Project.read(b['file'])
        layouts = [left.layout.to_dict(), right.layout.to_dict()]
        for layout in layouts:
            for slot in layout['slots']:
                for key in ('image_dx', 'image_dy', 'circle_border', 'tilt', 'image_turn'):
                    slot.pop(key, None)
        # Print nudges change the toolpath, not the physical shared datum.
        # Placement/command checks still invalidate their individual frames.
        return layouts[0] == layouts[1] and left.layers == right.layers
    except (OSError, ValueError, KeyError, TypeError):
        return False


def validate_placement(ref, job, window=None, resume_folder=None):
    path, index = Path(ref["file"]), ref["pocket"]
    project = Project.read(path)
    def matches(project):
        return (project.placement_key(index) == ref["key"] or
                (resume_folder is not None and
                 project.placement_key(index, legacy_alignment=True) == ref["key"]))
    if (window is not None and window.winfo_exists() and window.file == path and
            not matches(window.project)):
        raise ValueError("This pocket has changed in the jig editor. Save and reopen the selected layer in Check.")
    if not matches(project):
        raise ValueError("The saved pocket changed. Open its current layer from Tin jig.")
    if "run_list" in ref:
        from .jig_runlist import check_row
        check_row(ref, project, resume_folder)
    for layer in project.layers[index]:
        layer.verify_files()
    if command_digest(job) != ref["commands"]:
        raise ValueError("The checked commands differ from the saved pocket. Update the source layer in Tin jig.")


def preview_artwork_shift(ref, job, window=None):
    """Rebuild a proposed artwork-only change using the saved pocket and layer."""
    path, index = Path(ref["file"]), ref["pocket"]
    project = Project.read(path)
    if window is not None and window.winfo_exists() and window.file == path and window.dirty:
        raise ValueError("Save your edits in Flush tin jig before applying this artwork offset.")
    slot = project.layout.slots[index]
    if slot.done or not slot.enabled or len(project.layers.get(index, [])) != 1:
        raise ValueError("This shortcut is available for an unfinished pocket with one assigned layer. Review the pocket in Flush tin jig.")
    original = project.check(index)[0][0]
    validate_placement(ref, original, window)
    for run_file in jobs.JOBS_DIR.glob("*/run.json"):
        prior = (jobs.read_json(run_file.parent / "job.json", {}) or {}).get("jig_reference") or {}
        run = jobs.read_json(run_file, {}) or {}
        if prior.get("file") == ref["file"] and prior.get("pocket") == index and run.get("demo") is not True:
            raise ValueError("This pocket has a recorded run. Review its history before changing its alignment.")

    dx = round(job.geom.x0 - original.geom.x0, 6)
    dy = round(job.geom.yt - original.geom.yt, 6)
    if not (dx or dy):
        raise ValueError("Only an artwork position change can be applied here. Review the edited settings in Flush tin jig.")
    updated = copy.deepcopy(project)
    moved = updated.layout.slots[index]
    moved.image_dx = round(slot.image_dx + dx, 6)
    moved.image_dy = round(slot.image_dy + dy, 6)
    candidate, report, _ = updated.check(index)[0]
    x0, y0, x1, y1 = report["travel"]
    tw, th = tinjig.CONTROLLER_TRAVEL
    if max(0, x1) - min(0, x0) > tw or max(0, y1) - min(0, y0) > th:
        raise ValueError("This artwork shift exceeds the controller travel from jig zero.")
    if (candidate.material != job.material or json.dumps(original.piece, sort_keys=True) != json.dumps(job.piece, sort_keys=True)
            or command_digest(candidate) != command_digest(job)):
        raise ValueError("The edit also changes the print setup. Review the job in Flush tin jig.")
    if any(not np.array_equal(a.cells, b.cells) for a, b in zip(candidate.passes, original.passes)):
        raise ValueError("This artwork shift changes the verified marks. Check the usable lid face before applying it.")
    return project, updated, dx, dy
