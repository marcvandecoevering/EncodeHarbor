"""Single-worker queue with verified publication and opt-in source cleanup."""
import contextlib
from datetime import datetime
import hashlib
import json
import logging
import math
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOG = logging.getLogger(__name__)
VERSION = '1.0.0'
EXTENSIONS = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.mts', '.m2ts'}
PROFILES = {'quality': 18, 'balanced': 23, 'compact': 28}
DEFAULTS = {'profile': 'balanced', 'threads': 2, 'settle_seconds': 30,
            'reserve_gb': 2, 'paused': False, 'delete_input': False,
            'schedule_enabled': False, 'schedule_start': '22:00', 'schedule_end': '07:00',
            'schedule_days': [0, 1, 2, 3, 4, 5, 6], 'timezone': 'Europe/Amsterdam'}
ACTIVE = ('probing', 'encoding', 'validating', 'publishing')


class Interrupted(Exception):
    pass


def signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def safe_path(root, relative):
    """Reject traversal and every symlink component, including symlinks inside root."""
    rel = Path(relative)
    if rel.is_absolute() or '..' in rel.parts or not rel.parts:
        raise ValueError('Invalid relative path')
    candidate = root / rel
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError('Symbolic links are not supported')
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError('Path is outside the mounted folder')
    return candidate


