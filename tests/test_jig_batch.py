"""The real board sends all aligned tins through one ordinary sender, never a timer chain."""
import tempfile
import time
import threading
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from lps import jig_batch, jig_project, jobs, machine, outlines, planner, presets, tinjig, verify
from lps.app import App
from lps.fakegrbl import FakeController, FakeWire, coverage
from lps.jig_runlist import RunList
from lps.runner import Runner


class JigBatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in [('JOBS_DIR', self.root/'jobs'), ('LOCK_FILE', self.root/'sender.lock'),
                            ('SETTINGS_FILE', self.root/'settings.json')]:
            p = patch.object(jobs, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.project = jig_project.Project(tinjig.Layout('Four tins', 2, 2, pitch_x=52.3875,
            pitch_y=52.3875, outside_diameter=52.3875))
        m = presets.BUILTIN[0].copy(style='floyd', look='tin', negative=False, pitch=.10,
                                  power=1000, feed=250, scan_direction='forward')
        for i in range(4):
            image = Image.new('L', (80,80), 255)
            draw = ImageDraw.Draw(image)
            if i == 3:
                draw.line((40,3,40,70), fill=0, width=12)
                draw.line((14,22,66,22), fill=0, width=12)
                draw.rectangle((10,71,68,77), fill=0)
            else:
                draw.ellipse((3,3,77,77), outline=0, width=5)
                draw.rectangle((20,26,60,50), fill=0)
            pos = dict(fit='whole', art_w=12., dx=0., dy=0.)
            job = planner.compile_job(planner.build_job(image,m,planner.Placement(presets.PIECES['tin51face'], **pos)))
            folder = jobs.save_job(job,verify.verify_job(job),picture=image,extra=dict(placement=pos),folder=self.root/f'art-{i}')
            self.project.layers[i] = [jig_project.Layer.checked(folder)]
        for slot,(dx,dy) in zip(self.project.layout.slots,[(0,0),(2.4,.3),(.1,-1.7),(4.5,-1.45)]):
            slot.image_dx,slot.image_dy = dx,dy
        self.file = self.root/'saved alignment.lpsjig'
        self.project.save(self.file)
        self.before = self.file.read_bytes()
        self.batch = RunList.create(self.file)

    def prepare(self):
        folder = jig_batch.prepare(self.batch)
        jobs.write_json(folder/'run.json',dict(start_pass=0,start_index=0,lead=[],expected_start=[0.,0.],
                                             pause_between=False,park=[0.,0.],completed=[],demo=False))
        return folder

    def controller(self, speedup=8000):
        c = FakeController(speedup=speedup, report='MPos')
        c.take_output()
        return c

    def assert_coverage(self,c):
        accounted = 0
        for i in range(4):
            job = self.project.check(i)[0][0]
            g = job.geom
            burns = [b for b in c.burns if g.y0-.001 <= b[1] <= g.yt+.001
                     and g.x0-.001 <= min(b[0],b[2]) and max(b[0],b[2]) <= g.x1+.001]
            accounted += len(burns)
            # G-code coordinates round to .001 mm; the .1-mm cell edge may
            # differ by .005 of a cell at quarter-thousandth jig centres.
            np.testing.assert_allclose(coverage(SimpleNamespace(burns=burns),g),
                                       sum(p.cells>0 for p in job.passes),atol=.011)
        self.assertEqual(accounted,len(c.burns))
        self.assertFalse(c.forbidden)
        self.assertFalse(c.overflow)
        self.assertFalse(any(x.startswith(('$H','G92','G10','G0 ')) for x in c.received))
        self.assertEqual(self.file.read_bytes(),self.before)

    def test_all_four_exact_aligned_commands_one_sender_and_completion_history(self):
        folder = self.prepare()
        doc = jobs.read_json(folder/'job.json')
        self.assertEqual([e['pocket'] for e in doc['jig_batch']['entries']],[0,1,2,3])
        self.assertEqual(len(doc['passes']),1)
        for i,p in enumerate(doc['jig_source_passes']):
            self.assertEqual(jobs.read_body(folder/p['file']),self.project.check(i)[0][0].passes[0].commands)
        schedule=doc['jig_rows']
        self.assertEqual([(r['y'],r['x']) for r in schedule],sorted([(r['y'],r['x']) for r in schedule],key=lambda r:(-r[0],r[1])))
        self.assertGreater(sum(a['source']!=b['source'] for a,b in zip(schedule,schedule[1:])),20)
        c = self.controller()
        self.assertEqual(Runner(folder,wire=FakeWire(c),settle=0).run(),'complete')
        self.assert_coverage(c)
        self.assertEqual(tuple(c.phys[:2]),(0.,0.))
        self.assertEqual(c.modal['spindle'],'M5')
        self.assertEqual([self.batch.status(i,self.project,self.batch.records()) for i in range(4)],['Finished']*4)
        with self.assertRaisesRegex(ValueError,'finished'):
            jig_batch.prepare(self.batch)

    def test_clean_stop_rejects_shifted_zero_then_resumes_original_alignment_without_repeat(self):
        folder = self.prepare()
        c = self.controller(speedup=80)
        result = {}
        t = threading.Thread(target=lambda:result.setdefault('run',Runner(folder,wire=FakeWire(c),settle=0).run()))
        t.start()
        try:
            deadline = time.monotonic()+40
            while t.is_alive() and time.monotonic()<deadline:
                state = jobs.read_json(folder/'state.json',{}) or {}
                if state.get('pass_index') == 0 and state.get('sent',0)>200:
                    jobs.send_control(folder,'stop')
                    break
                time.sleep(.01)
            t.join(15)
            self.assertFalse(t.is_alive())
            self.assertEqual(result.get('run'),'stopped')
            state = jobs.read_json(folder/'state.json')
            self.assertEqual(state['completed'],[])
            self.assertEqual(state['resume']['start_pass'],0)
            self.assertFalse(jig_batch.resume_problem(state))
            self.assertEqual(self.batch.records()[0][0],'stopped')
            with self.assertRaisesRegex(ValueError,'Resume'):
                jig_batch.prepare(self.batch)
            jobs.write_json(folder/'run.json',dict(state['resume'],completed=state['completed'],continuation=True,
                                                  pause_between=False,park=[0.,0.],demo=False))
            # Match the reported work XY while shifting the physical reference
            # by the same amount seen after the real interruption.
            c.phys[0] -= 4.626
            c.wco[0] -= 4.626
            burn_count = len(c.burns)
            self.assertEqual(Runner(folder,wire=FakeWire(c),settle=0).run(),'fault')
            self.assertEqual(len(c.burns), burn_count)
            self.assertEqual(jobs.read_json(folder/'state.json'), state)
            c.phys[0] += 4.626
            c.wco[0] += 4.626
            c.speedup=8000
            self.assertEqual(Runner(folder,wire=FakeWire(c),settle=0).run(),'complete')
            self.assert_coverage(c)
        finally:
            if t.is_alive():
                jobs.send_control(folder,'estop')
                t.join(10)

    def test_changed_alignment_or_commands_refused_before_connection(self):
        folder = jig_batch.prepare(self.batch)
        self.project.layout.slots[3].image_dx += 1
        self.project.save(self.file)
        with self.assertRaisesRegex(ValueError,'placement changed'):
            jig_batch.validate(folder)
        self.file.write_bytes(self.before)
        doc = jobs.read_json(folder/'job.json')
        p = folder/doc['passes'][0]['file']
        p.write_text(p.read_text().replace('S1000','S900'))
        with self.assertRaisesRegex(ValueError,'raster differs'):
            jig_batch.validate(folder)
        c = self.controller()
        self.assertEqual(Runner(folder,wire=FakeWire(c),settle=0).run(),'fault')
        self.assertFalse(c.received)

    def test_journal_write_failure_stops_cleanly_and_resumes_the_same_jig(self):
        folder = self.prepare()
        c = self.controller(speedup=80)
        runner = Runner(folder, wire=FakeWire(c), settle=0)
        write = runner.memory._write

        def denied_after_motion():
            if c.burns:
                error = PermissionError('Position journal busy')
                error.winerror = 5
                raise error
            write()

        with patch.object(runner.memory, '_write', side_effect=denied_after_motion):
            self.assertEqual(runner.run(), 'stopped')
        state = jobs.read_json(folder/'state.json')
        self.assertIn('this run holds the verified stop', state['message'])
        self.assertFalse(jig_batch.resume_problem(state))
        self.assertGreater(state['resume']['start_index'], 0)
        self.assertFalse(runner.g.reset_seen)
        jobs.write_json(folder/'run.json', dict(state['resume'], continuation=True, completed=[],
                                              pause_between=False, park=[0.,0.], demo=False))
        c.speedup = 8000
        self.assertEqual(Runner(folder, wire=FakeWire(c), settle=0).run(), 'complete')
        self.assert_coverage(c)

    def test_save_as_retains_only_an_identical_jig_datum(self):
        alternate=self.root/'renamed alignment.lpsjig'
        alternate.write_bytes(self.before)
        ref=dict(file=str(self.file), datum=['slot1',2,2,52.3875,52.3875,0.])
        other=dict(ref,file=str(alternate))
        self.assertTrue(jig_project.same_datum(ref,other))
        changed=jig_project.Project.read(alternate)
        changed.layout.slots[1].image_dx += .1
        changed.save(alternate)
        self.assertTrue(jig_project.same_datum(ref,other))
        changed.layout.group_dx += 1
        changed.save(alternate)
        self.assertFalse(jig_project.same_datum(ref,other))

    def test_usb_dropout_does_not_advance_to_remaining_tins(self):
        folder=self.prepare()
        doc=jobs.read_json(folder/'job.json')
        c=self.controller(speedup=80)
        result=Runner(folder,wire=FakeWire(c,fail_after_lines=200),settle=0).run()
        self.assertEqual(result,'dropout')
        state=jobs.read_json(folder/'state.json')
        self.assertEqual(state['completed'],[])
        self.assertEqual(state['pass_index'],0)
        fourth=self.project.check(3)[0][0].geom
        self.assertFalse([b for b in c.burns if fourth.x0 <= b[0] <= fourth.x1 and fourth.y0 <= b[1] <= fourth.yt])
        with self.assertRaisesRegex(ValueError,'Resume'):
            jig_batch.prepare(self.batch)

    def test_usb_dropout_resumes_only_at_the_exact_stop_and_original_zero(self):
        for lines in (200, 333, 1001):
            with self.subTest(lines=lines):
                self.batch = RunList.create(self.file)
                folder = self.prepare()
                c = self.controller(speedup=80)
                self.assertEqual(Runner(folder, wire=FakeWire(c, fail_after_lines=lines), settle=0).run(), 'dropout')
                state = jobs.read_json(folder/'state.json')
                c.speedup = 8000
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    c.feed_bytes(b'')
                    if c.cur is None and not c.planner:
                        break
                    time.sleep(.02)
                c.take_output()
                spec = dict(state['resume'], completed=[], continuation=True, pause_between=False,
                            park=[0., 0.], demo=False)
                spec.pop('kept_position', None)
                jobs.write_json(folder/'run.json', spec)
                burns = len(c.burns)

                def refused():
                    self.assertEqual(Runner(folder, wire=FakeWire(c), settle=0).run(), 'fault')
                    self.assertEqual(len(c.burns), burns)
                    self.assertEqual(jobs.read_json(folder/'state.json'), state)
                c.phys[0] -= 4.626; c.wco[0] -= 4.626      # same reading, shifted zero (Dec 7)
                refused()
                c.phys[0] += 4.626; c.wco[0] += 4.626
                c.phys[0] += .05                          # head not at the stop point
                refused()
                c.phys[0] -= .05
                self.assertEqual(Runner(folder, wire=FakeWire(c), settle=0).run(), 'complete')
                self.assert_coverage(c)                   # every cell burned once: no gap, no repeat

    def test_usb_dropout_with_a_controller_restart_is_refused(self):
        folder = self.prepare()
        c = self.controller(speedup=80)
        self.assertEqual(Runner(folder, wire=FakeWire(c, fail_after_lines=333), settle=0).run(), 'dropout')
        state = jobs.read_json(folder/'state.json')
        c.reboot(); c.take_output()
        burns = len(c.burns)
        jobs.write_json(folder/'run.json', dict(state['resume'], continuation=True, completed=[], demo=False,
                                              pause_between=False, park=[0., 0.]))
        self.assertEqual(Runner(folder, wire=FakeWire(c), settle=0).run(), 'fault')
        self.assertEqual(len(c.burns), burns)

    def test_actual_board_button_uses_one_review_and_two_real_circles_for_both_logos(self):
        root=tk.Tk()
        root.withdraw()
        try:
            app=App(root,SimpleNamespace(demo=True,picture=None,perimeter=None))
            app.open_tin_jig()
            jig=app._jig_window
            jig.open(self.file)
            deadline=time.monotonic()+15
            while (jig._preview_after or jig.check_stop) and time.monotonic()<deadline:
                root.update(); time.sleep(.01)
            self.assertTrue(jig.open_selected(frame=True))
            app.connected=app.origin_set=True
            app.last_status=machine.parse_status('<Idle|WPos:0,0,0|WCO:0,0,0|FS:0,0>')
            for i in (0,3):
                jig.select(i)
                self.assertTrue(jig.open_selected(frame=True))
                for choice,mode in [('Artwork circle (1%)','art_circle'),('Tin circle (1%)','tin_circle')]:
                    jig.frame_kind.set(choice)
                    with patch.object(jig,'frame_selected') as trace:
                        jig.frame_button.invoke()
                        trace.assert_called_once_with(mode)
                    paths=app.check_paths(mode)
                    self.assertEqual(len(paths),1)
                    points=np.asarray(paths[0][:-1])
                    centre=(points.min(axis=0)+points.max(axis=0))/2
                    radii=np.linalg.norm(points-centre,axis=1)
                    self.assertGreater(len(points),8)
                    self.assertLess(float(np.ptp(radii)),1e-8)
                    self.assertEqual(paths[0][0],paths[0][-1])
                    if mode=='tin_circle':
                        np.testing.assert_allclose(centre,self.project.layout.centre(i))
                        self.assertAlmostEqual(2*radii[0],52.3875)
            with patch.object(app,'status_stale',return_value=False), \
                    patch('lps.jig_window.StartDialog',return_value=SimpleNamespace(result={'pause_between':False})) as review, \
                    patch.object(app,'launch') as launch:
                jig.run_jig_button.invoke()
                self.assertEqual(review.call_count,1,jig.status.get())
                self.assertEqual(launch.call_count,1,jig.status.get())
                folder,spec=launch.call_args.args
                self.assertFalse(spec['pause_between'])
                self.assertEqual(len(jobs.read_json(folder/'job.json')['passes']),1)
                self.assertEqual(spec['expected_start'],[0.,0.])
                self.assertEqual(self.file.read_bytes(),self.before)
        finally:
            for event in root.tk.call('after','info'):
                root.tk.call('after','cancel',event)
            root.destroy()
