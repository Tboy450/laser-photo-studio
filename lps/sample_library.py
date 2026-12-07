"""Browse a local project catalog and use Studio's existing picture/job loaders."""
from __future__ import annotations

import json
import math
import os
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from . import imaging, jobs, presets, samples


MATERIALS = ("Tin", "Slate", "Glass", "Wood", "Canvas", "Mylar", "Leather")
KINDS = {"reference": "Reference", "image": "Image input", "job": "Saved job"}
PHOTO_ONLY = {".heic", ".heif"}
CATALOG_SETTING = "project_sample_catalog"


def logo_directory(settings):
    if settings.get('studio_logo_folder'):
        return Path(settings['studio_logo_folder'])
    catalog = settings.get(CATALOG_SETTING)
    return (Path(catalog).parent if catalog else jobs.DATA_DIR) / 'Logos'


def folder_logos(settings):
    folder = logo_directory(settings)
    if not folder.is_dir():
        return []
    return [Entry(str(path), path.stem, '', 'image', path, 'Shared logos',
                  'Artwork only. Choosing it in the jig retains the selected tin’s print recipe and placement.')
            for path in sorted(folder.iterdir()) if path.is_file()
            and path.suffix.lower() in imaging.PICTURE_TYPES and path.suffix.lower() not in PHOTO_ONLY]
OPEN_HELP = {
    "reference": "Opens in your photo viewer. Your current Studio job stays open.",
    "image": "Opens the picture with your current material and its starting picture adjustments. "
             "Check the piece, size, power and speed before printing.",
    "job": "Restores the saved picture, material settings, size and placement. Studio checks the saved "
           "commands when opening. In Size, choose Set engraved width (outside marks) to resize the engraving.",
}


def saved_dimensions(doc):
    """Dimensions from the selected job.json. All sizes describe the saved plan."""
    geom = doc.get("geometry") or {}
    if not isinstance(geom, dict):
        geom = {}
    def size(box):
        if (isinstance(box, list) and len(box) == 4
                and all(type(n) in (int, float) and math.isfinite(n) for n in box)
                and box[2] >= box[0] and box[3] >= box[1]):
            return f"{box[2] - box[0]:.2f} × {box[3] - box[1]:.2f} mm"
        return "Unknown"

    piece = doc.get("piece") or {}
    stock = geom.get("piece_rect")
    if stock is None and isinstance(piece, dict):
        stock = [0, 0, piece.get("w"), piece.get("h")]
    return "\n".join((
        f"Nominal stock (saved setup): {size(stock)}",
        f"Usable face bounds after margins: {size(geom.get('usable_rect'))}",
        f"Image including padding (saved raster): {size(doc.get('picture_bbox'))}",
        f"Engraved marks (planned powered footprint): {size(doc.get('burn_bbox'))}",
    ))


def saved_recipe(doc, folder):
    material = doc.get("material")
    passes = doc.get("passes")
    if (not isinstance(material, dict) or not isinstance(passes, list) or not passes
            or not all(isinstance(p, dict) for p in passes)):
        return "Saved print settings unknown."
    picture = doc.get("editable_picture") or (doc.get("placement") and (folder / "picture.png").is_file())
    if (doc.get("grid") or not picture
            or any(p.get("kind", "rows") not in ("rows", "features") for p in passes)):
        return "Individual pass files contain the programmed settings. The material label alone cannot describe this job."
    fields = {"power", "feed", "style", "pitch", "scan_direction"}
    if material.get("style") == "layers":
        fields.add("tone_power")
    if material.get("style") == "grayscale":
        fields.add("power_min")
    if fields <= material.keys():
        try:
            recipe = presets.Material.from_dict(material)
            return (presets.describe_recipe(recipe, len(passes)) +
                    f" Saved row spacing setting: {recipe.pitch:g} mm")
        except (KeyError, ValueError, TypeError):
            pass
    return "Saved print settings unknown."


def saved_setup(path):
    doc = jobs.read_json(path)
    if not isinstance(doc, dict):
        return "Saved dimensions unavailable."
    lines = []
    piece = doc.get("piece")
    if isinstance(piece, dict) and isinstance(piece.get("name"), str):
        lines.append(f"Saved piece: {piece['name']}")
    lines += [saved_recipe(doc, Path(path).parent), saved_dimensions(doc)]
    return "\n".join(lines) or "Saved dimensions unavailable."


