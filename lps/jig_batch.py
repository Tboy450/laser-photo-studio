"""One detached run of the already checked, positioned layers of a saved jig.

No second placement or rasterization path: each pass body is copied byte for byte
from the ordinary prepared pocket job. The normal sender owns pause/recovery.
"""
from datetime import datetime
from pathlib import Path
import shutil
from uuid import uuid4

import math

from . import __version__, jobs, tinjig, row_recipe, recovery, eta, planner
from .jig_project import Project
from .jig_runlist import RunList


def same_xy(a, b, tolerance=.011):
    return bool(a and b and len(a) >= 2 and len(b) >= 2 and math.dist(a[:2], b[:2]) <= tolerance)


def resume_problem(state, live=None):
    """Compare the laser's own numbers with this run's record: restart, shared zero, head at the stop point.

    How the run ended is never a reason to refuse. Whether the tins stayed put is the operator's confirmation.
    """
    stop = state.get('resume') or {}
    journal = state.get('position_record') or {}
    idle = journal.get('last_idle') or {}
    frame, point = state.get('jig_frame'), stop.get('expected_start')
    if not point:
        return 'This run has no saved stop point to resume from.'
    if journal.get('reset'):
        return 'The laser restarted during this run, so its zero was lost. Set the shared zero again before a new print.'
    if journal.get('coordinate_uncertain') or not frame or not same_xy(idle.get('wco'), frame):
        return "This run's shared jig zero was not recorded, so it cannot be compared with the laser's zero now."
    if live is None:
        return ''
    if not live.idle_off:
        return 'Wait for the laser to be Idle with the beam off.'
    if not live.wco or not live.wpos:
        return "Waiting for the laser to report its zero and position."
    if not same_xy(live.wco, frame):
        return (f'The jig zero moved: X {live.wco[0]:.3f}, Y {live.wco[1]:.3f} now, '
                f'X {frame[0]:.3f}, Y {frame[1]:.3f} when this print started.')
    if not same_xy(live.wpos, point):
        return (f'The head is at X {live.wpos[0]:.3f}, Y {live.wpos[1]:.3f}. '
                f'The stop point is X {point[0]:.3f}, Y {point[1]:.3f}.')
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


def card_rows(folder, passes, lines):
    """Card jigs: cards side by side share scan lines, so the head crosses to the next card without stopping.

    `lines[k]` is the layout row of pass k. The leftmost card of a layout row keeps its exact lines; the others move
    up or down by at most half a line to meet them. Marks, X positions, power and speed are never changed. The laser
    stays off over the gap, which uses that card's own blank-gap travel. Cards that cannot share a line (another line
    spacing, or not left to right only) keep their own separate rows.
    """
    cards = {}
    for source, p in enumerate(passes):
        if p['kind'] != 'rows':
            raise ValueError('Whole-layout raster requires raster rows; this layer uses another path type.')
        body = jobs.read_body(Path(folder) / p['file'])
        heads = row_recipe.heads(body)
        if not heads or heads[0][0] != 0:
            raise ValueError('Could not identify every checked raster row.')
        blocks = []
        for n, (start, y) in enumerate(heads):
            block = body[start:heads[n+1][0] if n+1 < len(heads) else len(body)]
            if block[-1] != 'M5 S0':
                raise ValueError('Raster row does not end laser-off.')
            blocks.append((n, y, block))
        cards.setdefault(lines[source], []).append((p['geometry']['x0'], source, blocks))
    rows = []       # (y, x, parts), each part (source, row number, commands)
    for members in cards.values():
        members.sort(key=lambda c: c[:2])
        first = passes[members[0][1]]
        top, pitch = first['geometry']['yt'] - first['geometry']['y_pitch'] / 2, first['geometry']['y_pitch']
        shared = {}
        for k, (_, source, blocks) in enumerate(members):
            p = passes[source]
            joins = all(q['recipe'].get('scan_direction') == 'forward' and q['geometry']['y_pitch'] == pitch
                        for q in (first, p))
            for n, y, block in blocks:
                line = round((top - y) / pitch)
                if joins and k:
                    old, y = y, round(top - line * pitch, 3)
                    if abs(y - old) > pitch / 2 + .002:
                        raise ValueError('A shared scan line is more than half a line away.')
                    block = [at_y(cmd, y) for cmd in block]
                shared.setdefault(line if joins else (source, n), []).append((source, n, y, block))
        for parts in shared.values():
            merged = []
            for source, n, y, block in parts:
                x, _ = recovery.xy(block[1])
                bridge = crossing(merged[-1][2][-1][2], block, y, passes[source]['recipe']) if merged else None
                if bridge is None:
                    merged.append((y, x, [(source, n, block)]))
                    continue
                parts_so_far = merged[-1][2]
                last_source, last_n, last = parts_so_far[-1]
                parts_so_far[-1] = (last_source, last_n, last[:-2])
                parts_so_far.append((source, n, bridge + block[4:]))
            rows.extend(merged)
    rows.sort(key=lambda r: (-r[0], r[1], r[2][0][:2]))
    commands, schedule = [], []
    for y, x, parts in rows:
        for source, n, block in parts:
            schedule.append(dict(start=len(commands), source=source, row=n, x=x, y=y))
            commands.extend(block)
    return commands, schedule


