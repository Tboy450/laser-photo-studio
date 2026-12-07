"""One detached run of the already checked, positioned layers of a saved jig.

No second placement or rasterization path: each pass body is copied byte for byte
from the ordinary prepared pocket job. The normal sender owns pause/recovery.
"""
from datetime import datetime
from pathlib import Path
import shutil
from uuid import uuid4

import math

from . import __version__, jobs, tinjig, row_recipe, recovery, eta, position_memory
from .jig_project import Project
from .jig_runlist import RunList


def same_xy(a, b, tolerance=.011):
    return bool(a and b and len(a) >= 2 and len(b) >= 2 and math.dist(a[:2], b[:2]) <= tolerance)


def resume_problem(state, live=None):
    """A sent endpoint cannot establish either the next row or the shared zero."""
    stop = state.get('resume') or {}
    journal = state.get('position_record') or {}
    idle = journal.get('last_idle') or {}
    if (state.get('phase') != 'stopped' or not stop.get('jig_clean_stop')
            or not stop.get('kept_position') or journal.get('reset') or journal.get('in_flight')
            or journal.get('coordinate_uncertain') or not same_xy(idle.get('wco'), state.get('jig_frame'))
            or not idle.get('mpos') or not same_xy(idle.get('wpos'), stop.get('expected_start'))):
        return ('The original shared jig zero and executed row could not be verified. '
                'This run cannot safely resume. Keep the run record and use a freshly aligned setup for a new print.')
    if live is not None and not position_memory.matches(live, idle):
        return ('The head or shared jig zero differs from the verified stop. '
                'Resume is unavailable. Check the original physical setup.')
    return ''


def combined_rows(folder, passes):
    """Scan the whole layout top-to-bottom, then left-to-right at equal Y.

    Keep each checked row's exact coordinates/run-up/recipe. Fractional placement
    offsets are never snapped to a new global grid. Transfers begin laser-off.
    """
    rows = []
    for source, p in enumerate(passes):
        if p['kind'] != 'rows':
            raise ValueError('Whole-layout raster requires raster rows; this layer uses another path type.')
        body = jobs.read_body(Path(folder) / p['file'])
        heads = row_recipe.heads(body)
        if not heads or heads[0][0] != 0:
            raise ValueError('Could not identify every checked raster row.')
        for n, (start, y) in enumerate(heads):
            end = heads[n+1][0] if n+1 < len(heads) else len(body)
            block = body[start:end]
            if block[-1] != 'M5 S0':
                raise ValueError('Raster row does not end laser-off.')
            x, _ = recovery.xy(block[1])
            rows.append((y, x, source, n, block))
    rows.sort(key=lambda r: (-r[0], r[1], r[2], r[3]))
    commands, schedule = [], []
    for y, x, source, n, block in rows:
        schedule.append(dict(start=len(commands), source=source, row=n, x=x, y=y))
        commands.extend(block)
    return commands, schedule


