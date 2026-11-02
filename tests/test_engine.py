import hashlib
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from app.engine import Engine, Interrupted, safe_path
from app.server import create_app


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'input').mkdir()
        self.engine = Engine(*(self.root / name for name in ('config', 'input', 'output', 'work')))
        self.engine.update_settings({'settle_seconds': 5, 'reserve_gb': 1})

    def tearDown(self):
        self.engine.shutdown()
        self.temp.cleanup()

    def queue(self, name='sample.mp4', content=b'not video'):
        path = self.engine.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self.settle()
        return self.engine.snapshot()['jobs'][0]

    def settle(self):
        self.engine.scan()
        self.engine.seen = {key: (v[0], v[1], v[2] - 10) for key, v in self.engine.seen.items()}
        self.engine.scan()

    def test_settling_and_duplicate_prevention(self):
        (self.engine.source / 'sample.mp4').write_bytes(b'abc')
        self.engine.scan()
        self.assertEqual(self.engine.snapshot()['total'], 0)
        self.settle()
        self.engine.scan()
        self.assertEqual(self.engine.snapshot()['total'], 1)

    def test_changed_file_is_new_job(self):
        self.queue()
        (self.engine.source / 'sample.mp4').write_bytes(b'new file contents')
        self.settle()
        self.assertEqual(self.engine.snapshot()['total'], 2)

    def test_path_and_symlink_escape(self):
        with self.assertRaises(ValueError):
            safe_path(self.engine.source, '../config/queue.sqlite3')
        (self.engine.source / 'link.mp4').symlink_to(self.engine.config / 'queue.sqlite3')
        with self.assertRaises(ValueError):
            safe_path(self.engine.source, 'link.mp4')
        self.settle()
        self.assertEqual(self.engine.snapshot()['total'], 0)

    def test_nested_mounts_refused(self):
        with self.assertRaises(ValueError):
            Engine(self.root / 'config', self.root / 'input', self.root / 'input/output', self.root / 'work')

    def test_settings_validation_and_persistence(self):
        for settings in ({'threads': 0}, {'threads': True}, {'profile': 'shell'}, {'delete_input': 'false'}, {'unknown': 1}, {'schedule_start': '24:00'}, {'schedule_days': []}, {'timezone': 'Invalid/Zone'}):
            with self.assertRaises(ValueError):
                self.engine.update_settings(settings)
        self.engine.update_settings({'profile': 'compact', 'paused': True})
        restarted = Engine(*(self.root / name for name in ('config', 'input', 'output', 'work')))
        self.assertTrue(restarted.settings()['paused'])
        self.assertEqual(restarted.settings()['profile'], 'compact')

    def test_recovery_requeues_interrupted_jobs(self):
        job = self.queue()
        self.engine.update(job['id'], status='encoding', progress=47)
        restarted = Engine(*(self.root / name for name in ('config', 'input', 'output', 'work')))
        self.assertEqual(restarted.snapshot()['jobs'][0]['status'], 'queued')

    def test_corrupt_video_fails_without_touching_source(self):
        job = self.queue()
        before = (self.engine.source / job['source']).read_bytes()
        self.engine.process_job(job)
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'failed')
        self.assertEqual((self.engine.source / job['source']).read_bytes(), before)
        self.assertFalse(list(self.engine.output.iterdir()))
        self.engine.retry(job['id'])
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'queued')

    def test_modified_source_fails_before_encoding(self):
        job = self.queue()
        (self.engine.source / job['source']).write_bytes(b'changed')
        self.engine.process_job(job)
        self.assertIn('Source changed', self.engine.snapshot()['jobs'][0]['error'])

    def test_low_space_is_refused(self):
        with patch('app.engine.shutil.disk_usage', return_value=shutil._ntuple_diskusage(100, 90, 10)):
            with self.assertRaisesRegex(ValueError, 'Not enough free space'):
                self.engine.space_check(1, self.engine.settings())

    def test_search_escapes_sql_wildcards(self):
        self.queue('100%_real.mp4')
        self.queue('another.mp4')
        self.assertEqual(self.engine.snapshot(query='%_')['total'], 1)
        self.assertEqual(self.engine.snapshot(query="' OR 1=1 --")['total'], 0)

    def make_video(self, name='camera.mov', efficient=False):
        path = self.engine.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        args = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=24',
                '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '2', '-c:v', 'libx264',
                '-threads', '1', '-crf', '45' if efficient else '0', '-preset', 'ultrafast', '-c:a', 'aac', str(path)]
        subprocess.run(args, check=True)
        self.settle()
        return self.engine.snapshot()['jobs'][0]

    def test_real_encode_validates_and_preserves_original(self):
        job = self.make_video('folder/Camera clip.mov')
        source = self.engine.source / job['source']
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        self.assertEqual(actual['status'], 'completed', actual['error'])
        output = self.engine.output / actual['output']
        self.assertTrue(output.exists())
        self.assertLess(actual['output_size'], job['size'])
        self.assertEqual(before, hashlib.sha256(source.read_bytes()).hexdigest())
        data, video, duration = self.engine.probe(output)
        self.assertEqual(video['codec_name'], 'h264')
        self.assertTrue(any(s['codec_type'] == 'audio' for s in data['streams']))
        self.assertAlmostEqual(duration, 2, delta=.2)
        self.assertFalse(list(self.engine.work.iterdir()))
        self.assertFalse(list(self.engine.output.rglob('*.part')))

    def test_larger_output_delivers_identical_original_with_original_extension(self):
        job = self.make_video(efficient=True)
        original = (self.engine.source / job['source']).read_bytes()
        self.engine.update_settings({'profile': 'quality'})
        self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        self.assertEqual(actual['status'], 'completed', actual['error'])
        self.assertEqual(actual['output_kind'], 'original')
        self.assertTrue(actual['output'].endswith('.mov'))
        self.assertEqual((self.engine.output / actual['output']).read_bytes(), original)

    def test_existing_output_not_overwritten(self):
        job = self.make_video()
        target = self.engine.output / f"camera-{job['fingerprint'][:12]}.mp4"
        target.write_bytes(b'valuable existing file')
        self.engine.process_job(job)
        self.assertEqual(target.read_bytes(), b'valuable existing file')
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'failed')

    def test_post_publish_crash_recovered_with_receipt(self):
        job = self.make_video()
        self.engine.process_job(job)
        completed = self.engine.snapshot()['jobs'][0]
        output = self.engine.output / completed['output']
        receipt = {'output': completed['output'], 'sha256': self.engine.hash_file(output)}
        (self.engine.config / f"receipt-{job['id']}.json").write_text(json.dumps(receipt))
        self.engine.update(job['id'], status='queued', output=None, output_size=None)
        self.engine.process_job(job)
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'completed')

    def test_hdr_is_delivered_unchanged(self):
        job = self.queue()
        with patch.object(self.engine, 'probe', return_value=({}, {'color_transfer': 'smpte2084'}, 10)):
            self.engine.process_job(job)
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'completed')
        self.assertEqual(self.engine.snapshot()['jobs'][0]['output_kind'], 'original')

    def test_cleanup_after_verified_compression(self):
        job = self.make_video()
        self.engine.update_settings({'delete_input': True})
        self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        self.assertEqual(actual['status'], 'completed', actual['error'])
        self.assertEqual(actual['source_removed'], 1)
        self.assertFalse((self.engine.source / job['source']).exists())
        self.assertTrue((self.engine.output / actual['output']).is_file())

    def test_cleanup_after_original_fallback(self):
        job = self.make_video(efficient=True)
        before = (self.engine.source / job['source']).read_bytes()
        self.engine.update_settings({'delete_input': True, 'profile': 'quality'})
        self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        self.assertEqual(actual['output_kind'], 'original')
        self.assertFalse((self.engine.source / job['source']).exists())
        self.assertEqual((self.engine.output / actual['output']).read_bytes(), before)

    def test_publish_failure_never_deletes_source(self):
        job = self.make_video()
        self.engine.update_settings({'delete_input': True})
        with patch('app.engine.os.link', side_effect=OSError('Disk unavailable')):
            self.engine.process_job(job)
        self.assertTrue((self.engine.source / job['source']).is_file())
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'failed')

    def test_cleanup_permission_error_can_be_retried_without_reencoding(self):
        job = self.make_video()
        source = self.engine.source / job['source']
        self.engine.update_settings({'delete_input': True})
        unlink = Path.unlink
        def refuse_source(path, *args, **kwargs):
            if path == source:
                raise PermissionError('Read-only input')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', refuse_source):
            self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        self.assertEqual(actual['status'], 'completed')
        self.assertIn('Read-only input', actual['cleanup_error'])
        self.assertTrue(source.exists())
        self.engine.retry(job['id'])
        with patch.object(self.engine, 'run_process', side_effect=AssertionError('Must not reencode')):
            self.engine.process_job(job)
        self.assertFalse(source.exists())
        self.assertIsNone(self.engine.snapshot()['jobs'][0]['cleanup_error'])

    def test_crash_after_source_removed_recovers_without_input(self):
        job = self.make_video()
        self.engine.update_settings({'delete_input': True})
        update = self.engine.update
        def interrupted_update(job_id, **fields):
            if fields.get('source_removed') == 1:
                raise KeyboardInterrupt()
            return update(job_id, **fields)
        with patch.object(self.engine, 'update', interrupted_update):
            with self.assertRaises(KeyboardInterrupt):
                self.engine.process_job(job)
        self.assertFalse((self.engine.source / job['source']).exists())
        self.engine.process_job(job)
        self.assertEqual(self.engine.snapshot()['jobs'][0]['status'], 'completed')
        self.assertEqual(self.engine.snapshot()['jobs'][0]['source_removed'], 1)

    def test_changed_input_not_deleted_on_cleanup_retry(self):
        job = self.make_video()
        source = self.engine.source / job['source']
        self.engine.process_job(job)
        actual = self.engine.snapshot()['jobs'][0]
        record = {'output': actual['output'], 'sha256': self.engine.hash_file(self.engine.output / actual['output']),
                  'delete_input': True, 'source_sha256': self.engine.hash_file(source)}
        source.write_bytes(b'a new upload')
        receipt = self.engine.config / f"receipt-{job['id']}.json"
        receipt.write_text(json.dumps(record))
        self.engine.process_job(job)
        self.assertEqual(source.read_bytes(), b'a new upload')
        self.assertIsNotNone(self.engine.snapshot()['jobs'][0]['cleanup_error'])

    def test_working_hours_daytime_and_boundaries(self):
        settings = self.engine.update_settings({'schedule_enabled': True, 'timezone': 'UTC', 'schedule_days': [0], 'schedule_start': '09:00', 'schedule_end': '17:00'})
        for hour, expected in ((8, False), (9, True), (16, True), (17, False)):
            self.assertEqual(self.engine.within_working_hours(settings, datetime(2026, 11, 2, hour, tzinfo=timezone.utc)), expected)
        self.assertFalse(self.engine.within_working_hours(settings, datetime(2026, 11, 3, 10, tzinfo=timezone.utc)))

    def test_overnight_uses_start_day_and_week_wrap(self):
        settings = self.engine.update_settings({'schedule_enabled': True, 'timezone': 'UTC', 'schedule_days': [6], 'schedule_start': '22:00', 'schedule_end': '07:00'})
        self.assertTrue(self.engine.within_working_hours(settings, datetime(2026, 11, 1, 23, tzinfo=timezone.utc)))
        self.assertTrue(self.engine.within_working_hours(settings, datetime(2026, 11, 2, 6, tzinfo=timezone.utc)))
        self.assertFalse(self.engine.within_working_hours(settings, datetime(2026, 11, 2, 7, tzinfo=timezone.utc)))
        self.assertFalse(self.engine.within_working_hours(settings, datetime(2026, 11, 2, 23, tzinfo=timezone.utc)))

    def test_schedule_timezone_dst_and_all_day(self):
        settings = self.engine.update_settings({'schedule_enabled': True, 'timezone': 'Europe/Amsterdam', 'schedule_start': '09:00', 'schedule_end': '10:00'})
        self.assertTrue(self.engine.within_working_hours(settings, datetime(2026, 7, 1, 7, tzinfo=timezone.utc)))
        self.assertTrue(self.engine.within_working_hours(settings, datetime(2026, 11, 1, 8, tzinfo=timezone.utc)))
        settings = self.engine.update_settings({'schedule_start': '00:00', 'schedule_end': '00:00'})
        self.assertTrue(self.engine.within_working_hours(settings, datetime(2026, 11, 1, 23, tzinfo=timezone.utc)))