def at_y(cmd, y):
    m = recovery.MOVE.fullmatch(cmd)
    return f'G1 X{m[1]} Y{planner.fmt(y)} F{m[3]} S{m[4]}' if m else cmd


def crossing(left, right, y, recipe):
    """Laser-off moves from the last mark of `left` to the first mark of `right`, or None if they cannot be joined."""
    out, end = recovery.MOVE.fullmatch(left[-2]), recovery.MOVE.fullmatch(left[-3])
    lead = recovery.MOVE.fullmatch(right[3])
    if not (out and end and lead) or int(out[4]) or int(lead[4]) or not int(end[4]):
        return None
    x0, x1, feed = float(end[1]), float(lead[1]), int(lead[3])
    guard = max(.5, float(recipe['blank_guard_mm']))
    if x1 - x0 < 2 * guard or int(out[3]) != feed:
        return None
    moves = (planner.blank_gap_moves(x0, x1, feed, int(recipe['blank_feed'] or recipe['row_feed']), guard,
                                     float(recipe['blank_min_fast_mm'])) if recipe['fast_blank_gaps'] else [(x1, feed)])
    return [f'G1 X{planner.fmt(x)} Y{planner.fmt(y)} F{int(f)} S0' for x, f in moves]


def joined(folder, doc, project):
    """The combined commands, by the rule this run was built with (older card runs keep their separate rows)."""
    passes = doc['jig_source_passes']
    if not doc.get('jig_shared_lines'):
        return combined_rows(folder, passes)
    lines = [None] * len(passes)
    for e in doc['jig_batch']['entries']:
        for i in e['source_passes']:
            lines[i] = project.layout.slots[e['pocket']].row
    return card_rows(folder, passes, lines)