def local_path(value: str, directory: Path) -> Path:
    path = Path(value)
    if not value or ":" in str(path)[len(path.drive):] or path.drive.startswith("\\\\"):
        raise ValueError("Use local file paths in the sample catalog.")
    if path.anchor and not path.is_absolute():
        raise ValueError("Use a full path or a path relative to the catalog.")
    return path if path.is_absolute() else directory / path


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    material: str
    kind: str
    path: Path
    project: str
    notes: str

    def unavailable(self) -> str:
        if self.kind == "job":
            if self.path.name.lower() != "job.json":
                return "A saved job must point to its job.json."
        elif self.path.suffix.lower() not in imaging.PICTURE_TYPES:
            return "Unsupported picture type."
        elif self.kind == "image" and self.path.suffix.lower() in PHOTO_ONLY:
            return "HEIC and HEIF catalog items are reference photos."
        try:
            if not self.path.is_file():
                return "File missing or unavailable."
        except OSError:
            return "File unavailable."
        return ""


def read_catalog(path: Path) -> list[Entry]:
    path = local_path(str(path), Path.cwd())
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("entries"), list):
        raise ValueError("Expected a version 1 Studio sample catalog.")

    # Dev7 reads only entries and rejects materials it does not know. Keep those
    # entries readable while newer builds show the complete catalog.
    extra = data.get("additional_entries", [])
    if not isinstance(extra, list):
        raise ValueError("Additional catalog entries must be a list.")
    entries, ids = [], set()
    for number, row in enumerate(data["entries"] + extra, 1):
        fields = ("id", "title", "material", "kind", "path", "project", "notes")
        if not isinstance(row, dict) or any(not isinstance(row.get(key), str) for key in fields):
            raise ValueError(f"Catalog entry {number} has missing or invalid fields.")
        if not row["id"] or row["id"] in ids or not row["title"].strip():
            raise ValueError(f"Catalog entry {number} needs a unique ID and a title.")
        if row["material"] not in MATERIALS or row["kind"] not in KINDS:
            raise ValueError(f"Catalog entry {number} has an unknown material or item type.")
        ids.add(row["id"])
        values = {key: row[key] for key in fields}
        values["path"] = local_path(row["path"], path.parent)
        entries.append(Entry(**values))
    return entries


