'use strict';
const $ = (id) => document.getElementById(id);
let view = 'overview', page = 1, snapshot = null, settingsLoaded = false, requestId = 0;
const labels = {queued: 'Queued', probing: 'Reading', encoding: 'Encoding', validating: 'Verifying', publishing: 'Finishing', completed: 'Completed', skipped: 'Skipped', failed: 'Needs attention'};
const profiles = {quality: 'High quality', balanced: 'Balanced quality', compact: 'Small file'};
function bytes(value) {
  if (!value) return '0 B';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  const i = Math.min(4, Math.floor(Math.log(value) / Math.log(1024)));
  return `${(value / 1024 ** i).toFixed(i && value / 1024 ** i < 10 ? 1 : 0)} ${units[i]}`;
}
async function api(path, body) {
  const options = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json', 'X-EncodeHarbor': '1'}, body: JSON.stringify(body)};
  const response = await fetch(`/api/${path}`, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || 'Could not complete the request');
  }
  return data;
}
function notice(message) { $('notice').textContent = message; $('notice').hidden = !message; }
function route() {
  const selected = location.hash.slice(1);
  view = ['overview', 'queue', 'settings'].includes(selected) ? selected : 'overview';
  for (const name of ['overview', 'queue', 'settings']) $(`view-${name}`).hidden = name !== view;
  document.querySelectorAll('[data-view]').forEach(link => { link.classList.toggle('active', link.dataset.view === view); if (link.dataset.view === view) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
  $('breadcrumb').textContent = `Workspace / ${view === 'queue' ? 'All files' : view[0].toUpperCase() + view.slice(1)}`;
  page = 1;
  refresh();
}
function renderJobs(container, jobs, filtered) {
  container.replaceChildren();
  if (!jobs.length) {
    const empty = document.createElement('div'); empty.className = 'empty';
    const icon = document.createElement('div'); icon.className = 'empty-icon'; icon.textContent = '↓';
    const title = document.createElement('h3'); title.textContent = filtered ? 'No matching files' : 'Ready when your files are.';
    const text = document.createElement('p'); text.textContent = filtered ? 'Try another filename or status.' : 'Add a video to your input folder. Stable files appear here automatically.';
    empty.append(icon, title, text); container.append(empty); return;
  }
  for (const job of jobs) {
    const row = $('job-template').content.cloneNode(true);
    row.querySelector('.job-title').textContent = job.source;
    let meta = bytes(job.size);
    if (job.duration) meta += ` · ${Math.floor(job.duration / 60)}:${String(Math.floor(job.duration % 60)).padStart(2, '0')}`;
    if (job.profile) meta += ` · ${profiles[job.profile] || job.profile}`;
    if (job.source_removed) meta += ' · Input removed';
    row.querySelector('.job-meta').textContent = meta;
    const status = row.querySelector('.status'); status.textContent = labels[job.status] || job.status; status.classList.add(job.status);
    if (job.status === 'encoding') {
      const progress = row.querySelector('progress'); progress.hidden = false; progress.value = job.progress;
      progress.setAttribute('aria-label', `Encoding ${job.source}`);
      status.textContent = `${Math.round(job.progress)}%`;
    }
    if (job.status === 'completed') {
      const reduction = Math.round((1 - job.output_size / job.size) * 100);
      row.querySelector('.job-result').textContent = job.output_kind === 'original' ? `${bytes(job.output_size)} · Original` : `${bytes(job.output_size)}${reduction >= 0 ? ` · −${reduction}%` : ` · +${-reduction}%`}`;
      row.querySelector('.job-result').title = job.output;
    }
    if (job.cleanup_error || (job.error && ['failed', 'skipped'].includes(job.status))) {
      const error = row.querySelector('.job-error'); error.hidden = false; error.textContent = job.cleanup_error || job.error;
    }
    if (job.cleanup_error || ['failed', 'skipped'].includes(job.status)) {
      const retry = row.querySelector('.retry'); retry.hidden = false;
      retry.setAttribute('aria-label', `Retry ${job.source}`);
      retry.addEventListener('click', () => action(retry, () => api(`jobs/${job.id}/retry`, {})));
    }
    container.append(row);
  }
}
async function refresh() {
  const id = ++requestId;
  try {
    const params = new URLSearchParams({page: String(page), status: view === 'queue' ? $('filter').value : 'all', q: view === 'queue' ? $('search').value : ''});
    const data = await api(`dashboard?${params}`);
    if (id !== requestId) return;
    snapshot = data;
    const active = ['queued','probing','encoding','validating','publishing'].reduce((n,s) => n + (data.counts[s] || 0), 0);
    const total = Object.values(data.counts).reduce((n,v) => n + v, 0);
    $('saved').textContent = bytes(data.saved_bytes);
    $('completed').textContent = data.counts.completed || 0;
    $('pending').textContent = active;
    $('nav-count').textContent = total;
    $('recent-count').textContent = total;
    $('version').textContent = `v${data.version}`;
    $('hero-profile').textContent = profiles[data.settings.profile];
    $('pause').textContent = data.settings.paused ? 'Resume queue' : 'Pause queue';
    const running = ['probing','encoding','validating','publishing'].some(s => data.counts[s]);
    $('engine-label').textContent = running ? 'Engine running' : data.settings.paused ? 'Queue paused' : !data.within_working_hours ? 'Outside working hours' : 'Watching for files';
    $('engine-dot').className = data.settings.paused || !data.within_working_hours ? 'dot paused' : 'dot';
    $('queue-note').textContent = data.settling ? `${data.settling} file(s) settling` : data.settings.paused ? 'Next job starts when resumed' : !data.within_working_hours ? 'Waiting for working hours' : active ? 'One file at a time' : 'Ready for the next job';
    notice(data.scan_error || data.worker_error || '');
    if (view === 'overview') renderJobs($('recent-jobs'), data.jobs.slice(0, 5), false);
    if (view === 'queue') {
      renderJobs($('all-jobs'), data.jobs, Boolean($('search').value || $('filter').value !== 'all'));
      $('page-label').textContent = `Page ${data.page} of ${data.pages} · ${data.total} files`;
      $('previous').disabled = page <= 1; $('next').disabled = page >= data.pages;
    }
    if (!settingsLoaded) {
      document.querySelector(`input[name="profile"][value="${data.settings.profile}"]`).checked = true;
      $('threads').value = data.settings.threads; $('settle').value = data.settings.settle_seconds;
      $('reserve').value = data.settings.reserve_gb; $('delete-input').checked = data.settings.delete_input;
      $('schedule-enabled').checked = data.settings.schedule_enabled;
      $('schedule-start').value = data.settings.schedule_start;
      $('schedule-end').value = data.settings.schedule_end;
      $('schedule-timezone').value = data.settings.timezone;
      document.querySelectorAll('[name="schedule-day"]').forEach(input => { input.checked = data.settings.schedule_days.includes(Number(input.value)); });
      $('schedule-fields').hidden = !data.settings.schedule_enabled;
      for (const name of ['input', 'output', 'work']) $(`path-${name}`).textContent = data.paths[name];
      settingsLoaded = true;
    }
  } catch (error) {
    notice(error.message); $('engine-label').textContent = 'Connection interrupted'; $('engine-dot').className = 'dot offline';
  }
}
async function action(button, fn) {
  button.disabled = true;
  try { await fn(); await refresh(); } catch (error) { notice(error.message); }
  finally { button.disabled = false; }
}
$('scan').addEventListener('click', () => action($('scan'), () => api('scan', {})));
$('pause').addEventListener('click', () => action($('pause'), () => api('settings', {paused: !snapshot.settings.paused})));
$('settings-form').addEventListener('submit', async (event) => {
  event.preventDefault(); const button = event.submitter; button.disabled = true;
  try {
    await api('settings', {profile: document.querySelector('input[name="profile"]:checked').value,
      threads: Number($('threads').value), settle_seconds: Number($('settle').value), reserve_gb: Number($('reserve').value), delete_input: $('delete-input').checked,
      schedule_enabled: $('schedule-enabled').checked, schedule_start: $('schedule-start').value, schedule_end: $('schedule-end').value,
      timezone: $('schedule-timezone').value, schedule_days: [...document.querySelectorAll('[name="schedule-day"]:checked')].map(input => Number(input.value))});
    $('settings-message').textContent = 'Settings saved.'; await refresh();
  } catch (error) { $('settings-message').textContent = error.message; }
  finally { button.disabled = false; }
});
$('settings-form').addEventListener('input', () => { $('settings-message').textContent = ''; });
$('schedule-enabled').addEventListener('change', () => { $('schedule-fields').hidden = !$('schedule-enabled').checked; });
let searchTimer;
$('search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => {page = 1; refresh();}, 250); });
$('filter').addEventListener('change', () => {page = 1; refresh();});
$('previous').addEventListener('click', () => {page--; refresh();});
$('next').addEventListener('click', () => {page++; refresh();});
window.addEventListener('hashchange', route);
setInterval(() => {if (!document.hidden) refresh();}, 2500);
route();