def prepare(batch):
    project = Project.read(batch.jig)
    records = batch.records()
    selected = []
    for i, row in enumerate(batch.entries):
        status = batch.status(i, project, records)
        if status in ('Finished', 'Skipped'):
            continue
        if status not in ('Ready', 'Waiting for earlier layer'):
            raise ValueError(f'{project.layout.noun} {row.pocket+1}: {status}. Resume its interrupted run before starting another batch.')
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
            raise ValueError(f'{project.layout.noun} {row.pocket+1} still needs its matching layer checked.')
        indices = []
        for p in doc['passes']:
            target = f'passes/{len(passes)+1:03d} {project.layout.noun} {row.pocket+1}.nc'
            shutil.copyfile(child / p['file'], folder / target)
            if jobs.sha256(folder / target) != p['sha256']:
                raise ValueError('A prepared pass changed while it was copied.')
            indices.append(len(passes))
            passes.append(dict(p, file=target, title=f"{project.layout.noun} {row.pocket+1} · {p['title']}",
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
    share = bool(project.layout.card)
    lines = {i: project.layout.slots[e['pocket']].row for e in entries for i in e['passes']}
    body, schedule = card_rows(folder, passes, lines) if share else combined_rows(folder, passes)
    if share:
        ys = [p[1] for p in map(recovery.xy, body) if p]
        bounds[1], bounds[3] = min(bounds[1], *ys), max(bounds[3], *ys)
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
    if project.layout.card:
        ref['noun'] = project.layout.noun
    out = dict(app='Laser Photo Studio', version=__version__, created=datetime.now().isoformat(timespec='seconds'),
               name=f'Jig · {len({e["pocket"] for e in entries})} {project.layout.noun.lower()}s · {batch.jig.stem}',
               material=dict(docs[0]['material'], name='Jig: individual saved recipes'),
               passes=passes, verified=True, travel=bounds,
               envelope=[min(0,bounds[0])-1, min(0,bounds[1])-1, max(0,bounds[2])+1, max(0,bounds[3])+1],
               est_s=seconds, jig_batch=ref, jig_source_passes=original_passes, jig_rows=schedule,
               origin='the unchanged shared jig zero',
               geometry_note='Each pass retains its own exact grid; there is no common resampled canvas.')
    if share:
        out['jig_shared_lines'] = True
        out['geometry_note'] = 'Cards side by side share scan lines; a card moves at most half a line up or down.'
    jobs.write_json(folder / 'job.json', out)
    shutil.copyfile(batch.jig, folder / 'aligned-jig.lpsjig')
    (folder / 'README.txt').write_text(review(out) + '\n\nOpen the saved jig for editing. '
        'This run contains exact copies of its checked pocket commands. History resumes this same run.\n', encoding='utf-8')
    validate(folder)
    return folder


def review(doc):
    ref = doc['jig_batch']
    noun = ref.get('noun', 'Tin')
    lines = ['One combined raster scans the whole aligned layout, top to bottom and left to right.',
             'All positions are relative to the same shared zero; no re-zeroing between ' + noun.lower() + 's.', '']
    for e in ref['entries']:
        child = jobs.read_json(Path(e['folder']) / 'job.json')
        m, g = child['material'], child['geometry']
        lines.append(f"{noun} {e['pocket']+1}, layer {e['layer']+1}: {e['name']}\n"
                     f"  {m['power']/10:g}% · {m['feed']} mm/min · {m['pitch']:g} mm · {m['style']} · {m['scan_direction']}\n"
                     f"  Image origin X {g['x0']:.4f}, top Y {g['yt']:.4f} mm; {g['cols']} × {g['rows']} cells.")
    x,y,u,v = doc['travel']
    lines += ['', f'Full travel including shared zero: X {min(0,x):.2f} to {max(0,u):.2f}, '
                    f'Y {min(0,y):.2f} to {max(0,v):.2f} mm.',
              f'Confirm every {noun.lower()} is aligned and the full travel clears the work and cords. '
              f'Pause/Resume applies to the whole run. A stop or fault stops the remaining {noun.lower()}s too.']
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
            raise ValueError(f"{project.layout.noun} {e['pocket']+1} placement changed. Prepare the jig again.")
        if (window is not None and window.winfo_exists() and window.file == batch.jig
                and window.project.placement_key(e['pocket']) != e['key']):
            raise ValueError('The open jig contains newer placement changes. Save and review it again.')
        if batch.status(e['row'], project, records) not in ('Ready', 'Waiting for earlier layer'):
            raise ValueError(f"{project.layout.noun} {e['pocket']+1} already has a run. Review History instead of repeating it.")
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
        body, schedule = joined(folder, doc, project)
        if (len(doc['passes']) != 1 or jobs.read_body(folder/doc['passes'][0]['file']) != body
                or jobs.sha256(folder/doc['passes'][0]['file']) != doc['passes'][0]['sha256']
                or doc['jig_rows'] != schedule):
            raise ValueError('Combined raster differs from the exact checked row blocks.')
    return doc