class Engine:
    def __init__(self, config, source, output, work):
        self.config, self.source, self.output, self.work = map(
            lambda p: Path(p).resolve(), (config, source, output, work))
        roots = (self.config, self.source, self.output, self.work)
        for i, a in enumerate(roots):
            for b in roots[i + 1:]:
                if a.is_relative_to(b) or b.is_relative_to(a):
                    raise ValueError('Config, input, output and work must be separate, non-nested folders')
        if not self.source.is_dir():
            raise ValueError('Input folder is missing')
        for root in (self.config, self.output, self.work):
            root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.config / 'queue.sqlite3'
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.seen = {}
        self.scan_lock = threading.Lock()
        self.settings_lock = threading.Lock()
        self.process_lock = threading.Lock()
        self.process = None
        self.last_scan = None
        self.scan_error = None
        self.worker_error = None
        self.threads = []
        with self.db() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL,
                    source TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued', progress REAL NOT NULL DEFAULT 0,
                    profile TEXT, duration REAL, output TEXT, output_size INTEGER,
                    error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS jobs_status_id ON jobs(status,id);
            ''')
            db.execute('INSERT OR IGNORE INTO settings VALUES (1,?)', (json.dumps(DEFAULTS),))
            columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            for name, definition in {'output_kind': 'TEXT', 'cleanup_error': 'TEXT', 'source_removed': 'INTEGER DEFAULT 0'}.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
            db.execute("UPDATE jobs SET status='queued',progress=0,error='Resumed after restart' WHERE status IN ('probing','encoding','validating','publishing')")

    @contextlib.contextmanager
    def db(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def settings(self):
        with self.db() as db:
            stored = json.loads(db.execute('SELECT value FROM settings WHERE id=1').fetchone()[0])
            return DEFAULTS | {key: value for key, value in stored.items() if key in DEFAULTS}

    def update_settings(self, changes):
        if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
            raise ValueError('Unknown settings')
        with self.settings_lock:
            value = self.settings() | changes
            if value['profile'] not in PROFILES:
                raise ValueError('Unknown quality profile')
            for key, lo, hi in (('threads', 1, 32), ('settle_seconds', 5, 3600), ('reserve_gb', 1, 10000)):
                if type(value[key]) is not int or not lo <= value[key] <= hi:
                    raise ValueError(f'{key} must be a whole number between {lo} and {hi}')
            if any(type(value[key]) is not bool for key in ('paused', 'delete_input', 'schedule_enabled')):
                raise ValueError('Invalid switch value')
            for key in ('schedule_start', 'schedule_end'):
                if not isinstance(value[key], str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value[key]):
                    raise ValueError('Working hours must use HH:MM')
            days = value['schedule_days']
            if not isinstance(days, list) or not days or any(type(day) is not int or not 0 <= day <= 6 for day in days) or len(set(days)) != len(days):
                raise ValueError('Choose at least one valid working day')
            try:
                if not isinstance(value['timezone'], str):
                    raise ValueError('Choose a valid IANA time zone')
                ZoneInfo(value['timezone'])
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError('Choose a valid IANA time zone, such as Europe/Amsterdam')
            with self.db() as db:
                db.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(value),))
        self.wake.set()
        return value

    def within_working_hours(self, settings=None, now=None):
        settings = settings or self.settings()
        if not settings['schedule_enabled']:
            return True
        now = (now or datetime.now(ZoneInfo(settings['timezone']))).astimezone(ZoneInfo(settings['timezone']))
        minute = now.hour * 60 + now.minute
        start, end = [int(t[:2]) * 60 + int(t[3:]) for t in (settings['schedule_start'], settings['schedule_end'])]
        day = now.weekday()
        if start == end:
            return day in settings['schedule_days']
        if start < end:
            return day in settings['schedule_days'] and start <= minute < end
        # Overnight windows belong to the day on which they start.
        return (day in settings['schedule_days'] and minute >= start) or ((day - 1) % 7 in settings['schedule_days'] and minute < end)

    def update(self, job_id, **fields):
        fields['updated'] = time.time()
        with self.db() as db:
            db.execute('UPDATE jobs SET ' + ','.join(f'{key}=?' for key in fields) + ' WHERE id=?',
                       [*fields.values(), job_id])

    def retry(self, job_id):
        with self.db() as db:
            result = db.execute("UPDATE jobs SET status='queued',progress=0,error=NULL,updated=? WHERE id=? AND (status IN ('failed','skipped') OR cleanup_error IS NOT NULL)", (time.time(), job_id))
            if not result.rowcount:
                raise ValueError('Only failed, skipped or incomplete cleanup jobs can be retried')
        self.wake.set()

    def scan(self):
        if not self.scan_lock.acquire(blocking=False):
            return
        try:
            if not self.source.is_dir():
                raise OSError('Input folder is unavailable')
            now = time.monotonic()
            settle = self.settings()['settle_seconds']
            present = set()
            for directory, dirs, files in os.walk(self.source, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
                dirs[:] = [d for d in dirs if not d.startswith('.') and not (Path(directory) / d).is_symlink()]
                for name in files:
                    if self.stop.is_set():
                        return
                    path = Path(directory) / name
                    if name.startswith('.') or path.suffix.lower() not in EXTENSIONS or path.is_symlink():
                        continue
                    relative = path.relative_to(self.source).as_posix()
                    try:
                        size, mtime = signature(path)
                    except FileNotFoundError:
                        continue
                    if not size:
                        continue
                    present.add(relative)
                    previous = self.seen.get(relative)
                    if not previous or previous[:2] != (size, mtime):
                        self.seen[relative] = (size, mtime, now)
                        continue
                    if now - previous[2] < settle:
                        continue
                    digest = hashlib.sha256(f'{relative}\0{size}\0{mtime}'.encode()).hexdigest()
                    with self.db() as db:
                        db.execute('INSERT OR IGNORE INTO jobs (fingerprint,source,size,mtime,created,updated) VALUES (?,?,?,?,?,?)',
                                   (digest, relative, size, mtime, time.time(), time.time()))
            self.seen = {key: value for key, value in self.seen.items() if key in present}
            self.last_scan = time.time()
            self.scan_error = None
        except Exception as exc:
            self.scan_error = str(exc)
            LOG.exception('Input scan failed')
        finally:
            self.scan_lock.release()

    def probe(self, path):
        result = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                                 '-show_format', '-show_streams', '-of', 'json', str(path)],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise ValueError('Cannot read this video. It may be incomplete or unsupported.')
        data = json.loads(result.stdout)
        videos = [s for s in data['streams'] if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')]
        if not videos:
            raise ValueError('No video stream found')
        video = videos[0]
        duration = float(data.get('format', {}).get('duration', video.get('duration', 0)))
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Video has no valid duration')
        return data, video, duration

    def space_check(self, needed, settings):
        reserve = settings['reserve_gb'] * 1024 ** 3
        for root in (self.work, self.output):
            if shutil.disk_usage(root).free < reserve + needed:
                raise ValueError(f'Not enough free space on {root.name}. Free space must exceed the reserve plus working space.')

    def check_source(self, job):
        path = safe_path(self.source, job['source'])
        if signature(path) != (job['size'], job['mtime']):
            raise ValueError('Source changed. Its new version will be picked up by the scanner.')
        return path

    def run_process(self, args, job, duration=None, settings=None):
        if self.stop.is_set():
            raise Interrupted()
        # stderr goes to a bounded-tail diagnostic file, never into an unread PIPE.
        log_path = self.work / f"job-{job['id']}.log"
        with log_path.open('wb') as log:
            with self.process_lock:
                if self.stop.is_set():
                    raise Interrupted()
                process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=log, text=True, bufsize=1)
                self.process = process
            try:
                last = 0
                for line in process.stdout:
                    if self.stop.is_set():
                        process.terminate()
                        raise Interrupted()
                    if duration and line.startswith('out_time_us=') and time.monotonic() - last >= 1:
                        try:
                            progress = min(99, max(0, int(line.strip().split('=')[1]) / 1e6 / duration * 100))
                        except ValueError:
                            continue
                        self.update(job['id'], progress=progress)
                        self.space_check(0, settings)
                        last = time.monotonic()
                code = process.wait()
                if self.stop.is_set():
                    raise Interrupted()
                if code:
                    raise ValueError('FFmpeg could not process the video. The source may contain damaged or unsupported streams.')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                process.stdout.close()
                with self.process_lock:
                    self.process = None
        log_path.unlink(missing_ok=True)

    @staticmethod
    def sync_directory(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def finish_publication(self, job, record, receipt):
        target = safe_path(self.output, record['output'])
        if self.hash_file(target) != record['sha256']:
            raise ValueError('Published output no longer matches its verification receipt. Input retained.')
        self.update(job['id'], status='publishing', progress=100, output=record['output'],
                    output_size=target.stat().st_size, output_kind=record.get('kind', 'compressed'), cleanup_error=None)
        if record.get('delete_input'):
            try:
                source = safe_path(self.source, job['source'])
                if source.exists():
                    self.check_source(job)
                    if self.hash_file(source) != record['source_sha256']:
                        raise ValueError('Source contents changed. Input retained.')
                    self.check_source(job)
                    source.unlink()
                    self.sync_directory(source.parent)
                self.update(job['id'], source_removed=1)
            except Exception as exc:
                self.update(job['id'], status='completed', cleanup_error=f'Output is safe, but input could not be removed: {exc}'[:500])
                return
        self.update(job['id'], status='completed')
        receipt.unlink(missing_ok=True)

    def publish(self, job, candidate, kind, settings, source_sha256):
        relative = Path(job['source'])
        suffix = relative.suffix if kind == 'original' else '.mp4'
        output_rel = (relative.parent / f"{relative.stem}-{job['fingerprint'][:12]}{suffix}").as_posix()
        target = safe_path(self.output, output_rel)
        receipt = self.config / f"receipt-{job['id']}.json"
        result_size = candidate.stat().st_size
        self.space_check(result_size, settings)
        self.update(job['id'], status='publishing')
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_path(self.output, output_rel)
        stage = target.parent / f".encodeharbor-{job['id']}.part"
        stage.unlink(missing_ok=True)
        try:
            expected = self.hash_file(candidate)
            with candidate.open('rb') as src, stage.open('xb') as dst:
                while block := src.read(1024 * 1024):
                    if self.stop.is_set():
                        raise Interrupted()
                    dst.write(block)
                dst.flush()
                os.fsync(dst.fileno())
            if self.hash_file(stage) != expected:
                raise ValueError('Output copy verification failed. Input retained.')
            self.check_source(job)
            if self.hash_file(self.check_source(job)) != source_sha256:
                raise ValueError('Source contents changed during processing. Input retained.')
            record = {'output': output_rel, 'sha256': expected, 'kind': kind,
                      'delete_input': settings['delete_input'], 'source_sha256': source_sha256}
            pending_receipt = receipt.with_suffix('.tmp')
            with pending_receipt.open('w') as file:
                json.dump(record, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(pending_receipt, receipt)
            self.sync_directory(self.config)
            os.link(stage, target)
            directory = target.parent
            while True:
                self.sync_directory(directory)
                if directory == self.output:
                    break
                directory = directory.parent
            self.finish_publication(job, record, receipt)
        finally:
            stage.unlink(missing_ok=True)

    def process_job(self, job):
        job_id = job['id']
        temporary = self.work / f'job-{job_id}.mp4'
        stage = None
        try:
            settings = self.settings()
            self.update(job_id, status='probing', progress=0, error=None, profile=settings['profile'])
            # Recovery must happen before reading input: a crash may follow its removal.
            receipt = self.config / f'receipt-{job_id}.json'
            if receipt.exists():
                recorded = json.loads(receipt.read_text())
                if safe_path(self.output, recorded['output']).exists():
                    self.finish_publication(job, recorded, receipt)
                    return
            source = self.check_source(job)
            source_sha256 = self.hash_file(source)
            _, video, duration = self.probe(source)
            if video.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
                self.publish(job, source, 'original', settings, source_sha256)
                return
            self.update(job_id, duration=duration)
            self.space_check(job['size'] * 2, settings)
            relative = Path(job['source'])
            output_rel = (relative.parent / f"{relative.stem}-{job['fingerprint'][:12]}.mp4").as_posix()
            target = safe_path(self.output, output_rel)
            if target.exists():
                raise ValueError('An output file already exists. It was not overwritten.')
            temporary.unlink(missing_ok=True)
            self.update(job_id, status='encoding')
            args = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                    '-protocol_whitelist', 'file,pipe', '-threads', str(settings['threads']), '-i', str(source),
                    '-map', f"0:{video['index']}", '-map', '0:a:0?', '-map_metadata', '-1', '-map_chapters', '-1',
                    '-c:v', 'libx264', '-preset', 'medium', '-crf', str(PROFILES[settings['profile']]),
                    '-threads', str(settings['threads']), '-filter_threads', str(settings['threads']),
                    '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '128k', '-fps_mode', 'passthrough', '-movflags', '+faststart',
                    '-progress', 'pipe:1', '-nostats', str(temporary)]
            self.run_process(args, job, duration, settings)
            self.check_source(job)
            self.update(job_id, status='validating', progress=99)
            _, encoded, actual_duration = self.probe(temporary)
            if encoded['codec_name'] != 'h264' or abs(actual_duration - duration) > max(2, duration * .02):
                raise ValueError('Output validation failed: codec or duration mismatch')
            self.run_process(['ffmpeg', '-v', 'error', '-xerror', '-nostdin', '-threads', str(settings['threads']),
                              '-i', str(temporary), '-map', '0:v:0', '-map', '0:a:0?', '-f', 'null', '-'], job)
            result_size = temporary.stat().st_size
            kind = 'original' if result_size >= job['size'] else 'compressed'
            self.publish(job, source if kind == 'original' else temporary, kind, settings, source_sha256)
        except Interrupted:
            self.update(job_id, status='queued', progress=0, error='Waiting to resume')
        except Exception as exc:
            LOG.warning('Job %s failed: %s', job_id, exc)
            self.update(job_id, status='failed', error=str(exc)[:500])
        finally:
            temporary.unlink(missing_ok=True)
            (self.work / f'job-{job_id}.log').unlink(missing_ok=True)
            if stage:
                stage.unlink(missing_ok=True)

    @staticmethod
    def hash_file(path):
        digest = hashlib.sha256()
        with path.open('rb') as file:
            while block := file.read(1024 * 1024):
                digest.update(block)
        return digest.hexdigest()

    def snapshot(self, status='all', query='', page=1):
        where, values = [], []
        if status == 'active':
            where.append("status IN ('queued','probing','encoding','validating','publishing')")
        elif status in ('completed', 'failed', 'skipped'):
            where.append('status=?')
            values.append(status)
        elif status != 'all':
            raise ValueError('Unknown filter')
        if query:
            where.append("source LIKE ? ESCAPE '\\'")
            values.append('%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
        clause = ' WHERE ' + ' AND '.join(where) if where else ''
        with self.db() as db:
            counts = {row['status']: row['n'] for row in db.execute('SELECT status,count(*) AS n FROM jobs GROUP BY status')}
            saved = db.execute("SELECT coalesce(sum(max(0,size-output_size)),0) FROM jobs WHERE status='completed'").fetchone()[0]
            total = db.execute('SELECT count(*) FROM jobs' + clause, values).fetchone()[0]
            jobs = [dict(row) for row in db.execute('SELECT * FROM jobs' + clause + ' ORDER BY id DESC LIMIT 30 OFFSET ?', [*values, (page - 1) * 30])]
        settings = self.settings()
        return {'version': VERSION, 'settings': settings, 'counts': counts, 'saved_bytes': saved,
                'within_working_hours': self.within_working_hours(settings),
                'jobs': jobs, 'total': total, 'page': page, 'pages': max(1, math.ceil(total / 30)),
                'last_scan': self.last_scan, 'scan_error': self.scan_error, 'worker_error': self.worker_error,
                'settling': sum(1 for v in list(self.seen.values()) if time.monotonic() - v[2] < settings['settle_seconds']),
                'output_free': shutil.disk_usage(self.output).free,
                'paths': {'input': str(self.source), 'output': str(self.output), 'work': str(self.work)}}

    def scan_loop(self):
        while not self.stop.is_set():
            self.scan()
            self.stop.wait(3)

    def worker_loop(self):
        while not self.stop.is_set():
            try:
                settings = self.settings()
                if not settings['paused'] and self.within_working_hours(settings):
                    with self.db() as db:
                        row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
                    if row:
                        self.process_job(dict(row))
                        continue
                self.worker_error = None
            except Exception as exc:
                self.worker_error = str(exc)
                LOG.exception('Worker error')
            self.wake.wait(1)
            self.wake.clear()

    def start(self):
        for target in (self.scan_loop, self.worker_loop):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self.threads.append(thread)

    def shutdown(self):
        self.stop.set()
        self.wake.set()
        with self.process_lock:
            if self.process and self.process.poll() is None:
                self.process.terminate()
        for thread in self.threads:
            thread.join(timeout=10)