class ApiTests(unittest.TestCase):
    tearDown = EngineTests.tearDown

    def setUp(self):
        EngineTests.setUp(self)
        self.app = create_app(self.engine)
        self.app.testing = True
        self.client = self.app.test_client()
        self.headers = {'X-EncodeHarbor': '1'}

    def test_direct_access_and_cross_site_protection(self):
        response = self.client.get('/api/dashboard')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Set-Cookie', response.headers)
        self.assertEqual(self.client.post('/api/settings', json={'paused': True}).status_code, 403)
        self.assertEqual(self.client.post('/api/settings', json={'paused': True}, headers=self.headers | {'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
        self.assertEqual(self.client.post('/api/settings', json={'paused': True}, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 200)

    def test_no_accounts_or_login_endpoints(self):
        for name in ('admin-password.txt', 'password.hash', 'session.key'):
            self.assertFalse((self.engine.config / name).exists())
        self.assertEqual(self.client.get('/api/session').status_code, 404)
        self.assertEqual(self.client.post('/api/login', json={}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.post('/api/logout', json={}, headers=self.headers).status_code, 404)

    def test_headers_and_no_file_exposure(self):
        response = self.client.get('/')
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
        response.close()
        self.assertEqual(self.client.get('/config/admin-password.txt').status_code, 404)
        self.assertEqual(self.client.get('/output/video.mp4').status_code, 404)


if __name__ == '__main__':
    unittest.main()