def prepare(batch):
    project = Project.read(batch.jig)
    records = batch.records()
    selected = []
    for i, row in enumerate(batch.entries):
        status = batch.status(i, project, records)
        if status in ('Finished', 'Skipped'):
            continue
        if status not in ('Ready', 'Waiting for earlier layer'):
            raise ValueError(f'Tin {row.pocket+1}: {status}. Resume its interrupted run before starting another batch.')
        selected.append(i)
    if not selected:
        raise ValueError('All assigned tins in this batch are finished or skipped. Use New batch for fresh tins.')
    if len({batch.entries[i].pocket for i in selected}) != len(selected):
        raise ValueError('This whole-layout raster needs one layer per tin. Select the intended layer before combining.')
    folder = jobs.JOBS_DIR / f'{datetime.now():%Y-%m-%d_%H%M%S}_Jig-{uuid4().hex[:8]}'
    (folder / 'passes').mkdir(parents=True)
    (folder / 'photos').mkdir()
    passes, entries, docs = [], [], []
    for i in selected:
        row = batch.entries[i]
        child = project.prepare(batch.jig, row.pocket, row.layer, run_list=batch.tag(i))
        doc = jobs.read_json(child / 'job.json')
        if len(doc['passes']) != 1:
            raise ValueError('Whole-layout raster currently needs one raster pass per tin; separate layered recipes must be reviewed first.')
        if doc.get('pair_check_required'):
            raise ValueError(f'Tin {row.pocket+1} still needs its matching layer checked.')
        indices = []
        for p in doc['passes']:
            target = f'passes/{len(passes)+1:03d} Tin {row.pocket+1}.nc'
            shutil.copyfile(child / p['file'], folder / target)
            if jobs.sha256(folder / target) != p['sha256']:
                raise ValueError('A prepared pass changed while it was copied.')
            indices.append(len(passes))
            passes.append(dict(p, file=target, title=f"Tin {row.pocket+1} · {p['title']}",
                               key=f'T{row.pocket+1}L{row.layer+1}-{p["key"]}',
                               recipe=doc['material'], geometry=doc['geometry']))
        entries.append(dict(row=i, pocket=row.pocket, layer=row.layer, name=row.name, digest=row.digest,
                            key=project.placement_key(row.pocket), folder=str(child),
                            sha256=jobs.sha256(child / 'job.json'), passes=indices))
        docs.append(doc)
    bounds = [min(d['travel'][0] for d in docs), min(d['travel'][1] for d in docs),
              max(d['travel'][2] for d in docs), max(d['travel'][3] for d in docs)]
    width, height = tinjig.CONTROLLER_TRAVEL
    if max(0, bounds[2])-min(0, bounds[0]) > width or max(0, bounds[3])-min(0, bounds[1]) > height:
        raise ValueError('The whole jig exceeds controller travel from the shared zero.')
    body, schedule = combined_rows(folder, passes)
    combined = folder/'passes/Combined jig raster.nc'
    combined.write_text('\n'.join(['; Whole-layout raster; exact positioned row blocks', 'M5 S0',
        'G21 G90 G94 G54', jobs.BEGIN] + body + [jobs.END, 'M5 S0'])+'\n', encoding='ascii')
    original_passes = passes
    seconds = sum(eta.components(body).values())
    passes = [dict(key='JIG',title='Whole jig raster',explain='All aligned artwork in one raster scan',
        file='passes/Combined jig raster.nc',sha256=jobs.sha256(combined),commands=len(body),
        est_s=seconds,cells=sum(p['cells'] for p in original_passes),kind='rows')]
    for e in entries:
        e['source_passes'], e['passes'] = e['passes'], [0]
    ref = dict(file=str(batch.jig), run_list=str(batch.file), batch=batch.batch, entries=entries,
               datum=docs[0]['jig_reference']['datum'])
    out = dict(app='Laser Photo Studio', version=__version__, created=datetime.now().isoformat(timespec='seconds'),
               name=f'Jig · {len({e["pocket"] for e in entries})} tins · {batch.jig.stem}',
               material=dict(docs[0]['material'], name='Jig: individual saved recipes'),
               passes=passes, verified=True, travel=bounds,
               envelope=[min(0,bounds[0])-1, min(0,bounds[1])-1, max(0,bounds[2])+1, max(0,bounds[3])+1],
               est_s=seconds, jig_batch=ref, jig_source_passes=original_passes, jig_rows=schedule,
               origin='the unchanged shared jig zero',
               geometry_note='Each pass retains its own exact grid; there is no common resampled canvas.')
    jobs.write_json(folder / 'job.json', out)
    shutil.copyfile(batch.jig, folder / 'aligned-jig.lpsjig')
    (folder / 'README.txt').write_text(review(out) + '\n\nOpen the saved jig for editing. '
        'This run contains exact copies of its checked pocket commands. History resumes this same run.\n', encoding='utf-8')
    validate(folder)
    return folder