class SampleLibrary(tk.Toplevel):
    def __init__(self, app, saved_only=False, choose_artwork=None):
        super().__init__(app.root)
        self.app = app
        self.choose_artwork = choose_artwork
        self.title("Choose logo · keep this tin's settings" if choose_artwork else "Samples & Jobs")
        self.transient(app.root)
        self.geometry("760x575")
        self.minsize(560, 475)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.entries = []
        self.catalog_entries = []
        self.current = None
        self.photo = None

        box = ttk.Frame(self, padding=12)
        box.pack(fill="both", expand=True)
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Label(bar, text="Material").pack(side="left")
        self.material = ttk.Combobox(bar, values=("All materials", *MATERIALS), state="readonly", width=16)
        self.material.current(0)
        self.material.pack(side="left", padx=6)
        self.material.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.saved_only = tk.BooleanVar(value=saved_only)
        ttk.Checkbutton(bar, text="Saved jobs only", variable=self.saved_only,
                        command=self.refresh).pack(side="left")
        self.recent = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Recent jobs", variable=self.recent, command=self.refresh).pack(side="left")
        ttk.Button(bar, text="Choose catalog...", command=self.choose_catalog).pack(side="right")
        ttk.Button(bar, text="Reload", command=self.reload).pack(side="right", padx=6)
        self.catalog_label = ttk.Label(box, wraplength=700)
        self.catalog_label.pack(anchor="w", pady=6)
        search = ttk.Frame(box)
        search.pack(fill='x', pady=(0, 5))
        ttk.Label(search, text='Find artwork / project').pack(side='left')
        self.search = tk.StringVar()
        ttk.Entry(search, textvariable=self.search).pack(side='left', fill='x', expand=True, padx=6)
        self.search.trace_add('write', lambda *_: self.refresh())
        ttk.Button(search, text='Open logo folder', command=self.open_logo_folder).pack(side='right')

        listing = ttk.Frame(box)
        listing.pack(fill="both", expand=True)
        self.listing = ttk.Treeview(listing, columns=("material", "kind", "date", "availability"), show="tree headings",
                                    selectmode="browse", height=7)
        for key, title, width in (("#0", "Sample", 250), ("material", "Material", 65),
                                  ("kind", "Type", 92), ("date", "Job date", 90), ("availability", "File", 70)):
            self.listing.heading(key, text=title)
            self.listing.column(key, width=width, stretch=key == "#0")
        scroller = ttk.Scrollbar(listing, orient="vertical", command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroller.set)
        scroller.pack(side="right", fill="y")
        self.listing.pack(side="left", fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", lambda _event: self.select())

        details = ttk.Frame(box)
        details.pack(fill="x", pady=8)
        self.preview = ttk.Label(details)
        self.preview.pack(side="right", padx=(8, 0))
        self.details = tk.Text(details, height=6, wrap="word", state="disabled")
        detail_scroll = ttk.Scrollbar(details, orient="vertical", command=self.details.yview)
        detail_scroll.pack(side="right", fill="y")
        self.details.configure(yscrollcommand=detail_scroll.set)
        self.details.pack(side="left", fill="x", expand=True)

        actions = ttk.Frame(box)
        actions.pack(fill="x")
        self.open_button = ttk.Button(actions, command=self.open_entry)
        self.open_button.pack(side="left")
        ttk.Button(actions, text="Browse artwork…" if choose_artwork else "Browse for job file…",
                   command=self.browse_job).pack(side="left", padx=(6, 0))
        self.copy_button = ttk.Button(actions, text="Copy path", command=self.copy_path)
        self.copy_button.pack(side="left", padx=6)
        ttk.Button(actions, text="Close", command=self.destroy).pack(side="right")
        self.reload()

    def choose_catalog(self):
        previous = self.app.settings.get(CATALOG_SETTING)
        initialdir = str(Path(previous).parent) if previous else None
        path = filedialog.askopenfilename(parent=self, title="Choose project sample catalog", initialdir=initialdir,
                                          filetypes=[("Sample catalog", "*.json")])
        if path and self.load(path):
            settings = dict(self.app.settings, **{CATALOG_SETTING: path})
            try:
                jobs.save_settings(settings)
                self.app.settings = settings
            except OSError as exc:
                messagebox.showerror("Catalog choice could not be saved", jobs.settings_write_problem(exc), parent=self)

    def reload(self):
        self.load(self.app.settings.get(CATALOG_SETTING) or "")

    def load(self, path):
        self.catalog_entries = []
        message = "Choose the shared project catalog to browse samples."
        ok = False
        if path:
            try:
                self.catalog_entries = read_catalog(Path(path))
                message = str(path)
                ok = True
            except (OSError, ValueError) as exc:
                message = f"Catalog unavailable: {path}\n{exc}"
        self.catalog_label.configure(text=message)
        self.refresh()
        return ok

    def refresh(self):
        self.entries = (self.recent_entries() if self.recent.get() else
                        self.saved_jobs() if self.saved_only.get() else self.catalog_entries)
        if not self.saved_only.get() and not self.recent.get():
            self.entries = [*folder_logos(self.app.settings), *self.entries]
        if self.choose_artwork:
            self.entries = [entry for entry in self.entries if entry.kind in ('image', 'job')]
        if self.saved_only.get():
            self.entries = [entry for entry in self.entries if entry.kind == "job"]
        self.listing.delete(*self.listing.get_children())
        material = self.material.get()
        groups = {}
        indexed = enumerate(self.entries)
        if not self.recent.get():
            indexed = sorted(indexed, key=lambda item: (item[1].material, item[1].project.casefold(),
                                                        item[1].title.casefold()))
        for i, entry in indexed:
            query = self.search.get().casefold().split()
            words = f'{entry.title} {entry.project} {entry.material} {entry.notes}'.casefold()
            if material in ("All materials", entry.material) and all(word in words for word in query):
                parent = ""
                if not self.recent.get():
                    key = (entry.material, entry.project)
                    if key not in groups:
                        groups[key] = self.listing.insert("", "end", text=f"{entry.material} / {entry.project}",
                                                          open=True)
                    parent = groups[key]
                status = "Unavailable" if entry.unavailable() else "Present"
                date = self.job_date(entry)
                self.listing.insert(parent, "end", iid=f"item:{i}", text=entry.title,
                                    values=(entry.material, KINDS[entry.kind], date, status))
        self.select()

    def browse_job(self):
        if self.choose_artwork:
            path = filedialog.askopenfilename(parent=self, title='Choose logo artwork',
                initialdir=logo_directory(self.app.settings),
                filetypes=[('Artwork or saved Studio job', '*.png *.jpg *.jpeg *.webp *.bmp *.tif *.lpsjob job.json')])
            if path and self.choose_artwork(Path(path)):
                self.destroy()
            return
        if self.app.open_saved_job():
            self.destroy()

    def open_logo_folder(self):
        try:
            folder = logo_directory(self.app.settings)
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError as exc:
            messagebox.showerror('Logo folder', str(exc), parent=self)

    @staticmethod
    def job_date(entry):
        if entry.kind != "job" or entry.path.name != "job.json":
            return ""
        created = (jobs.read_json(entry.path, {}) or {}).get("created", "")
        return created[:10] if isinstance(created, str) and len(created) >= 10 else ""

    def saved_jobs(self):
        entries = [entry for entry in self.catalog_entries if entry.kind == "job"]
        known = {os.path.normcase(str(entry.path)) for entry in entries}
        for folder in jobs.latest_jobs(None):
            path = folder / "job.json"
            if os.path.normcase(str(path)) in known:
                continue
            doc = jobs.read_json(path, {}) or {}
            grid = doc.get("grid") or {}
            editable = doc.get("editable_picture") or doc.get("placement") and (folder / "picture.png").is_file()
            if not editable and (not grid or grid.get("kind") not in (None, "notched-strip")):
                continue
            name = doc.get("name") or "Untitled job"
            entries.append(Entry(str(path), name, self.job_material(doc), "job", path, "Local saved jobs",
                                 "Saved Studio setup. Review Check after opening."))
        return entries

    @staticmethod
    def job_material(doc):
        look = (doc.get("material") or {}).get("look")
        return {"glass": "Glass", "slate": "Slate", "pine": "Wood", "lightwood": "Wood",
                "darkwood": "Wood", "tin": "Tin", "blacktin": "Tin", "leather": "Leather"}.get(look, "")

    def recent_entries(self):
        known = {os.path.normcase(str(item.path)): item for item in self.catalog_entries if item.kind == "job"}
        entries = []
        for value in self.app.settings.get("recent_editable_jobs") or []:
            try:
                path = local_path(value, Path.cwd())
            except ValueError:
                continue
            match = known.get(os.path.normcase(str(path)))
            if match:
                entries.append(match)
                continue
            doc = jobs.read_json(path, {}) or {}
            label = self.job_material(doc)
            entries.append(Entry(str(path), doc.get("name") or path.parent.name, label, "job", path,
                                 "Recent", "Previously opened as an editable Studio job."))
        return entries

    def select(self):
        selection = self.listing.selection()
        item = selection[0] if selection else ""
        self.current = self.entries[int(item[5:])] if item.startswith("item:") else None
        self.photo = None
        self.preview.configure(image="")
        entry = self.current
        problem = entry.unavailable() if entry else ""
        text = "Select a sample to see its notes and file path."
        action = "Open sample"
        if entry:
            setup = (saved_setup(entry.path) if entry.kind == "job" and not problem else
                     "Print size unknown from this file. See the project notes for any documented measurements."
                     if entry.kind != "job" else "")
            guidance = OPEN_HELP[entry.kind]
            if entry.kind == "job" and not problem and (jobs.read_json(entry.path, {}) or {}).get("grid"):
                guidance = ("Restores the saved test grid and placement. Use Material to edit the grid and "
                            "Size to review the piece and job zero. Check lists the verified output.")
            text = "\n".join(filter(None, (problem, guidance, setup,
                                          entry.project, entry.notes, str(entry.path))))
            action = {"reference": "View reference photo", "image": "Open source artwork",
                      "job": "Open editable job"}[entry.kind]
            thumb = entry.path
            if entry.kind == 'job':
                from .picture_jobs import contained
                info = (jobs.read_json(entry.path, {}) or {}).get('editable_picture') or {}
                try:
                    thumb = contained(entry.path.parent, info.get('file', 'picture.png'))
                except (ValueError, TypeError):
                    thumb = entry.path
            if not problem and thumb.suffix.lower() not in (*PHOTO_ONLY, '.json'):
                try:
                    picture = samples.thumbnail(thumb, (172, 118))
                    self.photo = ImageTk.PhotoImage(picture)
                    self.preview.configure(image=self.photo)
                except (OSError, ValueError, RuntimeError):
                    text += "\nPreview unavailable."
            if self.choose_artwork:
                action = 'Use this artwork'
                text = ('Changes the selected tin’s artwork only. Its power, speed, row spacing, print style, '
                        'picture adjustments, round stock and placement stay in use. Review the new preview.\n\n' + text)
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.yview_moveto(0)
        self.details.configure(state="disabled")
        self.open_button.configure(text=action, state="normal" if entry and not problem else "disabled")
        self.copy_button.configure(state="normal" if entry else "disabled")

    def copy_path(self):
        if self.current:
            self.clipboard_clear()
            self.clipboard_append(str(self.current.path))

    def open_entry(self):
        entry = self.current
        if entry is None:
            return
        problem = entry.unavailable()
        if problem:
            messagebox.showerror("Sample unavailable", problem, parent=self)
            self.refresh()
            return
        if self.choose_artwork:
            if self.choose_artwork(entry.path):
                self.destroy()
            return
        if entry.kind == "reference":
            try:
                os.startfile(str(entry.path))
            except OSError as exc:
                messagebox.showerror("Couldn't open the reference", str(exc), parent=self)
        elif self.app._picture_job_in_use():
            messagebox.showinfo("Studio is busy", "Finish the active operation before loading a sample.", parent=self)
        elif entry.kind == "image":
            self.app.open_picture(entry.path)
        elif self.app.open_saved_job(entry.path):
            self.destroy()
