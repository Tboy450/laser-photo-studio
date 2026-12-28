import tempfile
import unittest
import time
import tkinter as tk
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

from lps import jig_project, jobs, picture_jobs, planner, presets, tinjig, verify
from lps.app import App


class JigProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in (('SETTINGS_FILE', self.root/'settings.json'), ('JOBS_DIR', self.root/'jobs'),
                            ('LOCK_FILE', self.root/'sender.lock')):
            patcher = patch.object(jobs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project = jig_project.Project(tinjig.preset("6 (3 x 2)", pitch_x=54, pitch_y=54))
        self.piece = presets.PIECES["tin51face"]
        self.mat = presets.BUILTIN[0].copy(style="threshold", look="tin", negative=False, pitch=.15,
                                           scan_direction="forward")

    def source(self, name, pitch=.15):
        image = Image.new("L", (40, 20), 255)
        ImageDraw.Draw(image).rectangle((2, 1, 34, 12), fill=0)
        position = dict(fit="whole", art_w=12., dx=1.5, dy=-.6)
        job = planner.compile_job(planner.build_job(image, self.mat.copy(pitch=pitch),
                                  planner.Placement(self.piece, **position), name=name))
        folder = jobs.save_job(job,verify.verify_job(job),picture=image,extra=dict(placement=position),
                               folder=self.root/name)
        return jig_project.Layer.checked(folder)

    def test_four_tin_board_logo_change_and_direct_run_history(self):
        from lps import machine
        from lps.fakegrbl import FakeController, FakeWire, coverage
        from lps.runner import Runner
        from lps.sample_library import SampleLibrary
        project = jig_project.Project(tinjig.Layout('Four tins', 2, 2, pitch_x=54, pitch_y=54, outside_diameter=52.3875))
        layer = self.source('Forest logo', .10)
        project.layers = {i: [layer] for i in range(4)}
        file = self.root/'four-tin-jig.lpsjig'
        project.save(file)
        root = tk.Tk()
        root.withdraw()
        try:
            app = App(root, SimpleNamespace(demo=True, picture=None, perimeter=None))
            app.open_tin_jig()
            jig = app._jig_window
            jig.open(file)
            def wait_preview():
                deadline = time.monotonic()+12
                while (jig._preview_after or jig.check_stop) and time.monotonic()<deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(jig.check_stop)
            wait_preview()
            self.assertEqual(set(jig.overview), {0,1,2,3})
            self.assertEqual(sum(jig.canvas.type(i)=='image' for i in jig.canvas.find_all()), 4)
            first_key = jig.project.placement_key(0)
            first_job = jig.project.check(0)[0][0]
            # Choosing a different source through the normal library retains the tin's recipe.
            logo_folder = self.root/'Logos'
            logo_folder.mkdir()
            logo = logo_folder/'Psalm logo.png'
            image = Image.new('L', (40,20), 255)
            ImageDraw.Draw(image).ellipse((5,2,30,15),fill=0)
            image.save(logo)
            app.settings['studio_logo_folder'] = str(logo_folder)
            app.settings['project_sample_catalog'] = ''
            jig.select(3)
            picker = SampleLibrary(app, choose_artwork=jig.replace_logo)
            picker.search.set('psalm')
            item = next(item for parent in picker.listing.get_children()
                        for item in picker.listing.get_children(parent))
            picker.listing.selection_set(item)
            picker.select()
            picker.open_entry()
            wait_preview()
            revised = jig.project.check(3)[0][0]
            self.assertEqual(revised.material, first_job.material)
            self.assertEqual(jig.project.placement_key(0),first_key)
            self.assertEqual(jig.project.layout.centre(0),(0.,0.))
            self.assertIn('Psalm', revised.name)
            before = revised.geom.art_w
            jig.width.set('14')
            jig.resize_artwork()
            wait_preview()
            self.assertGreater(jig.project.check(3)[0][0].geom.art_w,before)
            self.assertEqual(jig.project.check(3)[0][0].material,first_job.material)
            self.assertEqual(jig.project.placement_key(0),first_key)
            # Direct framing preparation uses the same named batch as Run list.
            self.assertTrue(jig.open_selected(frame=True))
            batch = jig.batch
            folder = Path(app.source_provenance['folder'])
            ref = jobs.read_json(folder/'job.json')['jig_reference']
            self.assertEqual(ref['run_list']['batch'],batch.batch)
            row = batch.row_for(3,0)
            app.connected = app.origin_set = True
            app.last_status = machine.parse_status('<Idle|WPos:0,0,0|WCO:0,0,0|FS:0,0>')
            app.completed_checks['image'] = app.check_key('image')
            with patch.object(app,'status_stale',return_value=False), patch.object(app,'start_engraving') as start:
                jig.run_selected()
                start.assert_called_once_with(parent=jig)
                jig.select(0)
                jig.select(3)
                jig.open_selected(frame=True)
                self.assertTrue(app.ready_items()[4][0])
                app.origin_count += 1
                jig.open_selected(frame=True)
                self.assertFalse(app.ready_items()[4][0])
            folder = Path(app.source_provenance['folder'])
            spec = dict(start_pass=0,start_index=0,lead=[],expected_start=[0.,0.],pause_between=False,park=[0.,0.],demo=False)
            jobs.write_json(folder/'run.json',spec)
            controller=FakeController(speedup=5000)
            controller.take_output()
            self.assertEqual(Runner(folder,wire=FakeWire(controller),settle=0).run(),'complete')
            self.assertEqual(batch.status(row,jig.project,batch.records()),'Finished')
            np.testing.assert_allclose(coverage(controller,app.job.geom),app.job.passes[0].cells>0,atol=1e-5)
            self.assertEqual(tuple(controller.phys[:2]),(0.,0.))
            self.assertEqual(controller.modal['spindle'],'M5')
            self.assertFalse(jig.replace_logo(logo))
            jig._batch_states = {3:'Finished'}
            jig.next_tin()
            self.assertEqual(jig.index,0)
            self.assertEqual(jig.project.placement_key(0),first_key)
        finally:
            for event in root.tk.call('after','info'):
                root.tk.call('after','cancel',event)
            root.destroy()

    def test_library_search_finds_old_jobs_and_keeps_references_out_of_logo_picker(self):
        from lps.sample_library import Entry, SampleLibrary
        jobs.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        for i in range(105):
            folder = jobs.JOBS_DIR/f'{i:03}'
            folder.mkdir()
            jobs.write_json(folder/'job.json', dict(name=f'Old artwork {i}', editable_picture={'file':'picture.png'},
                                                  material={'look':'tin'}))
        root=tk.Tk()
        root.withdraw()
        try:
            app=SimpleNamespace(root=root, settings={'project_sample_catalog':'', 'studio_logo_folder':str(self.root/'logos')})
            window=SampleLibrary(app, saved_only=True)
            self.assertEqual(len(window.entries),105)
            window.search.set('artwork 0')
            visible=[window.listing.item(i,'text') for group in window.listing.get_children()
                     for i in window.listing.get_children(group)]
            self.assertIn('Old artwork 0',visible)
            self.assertNotIn('Old artwork 99',visible)
            picker=SampleLibrary(app, choose_artwork=lambda path: True)
            picker.catalog_entries=[Entry('photo','Physical result','Tin','reference',self.root/'photo.png','Test',''),
                                    Entry('art','Logo input','Tin','image',self.root/'logo.png','Test','')]
            picker.refresh()
            self.assertEqual([entry.id for entry in picker.entries],['art'])
        finally:
            root.destroy()

    def test_pocket_moves_keep_burn_map_recipe_other_pockets_and_shared_zero(self):
        item=self.source("one")
        self.project.layers={0:[item], 4:[item]}
        self.project.layout.nudge([4], .6, -.3)
        before=self.project.check(0)[0][0]
        placed=self.project.check(4)[0][0]
        np.testing.assert_array_equal(before.passes[0].cells,placed.passes[0].cells)
        self.assertEqual(placed.material,before.material)
        self.assertAlmostEqual(placed.geom.x0-before.geom.x0,54.6)
        self.assertAlmostEqual(placed.geom.yt-before.geom.yt,-54.3)
        path=self.root/'layout.lpsjig'
        self.project.save(path)
        other=jig_project.Project.read(path)
        self.assertEqual(other.layout,self.project.layout)
        self.assertEqual(other.check(4)[0][0].passes[0].commands,placed.passes[0].commands)
        Path(item.path).write_text("{}")
        with self.assertRaisesRegex(ValueError,"changed on disk"):
            other.check(4)

    def test_turned_artwork_preserves_dimensions_scan_direction_and_layers(self):
        self.project.layers[4]=[self.source("one"),self.source("two")]
        original=self.project.check(4)[0][0]
        self.project.layout.slots[4].rot=1
        a,b=[p[0] for p in self.project.check(4)]
        self.assertEqual((a.geom.cols,a.geom.rows),(original.geom.rows,original.geom.cols))
        self.assertEqual(a.material.scan_direction,"forward")
        self.assertFalse(picture_jobs.registration_conflicts(a,b))
        self.project.layers[4][1]=self.source("wrong-pitch",.10)
        with self.assertRaisesRegex(ValueError,"do not register"):
            self.project.check(4)

    def test_artwork_offset_keeps_lid_and_zero_and_expires_only_its_old_job(self):
        project = self.project
        layer = self.source("shared-art")
        project.layers = {0: [layer], 4: [layer]}
        saved = self.root / "carton.lpsjig"
        project.save(saved)
        self.assertNotIn("image_dx", jobs.read_json(saved)["layout"]["slots"][4])
        with patch.object(jobs, "JOBS_DIR", self.root / "placed"):
            original_folder = project.prepare(saved, 4, 0)
        _, _, original, _, _, _, original_meta = picture_jobs.read(original_folder)
        other_key = project.placement_key(0)
        lid_centre = project.layout.centre(4)

        slot = project.layout.slots[4]
        slot.image_dx, slot.image_dy = .3, -.45
        project.save(saved)
        reopened = jig_project.Project.read(saved)
        self.assertEqual(reopened.layout.centre(4), lid_centre)
        self.assertEqual(reopened.layout.centre(0), (0., 0.))
        self.assertEqual(reopened.placement_key(0), other_key)
        with self.assertRaisesRegex(ValueError, "saved pocket changed"):
            jig_project.validate_placement(original_meta["jig_reference"], original)
        with patch.object(jobs, "JOBS_DIR", self.root / "placed"):
            shifted_folder = reopened.prepare(saved, 4, 0)
        _, _, shifted, _, _, _, meta = picture_jobs.read(shifted_folder)
        jig_project.validate_placement(meta["jig_reference"], shifted)
        np.testing.assert_allclose(shifted.geom.piece_rect,
                                   np.array(original.geom.piece_rect) + [.3, -.45, .3, -.45])
        self.assertEqual(shifted.material, original.material)
        self.assertAlmostEqual(shifted.geom.x0 - original.geom.x0, .3)
        self.assertAlmostEqual(shifted.geom.yt - original.geom.yt, -.45)
        np.testing.assert_array_equal(shifted.passes[0].cells, original.passes[0].cells)

    def test_full_face_print_alignment_preserves_map_circle_and_native_reopen(self):
        from lps import outlines
        piece = dict(name='Measured round stock', shape='circle', w=52.3875, h=52.3875,
                     origin='center', margins=[0., 0., 0., 0.], corner=0., keepouts=[])
        raw = Image.new('L', (514, 514), 255)
        draw = ImageDraw.Draw(raw)
        draw.ellipse((1, 1, 512, 512), outline=0, width=3)
        draw.rectangle((170, 230, 330, 270), fill=0)
        position = dict(fit='whole', art_w=51.4, dx=0., dy=0.)
        source = planner.compile_job(planner.build_job(raw, self.mat.copy(style='floyd', pitch=.1,
            power=1000, feed=250), planner.Placement(piece, **position)))
        folder = jobs.save_job(source, verify.verify_job(source), picture=raw,
                              extra=dict(placement=position, image_perimeter_border_mm='0.05'),
                              folder=self.root/'round-source')
        layer = jig_project.Layer.checked(folder)
        project = jig_project.Project(tinjig.Layout('Four tins', 2, 2, pitch_x=52.3875,
                                      pitch_y=52.3875, outside_diameter=52.3875),
                                      {i: [layer] for i in range(4)})
        fixed_key = project.placement_key(0)
        original = project.check(3)[0][0]
        circle = outlines.circular_image_guide(original, '0.05')[0][0]
        project.layout.slots[3].image_dx = 2.
        project.layout.slots[3].image_dy = 1.
        file = self.root/'aligned.lpsjig'
        project.save(file)
        shifted, report, _ = project.check(3)[0]
        self.assertTrue(report['ok'])
        self.assertEqual(source.material, shifted.material)
        self.assertEqual(project.placement_key(0), fixed_key)
        self.assertEqual(project.layout.centre(0), (0., 0.))
        self.assertEqual(shifted.clipped_cells, 0)
        np.testing.assert_array_equal(shifted.passes[0].cells, source.passes[0].cells)
        moved_circle = outlines.circular_image_guide(shifted, '0.05')[0][0]
        np.testing.assert_allclose(moved_circle, np.array(circle) + [2., 1.])
        self.assertEqual(jobs.sha256(folder/'job.json'), layer.digest)
        native = project.prepare(file, 3, 0)
        reopened = picture_jobs.read(native)[2]
        self.assertEqual(jig_project.command_digest(reopened), jig_project.command_digest(shifted))
        np.testing.assert_array_equal(reopened.passes[0].cells, source.passes[0].cells)
        # Legacy prepared placement may only continue its own recovery path;
        # it must not receive permission for a new run after this change.
        meta = picture_jobs.read(native)[6]['jig_reference']
        meta['key'] = project.placement_key(3, legacy_alignment=True)
        with self.assertRaisesRegex(ValueError, 'saved pocket changed'):
            jig_project.validate_placement(meta, reopened)
        jig_project.validate_placement(meta, reopened, resume_folder=native)

        # Exercise the actual board arrows and its single perimeter button on
        # a nearly full-size circle, not only a small logo far from the rim.
        import queue
        import threading
        from lps import machine
        from tkinter import ttk
        project.layout.slots[3].image_dx = project.layout.slots[3].image_dy = 0.
        project.save(file)
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(machine.SerialWire, 'open', side_effect=AssertionError('No hardware')):
                app = App(root, SimpleNamespace(demo=False, picture=None, perimeter=None))
                self.assertTrue(app.open_saved_job(project.prepare(file, 0, 0)))
                app.open_tin_jig(file)
                jig = app._jig_window
                def wait_preview():
                    deadline = time.monotonic() + 15
                    while (jig._preview_after or jig.check_stop) and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(jig.check_stop, jig.status.get())
                wait_preview()
                jig.select(3)
                wait_preview()
                self.assertEqual(sum(jig.canvas.type(i) == 'image' for i in jig.canvas.find_all()), 4)
                self.assertFalse(jig.setup_page.winfo_viewable())
                def board_buttons(widget):
                    for child in widget.winfo_children():
                        if isinstance(child, tk.Toplevel) or child is jig.setup_page:
                            continue
                        if isinstance(child, ttk.Button):
                            yield child
                        yield from board_buttons(child)
                arrows = {button.cget('text'): button for button in board_buttons(jig)
                          if button.cget('text') in ('←', '→', '↑', '↓')}
                self.assertEqual(len(arrows), 4)
                jig.artwork_step.set('1')
                with patch.object(app, 'jog') as physical_jog:
                    arrows['→'].invoke()
                    arrows['→'].invoke()
                    arrows['↑'].invoke()
                    physical_jog.assert_not_called()
                # Even during rebuilding there are four visible prints.
                self.assertEqual(sum(jig.canvas.type(i) == 'image' for i in jig.canvas.find_all()), 4)
                wait_preview()
                np.testing.assert_array_equal(jig.checked[0][0].passes[0].cells, source.passes[0].cells)
                self.assertEqual(jig.project.placement_key(0), fixed_key)
                worker = SimpleNamespace(busy=False, tasks=queue.Queue(), quit=threading.Event(),
                    cancel=threading.Event(), submit=Mock(), trace_progress=Mock(), demo=False, port='TEST', baud=115200)
                app.worker = worker
                app.connected = app.origin_set = True
                app.last_status = machine.parse_status('<Idle|WPos:0,0,0|WCO:0,0,0|FS:0,0>')
                origin_count = app.origin_count
                with patch.object(app, 'status_stale', return_value=False), patch(
                        'tkinter.messagebox.askokcancel', return_value=True):
                    jig.frame_button.invoke()
                    self.assertTrue(app.perim_running, jig.status.get())
                    sent = [call for call in worker.submit.call_args_list if call.args[0] == 'perimeter']
                    self.assertEqual(len(sent), 1)
                    np.testing.assert_allclose(sent[0].args[2][0], moved_circle)
                    app.machine_event(('done', 'perimeter'))
                    with patch.object(app, 'start_engraving') as start:
                        jig.run_selected()
                        start.assert_called_once_with(parent=jig)
                self.assertEqual(app.origin_count, origin_count)
                self.assertTrue(app.origin_set)
                self.assertEqual(app.job.material, source.material)
                np.testing.assert_array_equal(app.job.passes[0].cells, source.passes[0].cells)
        finally:
            for event in root.tk.call('after', 'info'):
                root.tk.call('after', 'cancel', event)
            root.destroy()

    def test_image_perimeter_offers_and_saves_only_the_selected_artwork_shift(self):
        from lps import machine
        project = self.project
        layer = self.source("poster")
        project.layers = {0: [layer], 4: [layer]}
        jig_file = self.root / "tray.lpsjig"
        project.save(jig_file)
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(jobs, "JOBS_DIR", self.root / "prepared"), patch.object(
                    jobs, "LOCK_FILE", self.root / "lock"), patch.object(
                    machine.SerialWire, "open", side_effect=AssertionError("No serial access")):
                folder = project.prepare(jig_file, 4, 0)
                app = App(root, SimpleNamespace(demo=False, picture=None, perimeter=None))
                self.assertTrue(app.open_saved_job(folder))
                app.goto(4)
                root.update()
                app.origin_set = True
                app.last_status = machine.parse_status("<Idle|WPos:0,0,0|FS:0,0>")
                app.nudge_step.set("0.5")
                app.nudge(0, -1)
                deadline = time.monotonic() + 5
                while not app.verified_layout() and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertTrue(app.verified_layout(), app.layout_error)
                origin_count = app.origin_count
                with patch.object(app, "need_connection", return_value=True), patch.object(
                        app, "status_stale", return_value=False), patch("tkinter.messagebox.askokcancel",
                        side_effect=[False, True, False]) as confirm:
                    app.run_perimeter("image")
                    self.assertEqual(jig_project.Project.read(jig_file), project)
                    app.run_perimeter("image")
                self.assertEqual(confirm.call_count, 3)
                self.assertEqual(confirm.call_args_list[0].args[0], "Apply pocket artwork offset")
                self.assertEqual(confirm.call_args_list[2].args[0], "Image perimeter")
                saved = jig_project.Project.read(jig_file)
                self.assertEqual(saved.layout.slots[4].image_dy, -.5)
                self.assertEqual(saved.layout.centre(4), project.layout.centre(4))
                self.assertEqual(saved.placement_key(0), project.placement_key(0))
                self.assertEqual(app.origin_count, origin_count)
                self.assertFalse(app.perim_running)
                jig_project.validate_placement(app.source_provenance["jig_reference"], app.job)
        finally:
            for event in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", event)
            root.destroy()

    def test_jig_zero_handoff_reads_existing_frame_and_refuses_a_changed_offset(self):
        from lps import machine, position_memory
        from lps.app_laser import LaserMixin
        ref = dict(file="tray.lpsjig", datum=["slot1", 2, 2, 52.3875, 52.3875, 0])
        observed = machine.parse_status("<Idle|MPos:1,-1.7,0|WCO:1,-1.7,0|FS:0,0>")
        record = dict(context=dict(source_provenance=dict(jig_reference=ref)),
                      last_idle=position_memory.snapshot(observed))
        worker, job = Mock(), object()
        app = SimpleNamespace(source_provenance=dict(jig_reference=ref), job=job,
                              worker=worker, last_status=observed, connection_rebooted=False,
                              connected=True, origin_set=True,
                              need_connection=lambda: True, _picture_job_in_use=lambda: False,
                              saved_position=lambda: record, status_stale=lambda: False,
                              _jig_placement_ok=lambda ref, job: True, setup_context=lambda: {"job": "photo"},
                              say=Mock())
        LaserMixin.keep_saved_jig_zero(app)
        worker.submit.assert_called_once_with("restore_position", worker.restore_position, (0., 0.),
                                              observed, {"job": "photo"}, keep_coordinates=True)
        worker.submit.reset_mock()
        app.last_status = machine.parse_status("<Idle|MPos:1,-1.7,0|WCO:0,-1.7,0|FS:0,0>")
        LaserMixin.keep_saved_jig_zero(app)
        worker.submit.assert_not_called()
        self.assertIn("could not be verified", app.say.call_args.args[0])
        parked = machine.parse_status("<Idle|MPos:55,-55.7,0|WCO:1,-1.7,0|FS:0,0>")
        record["last_idle"] = position_memory.snapshot(parked)
        app.last_status = parked
        self.assertTrue(LaserMixin.can_keep_live_jig_zero(app, ref))
        app.last_status = machine.parse_status("<Idle|MPos:55,-55.7,0|WCO:0,-1.7,0|FS:0,0>")
        self.assertFalse(LaserMixin.can_keep_live_jig_zero(app, ref))

    def test_selected_frame_from_jig_uses_new_artwork_offset_and_shared_zero(self):
        from lps import machine
        project = self.project
        layer = self.source("tin art")
        project.layers = {0: [layer], 4: [layer]}
        path = self.root / "tray.lpsjig"
        project.save(path)
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(jobs, "JOBS_DIR", self.root / "prepared"), patch.object(
                    jobs, "LOCK_FILE", self.root / "lock"):
                app = App(root, SimpleNamespace(demo=False, picture=None, perimeter=None))
                self.assertTrue(app.open_saved_job(project.prepare(path, 0, 0)))
                app.connected = app.origin_set = True
                app.last_status = machine.parse_status("<Idle|WPos:0,0,0|FS:0,0>")
                app.open_tin_jig()
                jig = app._jig_window
                jig.file, jig.project = path, project
                jig.select(4)
                jig.head_step.set("25")
                with patch.object(app, "jog") as jog:
                    jig.jog_head(1, 0)
                    jog.assert_called_once_with(25., 0., move_picture=False)
                self.assertEqual(project.layout.slots[4].image_dx, 0)
                jig.artwork_step.set("0.25")
                jig.nudge_artwork(0, -1)
                deadline = time.monotonic() + 5
                while jig.check_stop and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                with patch.object(app, "status_stale", return_value=False), patch.object(
                        app, "run_perimeter") as trace:
                    jig.frame_selected()
                trace.assert_called_once_with("image", parent=jig, require_circle=True)
                self.assertTrue(app.origin_set)
                self.assertEqual(app.source_provenance["jig_reference"]["pocket"], 4)
                self.assertEqual(jig_project.Project.read(path).layout.slots[4].image_dy, -.25)
                self.assertEqual(project.layout.centre(0), (0., 0.))
                with patch.object(app, "start_engraving") as start:
                    jig.run_selected()
                    start.assert_not_called()
                    app.completed_checks["image"] = app.check_key("image")
                    jig.run_selected()
                    start.assert_called_once_with(parent=jig)
                    jig.select(0)
                    jig.run_selected()
                    self.assertEqual(start.call_count, 1)
                jig.select(4)
                app.last_status = machine.parse_status("<Idle|WPos:54.2,-54.1,0|FS:0,0>")
                with patch.object(app, "can_keep_live_jig_zero", return_value=True):
                    jig.capture_centre()
                self.assertEqual(project.layout.centre(4), (54.2, -54.1))
                self.assertEqual(project.layout.slots[4].image_dy, 0.)
                self.assertEqual(project.layout.centre(0), (0., 0.))
        finally:
            for event in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", event)
            root.destroy()

    def test_stagger_and_rejected_multi_nudge_do_not_move_neighbours(self):
        lay=self.project.layout
        lay.stagger_x=6
        self.assertEqual(lay.centre(3),(6.,-54.))
        lay.slots[1].done=True
        with self.assertRaises(ValueError):
            lay.nudge([0,1],.5,2)
        self.assertEqual(lay.centre(0),(0.,0.))
        self.assertEqual(self.project.neighbouring_pockets(0,55),[2,4])

    def test_flush_three_by_three_full_face_keeps_source_grid_at_fractional_centres(self):
        project=jig_project.Project(tinjig.flush_layout())
        image=Image.new("L",(340,340),0)
        placement=dict(fit="whole",art_w=51.,dx=0.,dy=0.)
        job=planner.compile_job(planner.build_job(image,self.mat,planner.Placement(self.piece,**placement)))
        folder=jobs.save_job(job,verify.verify_job(job),picture=image,extra=dict(placement=placement),folder=self.root/"disk")
        layer=jig_project.Layer.checked(folder)
        original=layer.read()
        for i in project.layout.enabled():
            project.layers[i]=[layer]
            placed,report,_=project.check(i,lambda _:original)[0]
            dx,dy=project.layout.centre(i)
            self.assertAlmostEqual(placed.geom.x0,job.geom.x0+dx,places=8)
            self.assertAlmostEqual(placed.geom.yt,job.geom.yt+dy,places=8)
            self.assertTrue(report["ok"])
            np.testing.assert_array_equal(placed.passes[0].cells,job.passes[0].cells)
        path=self.root/"flush.lpsjig"
        project.save(path)
        with patch.object(jobs,"JOBS_DIR",self.root/"placed"):
            folder=project.prepare(path,1,0)
        self.assertEqual(picture_jobs.read(folder)[2].geom,project.check(1)[0][0].geom)

    def test_selected_layer_reopens_and_stale_pocket_cannot_launch(self):
        p=self.project
        p.layers[4]=[self.source("first"),self.source("second")]
        saved=self.root/"carton.lpsjig"
        p.save(saved)
        with patch.object(jobs,"JOBS_DIR",self.root/"placed"):
            folder=p.prepare(saved,4,1)
        _,_,job,report,_,_,meta=picture_jobs.read(folder)
        ref=meta["jig_reference"]
        self.assertTrue(report["ok"])
        self.assertEqual(job.name,"Pocket 5 - second")
        self.assertEqual(job.geom,p.check(4)[1][0].geom)
        p.layout.nudge([2],.5,0)
        p.save(saved)
        jig_project.validate_placement(ref, job)
        p.layout.nudge([4],.5,0)
        window=SimpleNamespace(winfo_exists=lambda:True,file=saved,project=p)
        with self.assertRaisesRegex(ValueError,"jig editor"):
            jig_project.validate_placement(ref,job,window)
        with self.assertRaisesRegex(ValueError,"Save the jig"):
            p.prepare(saved,4,1)
        p.save(saved)
        with self.assertRaisesRegex(ValueError,"saved pocket changed"):
            jig_project.validate_placement(ref,job)
        app=SimpleNamespace(_closing=False,root=None,_jig_placement_ok=lambda ref,j:False)
        from lps.app_laser import LaserMixin
        with patch.object(jobs,"launch_runner",side_effect=AssertionError("stale job launched")):
            LaserMixin.launch(app,folder,{})

    def test_normal_jig_window_select_check_save_and_reopen(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = SimpleNamespace(root=root)
        App.open_tin_jig(app)
        window = app._jig_window
        self.addCleanup(window.destroy)
        layer = self.source("mask")
        window.select(4)
        window.add_path(layer.path)
        with patch("tkinter.messagebox.askyesno",return_value=True):
            window.fill_empty()
        self.assertEqual((window.project.layout.cols,window.project.layout.rows),(3,3))
        self.assertEqual(window.project.layout.pitch_x,52.3875)
        self.assertEqual(window.project.layout.centre(8),(104.775,-104.775))
        self.assertEqual(len(window.project.layers),9)
        window.check(whole=True)
        deadline = time.monotonic()+12
        while window.check_stop and time.monotonic()<deadline:
            root.update()
            time.sleep(.01)
        self.assertIn("9 assigned pocket(s) checked",window.status.get())
        self.assertEqual(window.checked[0][0].material.scan_direction,"forward")
        self.assertEqual(window.map_mode.get(),"Travel")
        for mode in ("Image circle","Burn map"):
            window.map_mode.set(mode)
            window.display()
        file=self.root/"carton.lpsjig"
        with patch("tkinter.filedialog.asksaveasfilename",return_value=str(file)):
            self.assertTrue(window.save())
        with patch("tkinter.filedialog.askopenfilename",return_value=str(file)):
            window.open()
        self.assertEqual(window.index,0)
        self.assertFalse(window.checked)
        self.assertEqual(window.project.layers[4],[layer])

    def test_run_list_through_check_and_saved_runner_history(self):
        from lps.jig_runlist import RunList
        from lps.fakegrbl import FakeController, FakeWire
        from lps.runner import Runner
        project = jig_project.Project(tinjig.flush_layout())
        pair = [self.source("first"), self.source("second")]
        project.layers = {i: pair.copy() for i in project.layout.enabled()}
        path = self.root / "nine.lpsjig"
        project.save(path)
        root = tk.Tk()
        root.withdraw()
        try:
            app = App(root, SimpleNamespace(demo=True, picture=None, perimeter=None))
            app.open_tin_jig()
            jig = app._jig_window
            jig.file, jig.project = path, project
            with patch.object(jobs, "JOBS_DIR", self.root / "prepared"), patch.object(jobs, "LOCK_FILE", self.root / "lock"):
                jig.open_run_list()
                win = jig._run_list
                with patch("tkinter.messagebox.askyesno", return_value=True):
                    win.new()
                batch = win.batch
                self.assertEqual(len(batch.entries), 18)
                self.assertEqual(win.rows.set("1", "state"), "Waiting for earlier layer")
                win.prepare(True)
                self.assertEqual(app.nb.index("current"), 3)
                folder = app.save_current_job(quiet=True)
                ref = jobs.read_json(folder/"job.json")["jig_reference"]
                self.assertEqual(ref["run_list"]["row"], 0)
                self.assertEqual(batch.records(), {})  # Preparing alone never completes a layer.
                spec = dict(start_pass=0, start_index=0, lead=[], expected_start=[0., 0.],
                            pause_between=False, park=[0., 0.])
                jobs.write_json(folder/"run.json", dict(spec, demo=True))
                jobs.write_json(folder/"state.json", dict(phase="complete", demo=True))
                self.assertEqual(batch.records(), {})
                jobs.write_json(folder/"run.json", dict(spec, demo=False))
                jobs.write_json(folder/"state.json", dict(phase="dropout", demo=False))
                win.refresh()
                self.assertIn("dropout", win.rows.set("0", "state"))
                self.assertEqual(win.rows.set("1", "state"), "Review pocket run")
                with self.assertRaisesRegex(ValueError, "dropout"):
                    jig_project.validate_placement(ref,app.job)
                jig_project.validate_placement(ref, app.job, resume_folder=folder)
                c = FakeController(speedup=5000)
                c.take_output()
                self.assertEqual(Runner(folder,wire=FakeWire(c),settle=0).run(), "complete")
                jig.open_run_list()
                win = jig._run_list
                self.assertEqual(win.batch.batch, batch.batch)
                self.assertEqual(win.rows.set("0","state"), "Finished")
                self.assertEqual(win.rows.set("1","state"), "Ready")
                with self.assertRaisesRegex(ValueError, "Finished"):
                    jig_project.validate_placement(ref, app.job, resume_folder=folder)
                win.prepare(True)
                self.assertEqual(app.source_provenance["jig_reference"]["run_list"]["row"], 1)
                project.layout.nudge([0], .3, 0)
                project.save(path)
                self.assertEqual(batch.status(1,project,batch.records()), "Placement changed after printing")
                self.assertEqual(batch.status(2,project,batch.records()), "Ready")
                fresh = RunList.create(path)
                self.assertFalse(fresh.records())
                self.assertEqual(fresh.status(0,project,{}), "Ready")
        finally:
            for event in root.tk.call("after","info"):
                root.tk.call("after","cancel",event)
            root.destroy()

    def test_normal_checker_and_simulated_sender_use_only_selected_pocket(self):
        from lps.fakegrbl import FakeController, FakeWire, coverage
        from lps.runner import Runner
        project = self.project
        project.layers[0] = project.layers[4] = [self.source("test art")]
        path = self.root / "tray.lpsjig"
        project.save(path)
        root = tk.Tk()
        root.withdraw()
        try:
            app = App(root,SimpleNamespace(demo=True, picture=None, perimeter=None))
            app.open_tin_jig()
            win = app._jig_window
            win.project, win.file = project, path
            win.select(4)
            win.checked = project.check(4)
            with patch.object(jobs,"JOBS_DIR",self.root/"prepared"), patch.object(jobs,"LOCK_FILE",self.root/"sender.lock"):
                win.open_selected()
                self.assertEqual(app.nb.index("current"),3)
                self.assertIn("Pocket 5",app.job.name)
                self.assertFalse(app.connected)
                folder = Path(app.source_provenance["folder"])
                jobs.write_json(folder/"run.json",dict(start_pass=0,start_index=0,lead=[],expected_start=[0.,0.],
                                                        pause_between=False,park=[0.,0.]))
                controller = FakeController(speedup=5000)
                controller.take_output()
                self.assertEqual(Runner(folder, wire=FakeWire(controller), settle=0).run(),"complete")
                np.testing.assert_allclose(coverage(controller,app.job.geom),app.job.passes[0].cells>0,atol=1e-5)
                self.assertEqual(tuple(controller.phys[:2]),(0.,0.))
                self.assertEqual(controller.modal["spindle"],"M5")
                app.connected=True
                app.origin_set=True
                app.last_status=SimpleNamespace(idle_off=True, wpos=(0,0,0))
                with patch.object(app, "status_stale", return_value=False), patch.object(app,"refresh_laser_page"):
                    self.assertTrue(app.open_saved_job(folder))
                    self.assertTrue(app.origin_set)
                    app.last_status.wpos = (54,-54,0)
                    self.assertTrue(app.open_saved_job(folder))
                    self.assertFalse(app.origin_set)
                app.connected=False
        finally:
            for event in root.tk.call("after","info"):
                root.tk.call("after","cancel",event)
            root.destroy()