def review(doc):
    ref = doc['jig_batch']
    lines = ['One combined raster scans the whole aligned layout, top to bottom and left to right.',
             'All positions are relative to the same shared zero; no re-zeroing between tins.', '']
    for e in ref['entries']:
        child = jobs.read_json(Path(e['folder']) / 'job.json')
        m, g = child['material'], child['geometry']
        lines.append(f"Tin {e['pocket']+1}, layer {e['layer']+1}: {e['name']}\n"
                     f"  {m['power']/10:g}% · {m['feed']} mm/min · {m['pitch']:g} mm · {m['style']} · {m['scan_direction']}\n"
                     f"  Image origin X {g['x0']:.4f}, top Y {g['yt']:.4f} mm; {g['cols']} × {g['rows']} cells.")
    x,y,u,v = doc['travel']
    lines += ['', f'Full travel including shared zero: X {min(0,x):.2f} to {max(0,u):.2f}, '
                    f'Y {min(0,y):.2f} to {max(0,v):.2f} mm.',
              'Confirm every tin is aligned and the full travel clears the work and cords. '
              'Pause/Resume applies to the whole run. A stop or fault stops the remaining tins too.']
    return '\n'.join(lines)


def validate(folder, window=None, resume=False):
    """Recheck assignments, immutable sources and exact pass copies before any send."""
    folder = Path(folder)
    doc = jobs.read_json(folder / 'job.json', {}) or {}
    ref = doc['jig_batch']
    batch = RunList.read(ref['run_list'])
    project = Project.read(ref['file'])
    if batch.batch != ref['batch'] or str(batch.jig) != ref['file']:
        raise ValueError('The jig batch changed since review.')
    records = batch.records()
    if resume:
        records = {i: record for i, record in records.items() if record[1].resolve() != folder.resolve()}
    indices = []
    for e in ref['entries']:
        row = batch.entries[e['row']]
        if (row.pocket, row.layer, row.digest) != (e['pocket'], e['layer'], e['digest']):
            raise ValueError('A batch assignment changed since review.')
        if project.placement_key(e['pocket']) != e['key']:
            raise ValueError(f"Tin {e['pocket']+1} placement changed. Prepare the jig again.")
        if (window is not None and window.winfo_exists() and window.file == batch.jig
                and window.project.placement_key(e['pocket']) != e['key']):
            raise ValueError('The open jig contains newer placement changes. Save and review it again.')
        if batch.status(e['row'], project, records) not in ('Ready', 'Waiting for earlier layer'):
            raise ValueError(f"Tin {e['pocket']+1} already has a run. Review History instead of repeating it.")
        for layer in project.layers[e['pocket']]:
            layer.verify_files()
        child = Path(e['folder'])
        if jobs.sha256(child / 'job.json') != e['sha256']:
            raise ValueError('The checked pocket record changed.')
        original = jobs.read_json(child / 'job.json')
        source_indices = e.get('source_passes', e['passes'])
        source_passes = doc.get('jig_source_passes', doc['passes'])
        if len(source_indices) != len(original['passes']):
            raise ValueError('The jig pass list differs from its checked pocket.')
        for i, p in zip(source_indices, original['passes']):
            actual = source_passes[i]
            if (actual['sha256'] != p['sha256'] or jobs.sha256(folder / actual['file']) != p['sha256']
                    or jobs.sha256(child / p['file']) != p['sha256']):
                raise ValueError('Jig commands differ from the checked pocket commands.')
            indices.append(i)
    if indices != list(range(len(doc.get('jig_source_passes', doc['passes'])))):
        raise ValueError('The jig has missing, repeated or out-of-order passes.')
    if 'jig_source_passes' in doc:
        body, schedule = combined_rows(folder, doc['jig_source_passes'])
        if (len(doc['passes']) != 1 or jobs.read_body(folder/doc['passes'][0]['file']) != body
                or jobs.sha256(folder/doc['passes'][0]['file']) != doc['passes'][0]['sha256']
                or doc['jig_rows'] != schedule):
            raise ValueError('Combined raster differs from the exact checked row blocks.')
    return doc
