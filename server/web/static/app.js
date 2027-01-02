// ── Session expiry ───────────────────────────────────────────────────────────
// Any API call answered 401 (cookie expired, account removed) or an SPA page
// fetch bounced to /login means this browser is signed out: go sign in again.
(() => {
  const _origFetch = window.fetch.bind(window);
  let _redirecting = false;
  window.fetch = async (...args) => {
    const r = await _origFetch(...args);
    const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
    const apiCall = url.startsWith('/api/');
    if (!_redirecting && ((apiCall && r.status === 401 && !url.startsWith('/api/auth/')) ||
                          (r.redirected && new URL(r.url).pathname === '/login'))) {
      _redirecting = true;
      location.href = '/login';
    }
    return r;
  };
})();

// ── Playback log ─────────────────────────────────────────────────────────────
// A short rolling record of what the player and the <audio> element did, kept
// on the device (survives the app being frozen or killed). Phone-only problems —
// a notification cutting the music, a stream hanging — leave no trace anywhere
// else; this is what to copy and send when something misbehaves.
// Menu → "Playback log".

const _PBLOG_KEY = 'groove_playback_log';
let _pbLog = (() => { try { return JSON.parse(localStorage.getItem(_PBLOG_KEY) || '[]'); } catch { return []; } })();
let _pbLogSaveAt = 0;

function pbLog(msg) {
  const now = new Date();
  _pbLog.push(`${now.toTimeString().slice(0, 8)}.${String(now.getMilliseconds()).padStart(3, '0')} ${msg}`);
  if (_pbLog.length > 250) _pbLog.splice(0, _pbLog.length - 250);
  if (!_pbShipTimer) _pbShipTimer = setTimeout(_shipPbLog, 2500);
  if (now - _pbLogSaveAt > 400) {                  // don't hammer storage on bursts of events
    _pbLogSaveAt = +now;
    try {
      localStorage.setItem(_PBLOG_KEY, JSON.stringify(_pbLog.slice(-150)));
      localStorage.setItem(_PBLOG_UNSENT_KEY, String(_pbLog.length - _pbSent));
    } catch {}
  }
}

// New log lines are sent to the server shortly after they appear and when the app
// goes to the background — the moment a phone is about to freeze the page.
// How many lines were not yet sent when the app last ran (counted from the end,
// because the stored log is trimmed): after being killed, those are exactly the
// lines that explain what happened — they go out as soon as the app starts again.
const _PBLOG_UNSENT_KEY = 'groove_playback_log_unsent';
let _pbSent = (() => {
  const u = parseInt(localStorage.getItem(_PBLOG_UNSENT_KEY), 10);
  return Math.max(0, _pbLog.length - (Number.isFinite(u) ? u : _pbLog.length));
})();
let _pbShipTimer = null;
setTimeout(_shipPbLog, 2500);     // send what the previous run left behind
function _shipPbLog() {
  clearTimeout(_pbShipTimer);
  _pbShipTimer = null;
  if (_pbSent > _pbLog.length) _pbSent = 0;          // the log was cleared
  const lines = _pbLog.slice(_pbSent);
  if (!lines.length) return;
  _pbSent = _pbLog.length;
  try { localStorage.setItem(_PBLOG_UNSENT_KEY, '0'); } catch {}
  const body = JSON.stringify({device: localStorage.getItem('groove_device_id_base') || '?', lines});
  // sendBeacon survives the page being frozen/closed; fall back to fetch
  if (!(navigator.sendBeacon && navigator.sendBeacon('/api/client_log', new Blob([body], {type: 'application/json'})))) {
    fetch('/api/client_log', {method: 'POST', headers: {'Content-Type': 'application/json'}, body, keepalive: true}).catch(() => {});
  }
}
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') _shipPbLog(); });
window.addEventListener('pagehide', _shipPbLog);

function _audioState() {
  const a = document.getElementById('player-audio');
  if (!a) return 'no-audio';
  return `t=${a.currentTime.toFixed(1)} paused=${a.paused} ready=${a.readyState} net=${a.networkState} vis=${document.visibilityState}`;
}

// ── Queue ─────────────────────────────────────────────────────────────────────

let _queuePollTimer = null;

function toggleQueue() {
  toggleDownloadsPopover();
}

function _startQueuePoll() {
  _stopQueuePoll();
  _queuePollTimer = setInterval(loadFullQueue, 3000);
}

function _stopQueuePoll() {
  if (_queuePollTimer) { clearInterval(_queuePollTimer); _queuePollTimer = null; }
}

const _STATUS_ORDER = { downloading: 0, queued: 1, failed: 2, completed: 3, cancelled: 4 };
const _STATUS_LABEL = {
  queued:      { text: 'queued',      cls: 'status-queued' },
  downloading: { text: 'downloading', cls: 'status-downloading' },
  completed:   { text: 'done',        cls: 'status-done' },
  failed:      { text: 'failed',      cls: 'status-failed' },
  cancelled:   { text: 'cancelled',   cls: 'status-cancelled' },
};

function _queueItemHtml(item) {
  const sl = _STATUS_LABEL[item.status] || { text: item.status, cls: '' };
  const showProgress = item.status === 'downloading';
  const showCancel   = item.status === 'queued' || item.status === 'downloading';
  // retry_download() (database.py) never touches download_url/candidates_json,
  // so this re-attempts the exact same peer/URL first — already correct
  // backend behavior, just never exposed in the UI before. Per-item (not
  // grouped like "Find another source" below) since every row has a
  // download_url regardless of source — youtube/bandcamp retry the same way.
  const showRetry = item.status === 'failed' || item.status === 'cancelled';
  const errMsg = item.error_message
    ? `<div class="queue-item-error">${escHtml(item.error_message.slice(0, 80))}</div>` : '';
  return `
  <div class="queue-item queue-item-${item.status}">
    <div class="queue-item-header">
      <span class="queue-item-title">${escHtml(item.title)}</span>
      <span class="queue-status-badge ${sl.cls}">${sl.text}</span>
    </div>
    <div class="queue-item-meta">
      ${item.artist ? escHtml(item.artist) + ' · ' : ''}
      <span class="source-badge source-${item.source}">${item.source}</span>
      ${item.format ? `· ${escHtml(item.format)}` : ''}
      ${item.bitrate_kbps ? `${item.bitrate_kbps}kbps` : ''}
      ${item.added_by ? `· <span class="track-added-by">${tr('for {0}', escHtml(item.added_by))}</span>` : ''}
    </div>
    ${showProgress ? `<div class="progress-bar"><div class="progress-fill" style="width:${item.progress_pct || 0}%"></div></div>` : ''}
    ${errMsg}
    ${item.waiting_on ? `<div class="queue-item-waiting">${item.queue_place
        ? tr("In {0}'s queue, place {1}", escHtml(item.waiting_on), item.queue_place)
        : tr("In {0}'s queue", escHtml(item.waiting_on))}
      <button class="btn btn-ghost btn-sm" onclick="downloadElsewhere(${item.id})">${tr('Another copy')}</button></div>` : ''}
    ${showCancel ? `<button class="btn-cancel" onclick="cancelDownload(${item.id})">${tr('Cancel')}</button>` : ''}
    ${showRetry ? `<button class="btn btn-ghost btn-sm" onclick="retryDownload(${item.id})">${tr('Retry same source')}</button>` : ''}
  </div>`;
}

// Waiting in someone's queue: stop asking them and get it from somebody else.
async function downloadElsewhere(downloadId) {
  try {
    const r = await fetch(`/api/downloads/${downloadId}/elsewhere`, {method: 'POST'});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { showToast(d.error || tr('Could not do that'), 'error'); return; }
    showToast(tr('Asking other people for it…'), 'info');
    setTimeout(loadFullQueue, 1500);
  } catch { showToast(tr('Could not do that'), 'error'); }
}

async function retryDownload(downloadId) {
  try {
    const r = await fetch(`/api/downloads/${downloadId}/retry`, {method: 'POST'});
    const res = await r.json();
    if (res.ok) { showToast(tr('Retrying…'), 'success'); loadFullQueue(); }
    else showToast(tr('Retry failed'), 'error');
  } catch (e) {
    showToast(tr('Network error'), 'error');
  }
}

let _altSourceCounter = 0;

// One "Find another source" action per (artist, album) group of failed Soulseek
// downloads — deliberately manual: a different peer's copy may be a different
// rip/edition, so switching source is a choice for the user, not automatic.
function _findAnotherSourceHtml(artist, album) {
  const panelId = `alt-src-${_altSourceCounter++}`;
  return `
  <div class="queue-alt-source">
    <button class="btn btn-ghost btn-sm" onclick="findAnotherSource(${escAttr(JSON.stringify(artist))}, ${escAttr(JSON.stringify(album))}, '${panelId}')">
      ${tr('Find another source for "{0}"', escHtml(album))}
    </button>
    <div id="${panelId}" class="queue-alt-source-panel"></div>
  </div>`;
}

async function findAnotherSource(artist, album, panelId) {
  const el = document.getElementById(panelId);
  if (!el) return;
  el.innerHTML = '<div class="album-peers-loading"><div class="spinner"></div><span>' + tr('Searching Soulseek…') + '</span></div>';
  try {
    const results = await fetch(
      `/api/search/album?artist=${encodeURIComponent(artist)}&album=${encodeURIComponent(album)}`
    ).then(r => r.json());
    _renderAlbumPeers(el, results, artist, album);
  } catch (e) {
    el.innerHTML = `<div class="disc-msg">${tr('Search failed: {0}', escHtmlR(String(e)))}</div>`;
  }
}

function renderQueue(items) {
  const list = document.getElementById('queue-list');
  if (!list) return;

  const active = items.filter(i => i.status === 'queued' || i.status === 'downloading');

  // Update mobile nav "Downloads" tab badge
  const navBadge = document.getElementById('nav-downloads-badge');
  if (navBadge) {
    navBadge.textContent = active.length;
    navBadge.classList.toggle('hidden', active.length === 0);
  }

  if (items.length === 0) {
    list.innerHTML = '<div class="queue-empty">' + tr('Queue is empty') + '</div>';
  } else {
    const sorted = [...items].sort((a, b) =>
      (_STATUS_ORDER[a.status] ?? 9) - (_STATUS_ORDER[b.status] ?? 9)
    );
    const shownGroups = new Set();
    list.innerHTML = sorted.map(item => {
      let html = _queueItemHtml(item);
      if (item.status === 'failed' && item.source === 'soulseek' && item.artist && item.album) {
        const key = item.artist + '::' + item.album;
        if (!shownGroups.has(key)) {
          shownGroups.add(key);
          html += _findAnotherSourceHtml(item.artist, item.album);
        }
      }
      return html;
    }).join('');
  }

  _renderDownloadsPopover(items);
  renderDownloadsPage();
}

async function loadFullQueue() {
  try {
    const r = await fetch('/api/queue');
    const items = await r.json();
    renderQueue(items);
  } catch {}
}

async function clearDoneQueue() {
  try {
    await fetch('/api/queue/clear_done', { method: 'POST' });
    await loadFullQueue();
  } catch {}
}

async function cancelDownload(id) {
  try {
    await fetch(`/api/download/${id}/cancel`, { method: 'POST' });
    await loadFullQueue();
  } catch {}
}

// ── Audio Player ──────────────────────────────────────────────────────────────

const _VINYL_COLORS = ['#e46a87','#2d678b','#f6f276','#7fb3c8','#f2a65a','#9cc79a','#d98fb0'];  // the cassette palette

// Single mirror of the server's PlayerState snapshot — current_track,
// queue, current_idx, radio_mode, active_device_id all read off this one
// object (reassigned wholesale in _onPlayerSnapshot) instead of each being
// its own separately-maintained variable. Kept multiple copies in sync by
// hand before; this removes that whole class of drift.
let _snapshot = {current_track: null, queue: [], current_idx: -1, radio_mode: false, active_device_id: null};
let _playerShuffle = false;

function _audio() { return document.getElementById('player-audio'); }

// ── Track preview (30s iTunes snippet, independent of the shared player) ──────
// Its own <audio> (#preview-audio, base.html) with none of _initAudio's
// listeners — no queue-advance on `ended`.
//
// While a preview plays, the real track is *held*: paused through the shared
// state (so every screen shows "paused" and no recovery path restarts it) and
// resumed when the preview ends. It used to be paused only on the local
// element, and the interruption-resume logic (built for calls/Siri) saw a
// pause the user hadn't asked for and started the track again ~1s later —
// so both played at once. The hold is shown as a strip above the player bar.
//
//   _preview = {btn, title, artist, hold: 'local'|'remote'|null,
//               prevUserPaused, sawPaused}
//
// Anything the user does to the real player (play, next, picking a track,
// another device resuming) ends the preview without the automatic resume.

function _previewAudioEl() { return document.getElementById('preview-audio'); }

let _preview = null;
let _previewTimeout = null;

function previewBtnHtml(artist, title, album) {
  const args = `${escAttr(JSON.stringify(artist))},${escAttr(JSON.stringify(title))},${escAttr(JSON.stringify(album || ''))}`;
  return `<button class="btn btn-icon preview-btn" onclick="event.stopPropagation();previewTrack(${args},this)" title="${tr('Preview')}">
    <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
  </button>`;
}

// A stale snapshot still saying "playing" can arrive right after we asked
// the server to pause; until our own pause has been seen, nothing may
// restart the held track (checked by _playAudio).
function _previewBlocksMain() {
  return !!(_preview && _preview.hold && !_preview.sawPaused);
}

// Pause the real track for the preview. Returns which kind of hold it is.
function _holdMainForPreview() {
  const main = _audio();
  if (_deviceIsActive && main && !main.paused) {
    _preview.prevUserPaused = _userPaused;
    _userPaused = true;            // keeps interruption/stall recovery off it
    main.pause();
    _sendPlayerCommand('pause');
    return 'local';
  }
  // Another device of mine is the speaker (personal room only — in a shared
  // jam room a preview on this phone must not stop everyone's music).
  if (!_deviceIsActive && _room === 'me' && _snapshot.status === 'playing' && _snapshot.active_device_id) {
    _sendPlayerCommand('pause');
    return 'remote';
  }
  return null;
}

function _releaseMainAfterPreview(p) {
  if (!p.hold) return;
  if (p.hold === 'local') {
    _userPaused = p.prevUserPaused;
    const main = _audio();
    // Only if nothing has changed underneath: still the speaker, still paused.
    if (_deviceIsActive && main && main.paused && main.src && _snapshot.status !== 'playing') {
      _userPaused = false;
      main.play()
        .then(() => _sendPlayerCommand('resume'))
        .catch(() => showToast(tr('Tap play to continue'), 'info'));
    }
  } else if (p.hold === 'remote') {
    if (!_deviceIsActive && _snapshot.status !== 'playing') _sendPlayerCommand('resume');
  }
}

// resume=false: the user took over the real player, leave it alone.
function _stopPreview(resume = true) {
  const p = _preview;
  _preview = null;
  const audio = _previewAudioEl();
  if (audio) { audio.pause(); audio.removeAttribute('src'); audio.onended = null; audio.ontimeupdate = null; }
  if (_previewTimeout) { clearTimeout(_previewTimeout); _previewTimeout = null; }
  _renderPreviewStrip();
  if (!p) return;
  if (p.btn) p.btn.classList.remove('previewing', 'loading');
  if (resume) _releaseMainAfterPreview(p);
  else if (p.hold === 'local') _userPaused = false;
}

// Called from the real player's paths (see _initAudio 'play', playerPlay,
// playerTogglePlay, _onPlayerSnapshot).
function _cancelPreviewForMain() {
  if (_preview) _stopPreview(false);
}

function _onPreviewSnapshot(snap) {
  if (!_preview || !_preview.hold) return;
  if (snap.status !== 'playing') { _preview.sawPaused = true; return; }
  // Paused by us, now playing again: someone resumed it (another device).
  if (_preview.sawPaused) _cancelPreviewForMain();
}

async function previewTrack(artist, title, album, btnEl) {
  const wasThisBtn = _preview && _preview.btn === btnEl;
  // Switching from one preview to another keeps the existing hold.
  const prevHold = _preview ? {hold: _preview.hold, prevUserPaused: _preview.prevUserPaused, sawPaused: _preview.sawPaused} : null;
  if (wasThisBtn) { _stopPreview(true); return; }   // second tap on the same button stops it
  if (_preview) {
    const old = _preview;
    _preview = null;
    if (old.btn) old.btn.classList.remove('previewing', 'loading');
    const a = _previewAudioEl();
    if (a) { a.pause(); a.removeAttribute('src'); a.onended = null; a.ontimeupdate = null; }
    if (_previewTimeout) { clearTimeout(_previewTimeout); _previewTimeout = null; }
  }

  const p = {btn: btnEl, title, artist, hold: null, prevUserPaused: _userPaused, sawPaused: false, loading: true};
  _preview = p;
  if (prevHold && prevHold.hold) Object.assign(p, prevHold);
  else p.hold = _holdMainForPreview();
  btnEl.classList.add('loading');
  _renderPreviewStrip();

  let previewUrl = null;
  try {
    const params = new URLSearchParams({artist, title});
    if (album) params.set('album', album);
    const r = await fetch(`/api/preview?${params}`);
    const res = await r.json();
    previewUrl = res.preview_url;
  } catch { previewUrl = null; }
  btnEl.classList.remove('loading');
  if (_preview !== p) return;          // cancelled or replaced while fetching

  if (!previewUrl) {
    showToast(tr('No preview available'), 'info');
    _stopPreview(true);
    return;
  }

  const audio = _previewAudioEl();
  if (!audio) { _stopPreview(true); return; }
  p.loading = false;
  audio.src = previewUrl;
  audio.onended = () => _stopPreview(true);
  audio.ontimeupdate = _renderPreviewProgress;
  audio.play().catch(() => { showToast(tr('Preview playback failed'), 'error'); _stopPreview(true); });
  btnEl.classList.add('previewing');
  _renderPreviewStrip();
  _previewTimeout = setTimeout(() => _stopPreview(true), 31000);
}

function _renderPreviewStrip() {
  const el = document.getElementById('preview-strip');
  if (!el) return;
  const p = _preview;
  document.body.classList.toggle('previewing', !!p);
  if (!p) { el.hidden = true; return; }
  el.hidden = false;
  const t = document.getElementById('preview-strip-title');
  if (t) t.textContent = [p.artist, p.title].filter(Boolean).join(' — ');
  const sub = document.getElementById('preview-strip-sub');
  if (sub) sub.textContent = p.loading ? tr('Loading preview…')
    : p.hold ? tr('Preview · your track continues after') : tr('Preview');
  _renderPreviewProgress();
}

function _renderPreviewProgress() {
  const a = _previewAudioEl();
  const fill = document.getElementById('preview-strip-fill');
  if (!fill) return;
  const dur = a && isFinite(a.duration) && a.duration > 0 ? a.duration : 30;
  fill.style.width = (a && _preview && !_preview.loading ? Math.min(100, (a.currentTime / dur) * 100) : 0) + '%';
}

// Stream URL that starts at a given second. The `#t=` media fragment makes the
// browser itself begin there once the resource loads — unlike setting currentTime,
// which iOS silently drops while nothing has been loaded yet (it loads nothing
// until play()). The fragment is never sent to the server, so caching is unaffected.
function _streamUrl(id, startSec = 0) {
  return `/api/stream/${id}` + (startSec > 1 ? `#t=${Math.floor(startSec)}` : '');
}

function _applyRestorePos() {
  const audio = _audio();
  const r = _restorePos;
  if (!audio || !r) return;
  _restorePos = null;                                   // one shot
  if (_snapshot.current_track?.id !== r.id) return;     // a different track since
  if (audio.currentTime < r.pos - 1.5) {
    pbLog(`restore position: element at ${audio.currentTime.toFixed(1)}s, moving to ${r.pos.toFixed(1)}s`);
    try { audio.currentTime = r.pos; } catch {}
  }
}

function _initAudio() {
  const audio = _audio();
  if (!audio || audio._playerInited) return;
  audio._playerInited = true;
  audio.addEventListener('playing', _applyRestorePos);
  audio.addEventListener('playing', _applyStreamVolumeToAudio);

  ['play', 'playing', 'pause', 'ended', 'waiting', 'stalled', 'error', 'emptied', 'abort', 'suspend', 'seeked', 'loadedmetadata']
    .forEach(ev => audio.addEventListener(ev, () => pbLog(`audio:${ev} ${_audioState()}${ev === 'error' ? ' err=' + (audio.error?.code || '?') : ''}`)));
  audio.addEventListener('timeupdate', _onTimeUpdate);
  audio.addEventListener('ended', _onAudioEnded);
  audio.addEventListener('play',  () => {
    // The real track started (play tap, new track, another device resumed):
    // a preview still running would play on top of it.
    // The iOS unlock (below) is not playback: it must not flip the icon
    // or tell the lock screen that something plays.
    if (audio._unlocking) return;
    _cancelPreviewForMain();
    _setPlayIcon(true);
    if ('mediaSession' in navigator) {
      navigator.mediaSession.playbackState = 'playing';
      // iOS may have dropped the lock-screen session while paused in the
      // background ("Not Playing"); setting the metadata again brings it back.
      if (_snapshot.current_track) _updateMediaSession(_snapshot.current_track);
    }
    _onAudioPlayEvent();
    _verifyResumeProgress();
  });
  audio.addEventListener('pause', () => {
    _setPlayIcon(false);
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = 'paused';
    _onAudioPauseEvent();
  });
  audio.addEventListener('error', (e) => {
    showToast(tr('Playback error: ') + (audio.error?.message || 'unknown'), 'error');
    _setPlayIcon(false);
  });
  audio.addEventListener('loadedmetadata', () => {
    const durEl = document.getElementById('player-time-dur');
    if (durEl) durEl.textContent = _fmtTime(audio.duration);
  });

  // The stream's volume is this browser's own setting (localStorage,
  // `groove_stream_volume`), restored here. It is intentionally separate
  // from the shared PlayerState volume, which belongs to whatever remote
  // device is rendering audio — see the _deviceVolume/_streamVolume comment
  // in the "Shared player state" section below.
  _applyStreamVolumeToAudio();
  _renderVolume();

  // iOS requires audio.play() inside a user gesture. Pre-unlock on first touch so
  // async play() calls (heartbeat take_over, transfer) work without NotAllowedError.
  let _iosUnlocked = false;
  const _iosUnlock = () => {
    if (_iosUnlocked) return;
    _iosUnlocked = true;
    // Only unlock if not already playing (pausing a live track would break playback)
    if (!audio.paused) return;
    // A track restored after the app was reopened is waiting at a saved position.
    // This unlock starts the element and stops it again — and used to set
    // currentTime = 0 afterwards, which threw that position away on the very first
    // touch, so the next Play began at the start. Leave a restored track alone (the
    // Play tap that follows is itself the gesture iOS wants), and otherwise put the
    // position back instead of zeroing it.
    if (_restorePos || audio.currentTime > 1) { pbLog('ios unlock skipped: a position is being restored'); return; }
    // Nothing loaded yet (the app was just reopened, a paused track waits):
    // play() on an element without a source never settles — it hung in
    // "playing" with no sound, and the button showed Pause. The Play tap that
    // follows is a gesture of its own, so there is nothing to unlock here.
    if (!audio.currentSrc) { pbLog('ios unlock skipped: no source yet'); return; }
    const keep = audio.currentTime;
    audio._unlocking = true;
    audio.play()
      .then(() => { audio.pause(); try { audio.currentTime = keep; } catch {} })
      .catch(() => {})
      .finally(() => { audio._unlocking = false; });
  };
  document.addEventListener('touchstart', _iosUnlock, {once: true, passive: true});
  document.addEventListener('click',      _iosUnlock, {once: true});

  // Stall detection. Without these the app had no way at all to notice that
  // audio had died: the shared state stayed "playing", and every device's
  // progress bar kept advancing from wall-clock (_startProgressTicker /
  // PlayerState._snapshot), so the UI showed a track playing in silence.
  audio.addEventListener('stalled', () => _noteStallSignal('stalled'));
  audio.addEventListener('waiting', () => _noteStallSignal('waiting'));
  _startStallWatchdog();
}

// ── Stall detection & recovery ───────────────────────────────────────────────

const _STALL_CHECK_MS = 3000;
// currentTime is reported with sub-second jitter even while healthy, so
// "hasn't moved" needs a floor rather than an exact equality check.
const _STALL_EPSILON_S = 0.35;
// A stream that hangs with the screen locked is usually the network changing
// under it (Wi-Fi → mobile, a tunnel, a lift). Giving up after ~12 s used to
// pause the track, and a paused page in the background loses its lock-screen
// session. Keep trying for ~2 minutes instead, reopening the stream less and
// less often; the 'online' event retries at once.
const _STALL_RELOAD_AT = new Set([3, 6, 10, 15, 22, 30, 40]);  // checks of 3 s
const _STALL_GIVE_UP_AT = 42;

let _stallWatchdog = null;
let _stallLastTime = null;
let _stallRecoveries = 0;
// Set when playback was paused on purpose — by the user or by the system
// (see _onAudioPauseEvent) — so stall recovery never restarts it.
let _userPaused = false;

function _noteStallSignal(kind) {
  // Informational only — the watchdog decides, since 'waiting' also fires
  // during normal seeking and initial buffering.
  if (_deviceIsActive) console.debug('[player] stall signal:', kind);
}

function _startStallWatchdog() {
  clearInterval(_stallWatchdog);
  _stallWatchdog = setInterval(_checkStall, _STALL_CHECK_MS);
}

async function _checkStall() {
  const audio = _audio();
  if (!audio || !_deviceIsActive) { _stallLastTime = null; return; }
  // Only meaningful when everyone believes audio should be coming out of
  // this device right now.
  if (_snapshot.status !== 'playing' || audio.paused || !audio.src) {
    _stallLastTime = null;
    _stallRecoveries = 0;
    return;
  }

  const now = audio.currentTime;
  const stalled = _stallLastTime !== null && Math.abs(now - _stallLastTime) < _STALL_EPSILON_S;
  _stallLastTime = now;
  if (!stalled) { _stallRecoveries = 0; return; }

  _stallRecoveries++;
  if (_stallRecoveries === 1 || _STALL_RELOAD_AT.has(_stallRecoveries))
    pbLog(`stall watchdog: frozen at ${now.toFixed(1)}s, recovery #${_stallRecoveries}`);
  if (_stallRecoveries >= _STALL_GIVE_UP_AT) {
    // Recovery isn't working (server unreachable, file gone). Stop the shared
    // state from claiming playback so the UI tells the truth and a single tap
    // restarts it, instead of a progress bar creeping along in silence.
    _stallRecoveries = 0;
    _stallLastTime = null;
    _userPaused = true;
    audio.pause();
    _sendPlayerCommand('pause');
    showToast(tr('Playback stalled — tap play to resume'), 'error');
    return;
  }

  if (_stallRecoveries === 1) {
    _playAudio(audio);          // cheapest fix: the element just needs a nudge
  } else if (_STALL_RELOAD_AT.has(_stallRecoveries)) {
    _reloadCurrentAudio(now);   // re-open the stream at the same position
  }
}

// Resuming from the lock screen after a pause in the background: iOS fires
// 'play'/'playing', yet the position stays frozen and no sound comes out (the
// log showed t=89.6 still at 89.6 a second later). The lock screen then shows
// "pause", the next tap pauses it for real and iOS drops the session ("Not
// Playing"). If the clock has not moved shortly after a play, reopen the
// stream at the same spot — the general stall watchdog needs ~10 s for that.
let _resumeCheck = null;
function _verifyResumeProgress() {
  const audio = _audio();
  if (!audio || audio._unlocking) return;
  clearTimeout(_resumeCheck);
  const src = audio.currentSrc, from = audio.currentTime;
  if (!src || audio.readyState < 2) return;     // a fresh load: 'waiting'/stall logic covers it
  if (Date.now() - _lastReopenAt < 6000) return; // just reopened: the stall watchdog takes it from here
  let tries = 0;
  const check = () => {
    if (audio.paused || audio.currentSrc !== src || !_deviceIsActive) return;
    if (Math.abs(audio.currentTime - from) > 0.25) return;      // it is playing
    if (++tries < 2) { _resumeCheck = setTimeout(check, 700); return; }
    pbLog(`resume frozen at ${from.toFixed(1)}s — reopening the stream`);
    _reloadCurrentAudio(from);
  };
  _resumeCheck = setTimeout(check, 800);
}

// Back on the network while a stream is hung: reopen it now, not at the next step.
window.addEventListener('online', () => {
  const audio = _audio();
  if (_stallRecoveries > 0 && audio && _deviceIsActive && _snapshot.status === 'playing') {
    pbLog('online again — reopening the hung stream');
    _reloadCurrentAudio(audio.currentTime);
  }
});

// Re-fetch the current track and resume where it stopped. Used by stall
// recovery; deliberately reuses the existing track id rather than trusting
// the snapshot, so a stall never doubles as a track change.
// A saved or buffered track is opened straight from the Cache API as a blob:
// through the service worker every byte-range request read the whole file
// (30–40 MB of FLAC) out of the cache, and with the phone locked that, or the
// worker having been put to sleep, held a resume for 3–6 s.
const _AUDIO_CACHES = ['groove-audio-v1', 'groove-buffer-v1'];   // = CACHE, BUFFER in sw.js
let _blobUrl = null;
let _lastReopenAt = 0;
async function _cachedAudioUrl(trackId) {
  if (!('caches' in window)) return null;
  try {
    for (const name of _AUDIO_CACHES) {
      const hit = await (await caches.open(name)).match(`/api/stream/${trackId}`);
      if (hit) {
        const blob = await hit.blob();
        if (_blobUrl) URL.revokeObjectURL(_blobUrl);
        _blobUrl = URL.createObjectURL(blob);
        return _blobUrl;
      }
    }
  } catch {}
  return null;
}

async function _reloadCurrentAudio(position) {
  const audio = _audio();
  const trackId = _snapshot.current_track?.id;
  if (!audio || !trackId) return;
  const cachedUrl = await _cachedAudioUrl(trackId);
  if (_snapshot.current_track?.id !== trackId) return;     // the track changed meanwhile
  _lastReopenAt = Date.now();
  pbLog(`reopen track ${trackId} at ${Number(position || 0).toFixed(1)}s from ${cachedUrl ? 'cache' : 'network'}`);
  audio.src = cachedUrl || `/api/stream/${trackId}`;
  audio.load();
  const resume = () => {
    if (position > 0) { try { audio.currentTime = position; } catch {} }
    _playAudio(audio);
  };
  if (audio.readyState >= 1) resume();
  else audio.addEventListener('loadedmetadata', resume, {once: true});
}

// Coming back to the app after it sat in the background (phone locked, another
// app on top, tab frozen): the SSE feed may have died quietly and the snapshot
// we hold may be minutes old. Reconnect and pull the current state, so the
// player bar and queue are right the moment the screen is looked at.
async function _resyncOnReturn() {
  if (document.visibilityState !== 'visible') return;
  if (!_playerES || _playerES.readyState === 2) _startPlayerStream();
  try {
    const st = await fetch('/api/player/state?room=' + encodeURIComponent(_room)).then(r => r.json());
    if (st && st.queue) _onPlayerSnapshot(st);
  } catch {}
  if (typeof _deviceHeartbeat === 'function') _deviceHeartbeat();
}
document.addEventListener('visibilitychange', _resyncOnReturn);
window.addEventListener('pageshow', e => { if (e.persisted) _resyncOnReturn(); });
window.addEventListener('online', _resyncOnReturn);

// ── Pauses the system makes (calls, voice messages, headphones, car) ─────────
// Audio focus belongs to the browser, and it already behaves like every native
// player:
//   • a call, a voice message in a messenger, Siri, a navigation prompt pause
//     the <audio>; when the interruption is over the browser itself starts it
//     again (Chrome on Android after a transient focus loss, Safari on iOS
//     when the interruption ends with "may resume");
//   • headphones pulled out, Bluetooth gone (leaving the car) pause it and it
//     stays paused until someone presses play.
//
// This app used to call play() again ~1 s after every pause it hadn't asked
// for, and on every focus / screen-on / touch. The playback log showed what that
// did: the music took the audio back while a voice message was still playing,
// and after the headphones came out it carried on through the phone speaker —
// the user had to press pause a second or two later every time.
//
// Now a pause the system makes is simply a pause. It is reported to the server,
// so every screen shows "paused" and the next snapshot does not start the
// track again (_reconcileActiveAudio plays whatever the server says is playing).
// When the browser resumes by itself, the 'play' event reports that back.
let _systemPauseTimer = null;

function _onAudioPauseEvent() {
  const audio = _audio();
  clearTimeout(_systemPauseTimer);
  if (!audio || audio._unlocking) return;
  const src = audio.currentSrc;
  // The end of a track and a track switch pass through 'pause' too: look again
  // once things have settled.
  _systemPauseTimer = setTimeout(() => {
    if (!audio.paused || audio.ended || audio.currentSrc !== src) return;
    if (!_deviceIsActive || _userPaused || (_preview && _preview.hold)) return;
    if (_snapshot.status !== 'playing') return;      // asked for: a tap, another device
    pbLog(`system pause at ${audio.currentTime.toFixed(1)}s — stays paused until play is pressed or the system resumes`);
    _userPaused = true;
    _snapshot = {..._snapshot, status: 'paused'};
    _sendPlayerCommand('pause');
  }, 400);
}

function _onAudioPlayEvent() {
  const audio = _audio();
  clearTimeout(_systemPauseTimer);
  if (!audio || audio._unlocking || !_deviceIsActive) return;
  _userPaused = false;
  // Our own play paths tell the server themselves; this is for the browser
  // resuming after an interruption (or a headset / lock-screen button that
  // reached the element directly).
  if (_snapshot.status !== 'playing' && !_playRequestPending) {
    pbLog('play started by the system — reporting resume');
    _snapshot = {..._snapshot, status: 'playing'};
    _sendPlayerCommand('resume');
  }
}

// Logged only: when the screen went off / came back is what makes a playback
// log readable. Nothing here touches the audio.
window.addEventListener('focus', () => pbLog(`window:focus ${_audioState()}`));
document.addEventListener('visibilitychange', () => pbLog(`visibility:${document.visibilityState} ${_audioState()}`));
navigator.mediaDevices?.addEventListener?.('devicechange', () => pbLog(`audio outputs changed ${_audioState()}`));

// Safari 16.4+: declare this page a music player, not "ambient" sound — it then
// plays with the ring/silent switch on, gets the same interruption handling as
// a music app, and keeps its lock-screen session. Other browsers lack the API.
// Re-asserted before every play: after a pause iOS can drop the session back
// to "ambient" (reported for installed web apps).
function _assertAudioSession() {
  try { if (navigator.audioSession && navigator.audioSession.type !== 'playback') navigator.audioSession.type = 'playback'; } catch {}
}
_assertAudioSession();

function _onTimeUpdate() {
  const audio = _audio();
  if (!audio || !audio.duration) return;
  const pct = (audio.currentTime / audio.duration) * 100;
  _setTimeDisplay(audio.currentTime, pct);
  _updateMediaPosition();
  if (pct > 50) _prefetchNextTrack();
}

// ── Next-track prefetch ──────────────────────────────────────────────────────
// Warm the HTTP cache with the start of the next queued track once the
// current one is half over, so the switch is instant instead of waiting on a
// fresh request. Only the first chunk is fetched — enough to begin playback
// immediately; the rest streams normally. Relies on /api/stream now being
// cacheable (see api_stream in player/routes.py).

const _PREFETCH_BYTES = 2 * 1024 * 1024;
let _prefetchedTrackId = null;

function _prefetchNextTrack() {
  if (!_deviceIsActive) return;
  const idx = _snapshot.current_idx;
  if (idx < 0) return;
  const next = _snapshot.queue?.[idx + 1];
  if (!next?.id || next.id === _prefetchedTrackId) return;
  _prefetchedTrackId = next.id;
  // With the buffer on, the next tracks are already being fetched in full — make
  // sure of it (a dropped fetch gets retried here) instead of warming 2 MB.
  if (_bufFwd() > 0) { _syncBuffer(); return; }
  // Range-limited and fire-and-forget: a failure here costs nothing, the
  // track just loads normally when it's actually reached.
  fetch(`/api/stream/${next.id}`, {headers: {Range: `bytes=0-${_PREFETCH_BYTES - 1}`}})
    .then(r => r.arrayBuffer())
    .catch(() => {});
}

// When a track ends, start the next one RIGHT HERE, inside the event.
//
// The old way only told the server and waited for it to answer through the
// live-state stream before loading the next file. With the screen locked or the
// app in the background that doesn't work on iOS: the moment audio stops the page
// is frozen, so the answer was only acted on when you opened the app again —
// "the music just stops until I come back". Starting the next stream from inside
// 'ended' keeps audio running (iOS allows exactly this), the page stays alive,
// and the server is told in parallel. The server's own advance logic is the same
// (next entry in the queue, else stop), so the two agree.
let _optimisticIdx = -1;
let _optimisticAt = 0;
let _optimisticId = null;   // the track we already switched to (next/prev taps, see _optimisticSkip)

function _onAudioEnded() {
  // Protocol v2: say WHICH track ended, so a late or repeated report can't
  // skip one more on the server.
  const endedId = _snapshot.current_track?.id;
  const audio = _audio();
  const idx = _snapshot.current_idx;
  const next = _snapshot.queue?.[idx + 1];
  if (_deviceIsActive && audio && next?.id) {
    _restorePos = null;
    _optimisticIdx = idx + 1;
    _optimisticAt = Date.now();
    _optimisticId = next.id;
    _lastAudioTrackId = next.id;
    _snapshot = {..._snapshot, current_idx: idx + 1, current_track: next, status: 'playing', position: 0};
    _userPaused = false;
    audio.src = `/api/stream/${next.id}`;
    _playAudio(audio);
    _updatePlayerBar(next);
    _updateMediaSession(next);
  }
  _sendPlayerCommand('track_ended', {track_id: endedId});
}

function _setPlayIcon(playing) {
  const inner = playing
    ? '<rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/>'
    : '<polygon points="5 3 19 12 5 21 5 3"/>';
  // Swap in a NEW <svg> node rather than rewriting the old one's contents:
  // iOS Safari did not fully repaint an SVG whose children changed inside a
  // button it had composited (tap → sticky :hover opacity), so the previous
  // icon stayed visible behind the new one — play behind pause and vice versa.
  const swap = svg => {
    if (!svg || svg.dataset.state === String(playing)) return;
    const fresh = svg.cloneNode(false);
    fresh.innerHTML = inner;
    fresh.dataset.state = String(playing);
    svg.replaceWith(fresh);
  };
  swap(document.getElementById('player-play-icon'));
  swap(document.getElementById('sheet-play-icon'));
  swap(document.getElementById('player-mobile-pause')?.querySelector('svg'));
  document.getElementById('player-vinyl')?.classList.toggle('playing', playing);
  document.getElementById('sheet-art')?.classList.toggle('playing', playing);
}

function _fmtTime(s) {
  if (!s || isNaN(s)) return '0:00';
  s = Math.floor(s);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function _setScrubPct(pct) {
  const fill  = document.getElementById('player-scrubber-fill');
  const thumb = document.getElementById('player-scrubber-thumb');
  const sFill  = document.getElementById('sheet-scrubber-fill');
  const sThumb = document.getElementById('sheet-scrubber-thumb');
  if (fill)  fill.style.width  = pct + '%';
  if (thumb) thumb.style.left  = pct + '%';
  if (sFill)  sFill.style.width  = pct + '%';
  if (sThumb) sThumb.style.left  = pct + '%';
  const p = Math.max(0, Math.min(1, (Number(pct) || 0) / 100)).toFixed(3);
  document.querySelectorAll('.gdeck').forEach(d => d.style.setProperty('--p', p));
}

function _setTimeDisplay(curSec, pct) {
  const t = _fmtTime(curSec);
  const cur = document.getElementById('player-time-cur');
  if (cur) cur.textContent = t;
  const sheetCur = document.getElementById('player-time-cur-sheet');
  if (sheetCur) sheetCur.textContent = t;
  _setScrubPct(pct);
}

// ── Public player API ─────────────────────────────────────────────────────────

// Apply a track to THIS device's local <audio> element immediately (optimistic —
// browsers require play() to stay close to the user gesture that triggered it,
// so we don't wait for the SSE round-trip before starting sound). The shared
// command sent alongside this tells the server (and every other device) the
// same thing; when our own snapshot echoes back, _reconcileActiveAudio sees
// nothing has changed and no-ops.
// Tracks a play() request in flight on #player-audio so a second, redundant
// play() (from _reconcileActiveAudio's snapshot-echo path, e.g. this same
// device's own command/heartbeat broadcasting back to itself while the
// first play() is still resolving) never gets dispatched. Found causing a
// real race: two uncoordinated play()/load() cycles on the same element,
// where the "loser" promise's rejection handler set the icon to paused
// *after* the "winner" had already started real, audible playback — with
// no further native event ever correcting it since the audio never
// actually re-paused from the user's perspective.
let _playRequestPending = false;

function _playAudio(audio) {
  if (_playRequestPending) return;
  if (_previewBlocksMain()) { pbLog('play() skipped: track held for a preview'); return; }
  _playRequestPending = true;
  audio.play()
    .then(() => { _playRequestPending = false; })
    .catch(e => {
      _playRequestPending = false;
      _setPlayIcon(false);
      pbLog(`play() rejected: ${e?.name} ${_audioState()}`);
      if (e?.name === 'AbortError') return;
      // "Not allowed" just means the browser wants a tap first — say so plainly
      // instead of showing the raw platform error.
      if (e?.name === 'NotAllowedError') { showToast(tr('Tap play to start'), 'info'); return; }
      showToast(tr('Play failed: ') + e.message, 'error');
    });
}

// shouldPlay: whether this call should actually start audio, vs. just apply
// the track/position and leave it paused. playerPlay() maps to the server's
// `play` command, which always forces status="playing" — shouldPlay=true is
// correct there. transferPlayback()/playerNext()/playerPrev() map to
// commands that never touch status (set_active) or never force it to
// "playing" (next/prev) — calling this with an unconditional play regardless
// of the caller ignored the shared paused/playing state and started audio
// on a plain device switch. Defaults to true to match this function's
// original (playerPlay-only) behavior for any caller that doesn't pass it.
function _applyLocalTrack(song, seekTo = 0, shouldPlay = true) {
  _initAudio();
  const audio = _audio();
  const alreadyLoaded = song && song.id === _lastAudioTrackId && audio?.src.includes(`/api/stream/${song.id}`);
  if (audio && song && !alreadyLoaded) {
    audio.src = _streamUrl(song.id, seekTo);
    audio.load();
    pbLog(`apply track ${song.id} at ${Number(seekTo).toFixed(1)}s (play=${shouldPlay})`);
    _restorePos = seekTo > 1 ? {id: song.id, pos: seekTo} : null;
    const doPlay = () => {
      if (seekTo > 0) audio.currentTime = seekTo;
      if (shouldPlay) _playAudio(audio);
    };
    if (audio.readyState >= 1) doPlay();
    else audio.addEventListener('loadedmetadata', doPlay, {once: true});
  } else if (audio && song && shouldPlay && audio.paused) {
    // Той самий трек уже завантажений (SSE встиг раніше) — просто відновити позицію/грати
    if (seekTo > 0) audio.currentTime = seekTo;
    _playAudio(audio);
  }
  _lastAudioTrackId = song ? song.id : null;
  _wasActiveDevice = true;
  _snapshot.current_track = song;
  _updatePlayerBar(song);
}

function playerPlay(song) {
  // Only take over local playback if nobody else currently owns it (fresh
  // start, or we're already the active device). If e.g. the Pi is already
  // playing, picking a track from another device must NOT hijack playback
  // to this device — it should just tell the server what to play next and
  // let the already-active device (Pi) pick it up.
  _cancelPreviewForMain();
  const someoneElseActive = _snapshot.active_device_id && _snapshot.active_device_id !== _getDeviceId();
  _userPaused = false;   // explicit play gesture clears any remembered pause
  if (!someoneElseActive) {
    _deviceIsActive = true;
    _applyLocalTrack(song, 0);
  }
  _sendPlayerCommand('play', {track: song, position: 0});
}

function playerTogglePlay() {
  _cancelPreviewForMain();   // the user is driving the real player now
  pbLog(`play/pause tap: ${_audioState()} serverStatus=${_snapshot.status} active=${_deviceIsActive}`);
  // On the active device, base the command on what the local <audio>
  // element actually just did, not a blind toggle — found that a blind
  // toggle could fight a server belief that was already wrong (e.g. after
  // a reload where autoplay silently failed, the server still thought
  // status was 'playing'; toggling flipped it to 'paused', re-stopping
  // audio that had just genuinely started from this tap). Passive devices
  // have no real local audio to consult, so toggle is still correct there.
  const audio = _audio();
  if (_deviceIsActive && audio) {
    if (audio.paused) {
      _assertAudioSession();
      _userPaused = false;
      _playRequestPending = true;
      audio.play()
        .then(() => { _playRequestPending = false; _sendPlayerCommand('resume'); })
        .catch(() => { _playRequestPending = false; showToast(tr('Playback blocked — tap play again'), 'error'); });
    } else {
      // Deliberate pause — remember it so the visibility/stall recovery
      // below never resumes something the user chose to stop.
      _userPaused = true;
      audio.pause();
      _sendPlayerCommand('pause');
    }
    return;
  }
  // Nobody is the speaker (the previous one closed or timed out) and a track is
  // waiting: take the role HERE, inside this tap. The old way sent 'toggle' and
  // waited for the server's answer before touching the audio — by then the tap is
  // over and iOS refuses play(), which meant pressing Play a second time.
  if (!_snapshot.active_device_id && _snapshot.current_track && _snapshot.status !== 'playing') {
    pbLog('play tap: no active device — claiming it locally');
    transferPlayback(_getDeviceId());
    return;
  }
  _userPaused = _snapshot.status === 'playing';
  _sendPlayerCommand('toggle');
}

// next/prev used to guess the target track from this device's own cached
// _snapshot.queue[idx] before the server confirmed anything — found to skip
// over real queue entries when that local cache was even slightly stale
// (e.g. a track queued from another device that hadn't arrived via SSE
// yet). The server's queue is the only authority on order; we still apply
// the result locally right away (rather than waiting for the separate SSE
// push) so playback stays instant, but always from the command's own
// response, never from a locally-guessed index.
// Next/prev on the device that plays: the server only moves one step along
// the queue this device already holds, so start that track at once, inside the
// tap, instead of after a round trip to the server (over the VPN / mobile
// data that was the whole delay). The server's answer still decides: if it
// names another track, that one is loaded. Stale snapshots in between are held
// off by the same guard the end-of-track switch uses (_optimisticIdx).
function _optimisticSkip(delta) {
  const audio = _audio();
  const idx = _snapshot.current_idx;
  const t = (_snapshot.queue || [])[idx + delta];
  if (!_deviceIsActive || !audio || !t?.id || idx < 0) return null;
  const play = _snapshot.status === 'playing';
  _restorePos = null;
  // A backward step keeps the guard's "index went up" test from clearing it early.
  _optimisticIdx = delta > 0 ? idx + delta : Number.MAX_SAFE_INTEGER;
  _optimisticId = t.id;
  _optimisticAt = Date.now();
  _snapshot = {..._snapshot, current_idx: idx + delta, position: 0};
  _applyLocalTrack(t, 0, play);
  return t;
}

// The server's answer to a skip that was already applied locally.
function _settleSkip(predicted, res, label, t0) {
  const ct = res?.state?.current_track;
  pbLog(`${label}: server answered in ${Math.round(performance.now() - t0)} ms` +
        (predicted ? ` (switched to ${predicted.id} at once${ct && ct.id !== predicted.id ? `, server says ${ct.id}` : ''})` : ''));
  if (!predicted) return false;
  if (ct && ct.id === predicted.id) return true;       // as predicted: nothing to do
  _optimisticIdx = -1;                                  // wrong guess or no answer: the server decides
  return false;
}

async function playerNext(fromEnded = false) {
  const curId = _snapshot.current_track?.id;
  if (fromEnded) { _sendPlayerCommand('track_ended', {track_id: curId}); return; }
  const predicted = _optimisticSkip(1);
  const t0 = performance.now();
  // Tied to the track it was tapped on: a repeated request skips once, not twice.
  const res = await _sendPlayerCommand('next', {track_id: curId});
  if (_settleSkip(predicted, res, 'next', t0)) return;
  if (_deviceIsActive && res?.state) {
    // next/prev never force status to "playing" server-side — skipping
    // tracks while paused must stay paused. Use the command response's own
    // fresh state.status (authoritative, no staleness risk) rather than
    // unconditionally starting audio.
    if (res.state.current_track) _applyLocalTrack(res.state.current_track, res.state.position || 0, res.state.status === 'playing');
    else { const audio = _audio(); if (audio) audio.pause(); _setPlayIcon(false); }
  }
}

async function playerPrev() {
  const audio = _audio();
  if (_deviceIsActive && audio && audio.currentTime > 3) {
    audio.currentTime = 0;
    _sendPlayerCommand('seek', {position: 0});
    return;
  }
  const predicted = _optimisticSkip(-1);
  const t0 = performance.now();
  const res = await _sendPlayerCommand('prev');
  if (_settleSkip(predicted, res, 'prev', t0)) return;
  if (_deviceIsActive && res?.state?.current_track) {
    _applyLocalTrack(res.state.current_track, res.state.position || 0, res.state.status === 'playing');
  }
}

function _playerRemoveDeletedTrack(id) {
  const idx = _snapshot.queue.findIndex(s => s.id === id);
  if (idx === -1) return;
  _sendPlayerCommand('remove', {idx, track_id: id});
}

let _scrubDragTrack = null;
let _scrubPct       = null; // current drag pct, used on release

function _scrubFromEvent(clientX) {
  if (!_scrubDragTrack) return null;
  const rect = _scrubDragTrack.getBoundingClientRect();
  if (!rect.width) return null;
  return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
}

function _commitScrub(pct) {
  if (pct === null) return;
  const dur = _snapshot.current_track?.duration || 0;
  if (dur <= 0) return;
  const newPos = pct * dur;
  _restorePos = null;
  if (_deviceIsActive) {
    const audio = _audio();
    if (audio) audio.currentTime = newPos;
  }
  _sendPlayerCommand('seek', {position: newPos});
}

function playerScrubDragStart(event) {
  _scrubDragTrack = event.currentTarget;
  const clientX = event.touches ? event.touches[0].clientX : event.clientX;
  _scrubPct = _scrubFromEvent(clientX);
  if (_scrubPct !== null) _setScrubPct(_scrubPct * 100);
  const onMove = e => {
    const cx = e.touches ? e.touches[0].clientX : e.clientX;
    _scrubPct = _scrubFromEvent(cx);
    if (_scrubPct !== null) _setScrubPct(_scrubPct * 100);
  };
  const onEnd = () => {
    _commitScrub(_scrubPct);
    _scrubDragTrack = null;
    _scrubPct = null;
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('touchmove', onMove);
    document.removeEventListener('mouseup',   onEnd);
    document.removeEventListener('touchend',  onEnd);
  };
  document.addEventListener('mousemove', onMove);
  document.addEventListener('touchmove', onMove, {passive: true});
  document.addEventListener('mouseup',   onEnd,  {once: true});
  document.addEventListener('touchend',  onEnd,  {once: true});
  event.preventDefault();
}

function playerScrubClick(event) {
  // kept for backward compat; drag is handled by playerScrubDragStart
}

// ── Volume drag ───────────────────────────────────────────────────────────────

let _volDragTrack = null;

function _volFromEvent(clientX) {
  if (!_volDragTrack) return null;
  const rect = _volDragTrack.getBoundingClientRect();
  if (!rect.width) return null;
  return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
}

// ── Stream volume (this browser only) ───────────────────────────────────────
// Persisted per browser, so a reload keeps the level you set here instead of
// inheriting whatever the speaker happens to be at.

function _loadStreamVolume() {
  const raw = parseFloat(localStorage.getItem('groove_stream_volume'));
  return Number.isFinite(raw) ? Math.max(0, Math.min(1, raw)) : 1.0;
}

function _loadStreamMuted() {
  return localStorage.getItem('groove_stream_muted') === '1';
}

function _saveStreamVolume() {
  try {
    localStorage.setItem('groove_stream_volume', String(_streamVolume));
    localStorage.setItem('groove_stream_muted', _streamMuted ? '1' : '0');
  } catch {}
}

// iOS makes HTMLMediaElement.volume read-only: the hardware buttons own the
// level and a web page can neither read nor set it. A slider of our own on
// top (it used to go through a WebAudio GainNode) was a second volume that
// multiplied with the system one and never matched the buttons. So when the
// page can't set the element's volume, this device has exactly one volume —
// the phone's — the stream stays at 100%, and the slider is replaced by a
// hint while this phone is the speaker. It still drives a remote speaker.
const _systemVolumeOnly = (() => {
  try {
    const a = document.createElement('audio');
    a.volume = 0.5;
    return Math.abs(a.volume - 0.5) > 0.01;
  } catch { return false; }
})();

// The slider has nothing to set: this phone is the speaker and only its
// buttons change the volume.
function _volumeIsSystem() { return _systemVolumeOnly && _deviceIsActive; }

// Push _streamVolume/_streamMuted onto this browser's <audio> element.
function _applyStreamVolumeToAudio() {
  const audio = _audio();
  if (!audio) return;
  if (_systemVolumeOnly) {
    // Never leave the element muted from an old in-app setting — there
    // would be no control left to unmute it.
    audio.muted = false;
    return;
  }
  audio.muted = _streamMuted;
  audio.volume = _streamMuted ? 0 : Math.min(1, _streamVolume * _levelFactor(_snapshot?.current_track));
}

// Loudness levelling: a loud master is turned down, a quiet one up while the
// slider leaves room, never past a clip (server loudness.py gives gain_db).
function _levelFactor(track) {
  const g = track && typeof track.gain_db === 'number' ? track.gain_db : null;
  if (g === null || localStorage.getItem('grail_level') === 'off') return 1;
  let f = Math.pow(10, g / 20);
  if (track.peak > 0) f = Math.min(f, 1 / track.peak);
  return Math.max(0.05, Math.min(f, 4));
}

function _applyVolume(vol) {
  if (vol === null) return;
  // Active device = this browser is the one streaming, so the slider is the
  // stream's own level and stays local. Otherwise the audio is coming out of
  // another device and the slider drives that device's volume as before.
  if (_deviceIsActive) {
    if (_systemVolumeOnly) return;   // the phone's buttons own it (see above)
    _streamVolume = vol;
    _streamMuted = false;
    _saveStreamVolume();
    _renderVolume();
    _applyStreamVolumeToAudio();
    return;
  }
  _deviceVolume = vol;
  _deviceMuted = false;
  _renderVolume();
  _sendPlayerCommand('volume', {level: vol});
}

function playerVolumeDragStart(event) {
  _volDragTrack = event.currentTarget;
  const clientX = event.touches ? event.touches[0].clientX : event.clientX;
  _applyVolume(_volFromEvent(clientX));

  const onMove = e => {
    const cx = e.touches ? e.touches[0].clientX : e.clientX;
    _applyVolume(_volFromEvent(cx));
  };
  const onEnd = () => {
    _volDragTrack = null;
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('touchmove', onMove);
    document.removeEventListener('mouseup',   onEnd);
    document.removeEventListener('touchend',  onEnd);
  };
  document.addEventListener('mousemove', onMove);
  document.addEventListener('touchmove', onMove, {passive: true});
  document.addEventListener('mouseup',   onEnd,  {once: true});
  document.addEventListener('touchend',  onEnd,  {once: true});
  event.preventDefault();
}

function playerVolumeClick(event) {
  // Single click without drag — handled by dragStart on mousedown/touchstart,
  // kept for backward compat (onclick in HTML still calls this).
}

function playerToggleMute() {
  if (_deviceIsActive) {
    if (_systemVolumeOnly) return;
    _streamMuted = !_streamMuted;
    _saveStreamVolume();
    _renderVolume();
    _applyStreamVolumeToAudio();
    return;
  }
  _deviceMuted = !_deviceMuted;
  _renderVolume();
  _sendPlayerCommand('mute', {muted: _deviceMuted});
}

function _renderVolume() {
  const sys = _volumeIsSystem();
  document.querySelectorAll('.player-sheet-volume, .player-volume')
    .forEach(el => el.classList.toggle('system-volume', sys));
  if (sys) return;
  const muted = _deviceIsActive ? _streamMuted : _deviceMuted;
  const vol   = _deviceIsActive ? _streamVolume : _deviceVolume;
  const pct = muted ? 0 : vol * 100;
  const fill = document.getElementById('player-volume-fill');
  if (fill) fill.style.width = pct + '%';
  const sheetFill = document.getElementById('sheet-vol-fill');
  if (sheetFill) sheetFill.style.width = pct + '%';

  // Two levels behind one slider is only understandable if the slider says
  // which one it's editing right now.
  const activeDev = _knownDevices.find(d => d.device_id === _snapshot.active_device_id);
  const label = _deviceIsActive
    ? tr('Stream volume (this browser)')
    : `${tr('Volume on {0}', activeDev?.device_name || tr('the active device'))}`;
  document.getElementById('player-vol-track')?.setAttribute('title', label);
  document.getElementById('sheet-vol-track')?.setAttribute('title', label);
}

// Several controls are duplicated between the desktop player bar and the
// mobile player sheet (each half is display:none in the other's layout), so
// state has to be written to every copy that exists.
function _byIds(...ids) {
  return ids.map(id => document.getElementById(id)).filter(Boolean);
}

function playerToggleShuffle() {
  _playerShuffle = !_playerShuffle;
  _renderShuffleButtons();
  _sendPlayerCommand('shuffle', { on: _playerShuffle });
}

// The server keeps whether shuffle is on (snapshot.shuffle), so every screen
// and the phone show the same.
function _renderShuffleButtons() {
  _byIds('player-shuffle-btn', 'sheet-shuffle-btn')
    .forEach(b => b.classList.toggle('active', _playerShuffle));
}

// ── Play/enqueue by id ─────────────────────────────────────────────────────
// Fetches the track fresh from the server rather than trusting a client-side
// cache keyed by id — found that a long-lived id→track cache goes stale
// when an id gets reused after a delete (SQLite reuses ids; confirmed this
// happened), so a click could resolve to a completely different, previously
// deleted track. One small local-network fetch is cheap enough to always
// get the current truth instead.

async function _fetchSong(id) {
  try {
    const r = await fetch(`/api/beets/song/${id}`);
    if (!r.ok) return null;
    const song = await r.json();
    return song && song.id ? song : null;
  } catch { return null; }
}

async function playerPlayById(id) {
  const song = await _fetchSong(id);
  if (song) playerPlay(song);
  else showToast(tr('Track not found'), 'error');
}

// "Play next": goes right behind the current track and leaves the rest of the
// queue exactly as it was (unlike "Add to queue", which joins the end of the
// user's own queued tracks).
function playerPlayNext(song) {
  if (!song?.id) return;
  if (_snapshot.current_track?.id === song.id) { showToast(tr('Already playing'), 'info'); return; }
  _sendPlayerCommand('play_next', {track: song});
  showToast(`Next: ${song.title}`, 'success');
}

async function playerPlayNextById(id) {
  const song = await _fetchSong(id);
  if (song) playerPlayNext(song);
  else showToast(tr('Track not found'), 'error');
}

async function playerEnqueueById(id) {
  const song = await _fetchSong(id);
  if (song) playerEnqueue(song, false);
  else showToast(tr('Track not found'), 'error');
}

// ── Queue management ──────────────────────────────────────────────────────────
// All of these just tell the server what happened; the server is the only
// thing that mutates the queue. Every device (including this one) picks up
// the result via the SSE snapshot in _onPlayerSnapshot.

function playerEnqueue(song, playNow = false, src = 'user') {
  if (playNow) { playerPlay(song); return; }
  // Only the current track + upcoming ones count as "already queued" —
  // matching against already-played history caused re-adding a track that
  // played earlier in the session to silently no-op (server refuses to
  // "promote" anything at/behind the playhead) while still showing a
  // false "Moved up next" success toast.
  const aheadQueue = _snapshot.queue.slice(Math.max(_snapshot.current_idx, 0));
  const existing = aheadQueue.find(s => s.id === song.id);
  if (existing) {
    if (existing._qsrc === 'user') {
      showToast(`${tr('{0} is already in queue', song.title)}`, 'info');
      return;
    }
    // Already sitting in the queue as radio/context filler — the user
    // explicitly asking to queue it now means "play it next", not "it's
    // a duplicate, ignore me". Move it up instead of blocking.
    showToast(`${tr('Moved up next: {0}', song.title)}`, 'success');
    _sendPlayerCommand('promote', {track_id: song.id});
    return;
  }
  showToast(`${tr('Added to queue: {0}', song.title)}`, 'success');
  _sendPlayerCommand('enqueue', {tracks: [song], qsrc: src});
}

async function playerEnqueueAlbum(tracks, playNow = false) {
  if (!tracks.length) return;
  // 'user' qsrc lands these in the "QUEUE" section (right after the current
  // track) rather than "NEXT UP" (context/radio auto-fill, appended at the
  // end) — playing/queuing a whole album or playlist is an explicit user
  // choice, same as queuing a single track via the '+' button.
  await _sendPlayerCommand('enqueue', {tracks, qsrc: 'user'});
  if (playNow) playerPlay(tracks[0]);
  else showToast(`${tr('Added {0} tracks to queue', tracks.length)}`, 'success');
}

// Play a list of tracks: it replaces what was queued (like the phone), the
// radio's picks come after it. Shuffled: a random track first, and shuffle
// goes on for the rest (the server keeps the order, to put back when off).
async function playerPlayTracks(tracks, shuffle = false) {
  if (!tracks.length) return;
  const first = shuffle ? tracks[Math.floor(Math.random() * tracks.length)] : tracks[0];
  const list = [first, ...tracks.filter(t => t !== first)];
  // keep_queued: what was queued by hand (Play next, Add to queue) stays first.
  await _sendPlayerCommand('load', {track_ids: list.map(t => t.id), index: 0, position: 0, play: true, keep_queued: true});
  playerPlay(first);
  if (shuffle || _playerShuffle) {
    await new Promise(r => setTimeout(r, 300));
    _playerShuffle = true;
    _renderShuffleButtons();
    _sendPlayerCommand('shuffle', {on: true});
  }
}

function playerClearQueue() {
  _sendPlayerCommand('clear');
}

// ── Radio mode ────────────────────────────────────────────────────────────────
// Autofill happens entirely server-side now (PlayerState._maybe_radio_fill) —
// this just flips the shared flag.

// ── Radio ─────────────────────────────────────────────────────────────────────
// Tap a radio button to switch it on/off; hold it (or right-click) to choose
// what it draws from. The source lives in the shared state (radio_source), so
// every device shows the same choice; "liked"/"mine" mean the likes and
// playlists of whoever picked the mode (player/routes.py sets the user).
const _RADIO_SOURCES = [
  {id: 'library', label: tr('Whole library'),  hint: tr('Every track in the library')},
  {id: 'mine',    label: tr('My music'),       hint: tr('Liked + all your playlists')},
  {id: 'liked',   label: tr('Liked only'),     hint: tr('Just the tracks you liked')},
];
const _RADIO_BTN_IDS = ['player-radio-btn', 'sheet-radio-btn', 'player-mobile-radio'];

function _radioSource() { return _snapshot.radio_source || 'library'; }

function _renderRadioButtons() {
  const src = _RADIO_SOURCES.find(s => s.id === _radioSource()) || _RADIO_SOURCES[0];
  _byIds(..._RADIO_BTN_IDS).forEach(b => {
    b.classList.toggle('active', !!_snapshot.radio_mode);
    b.title = `${tr('Radio: {0}{1} — hold to choose', src.label, _snapshot.radio_mode ? tr(' (on)') : '')}`;
  });
}

function toggleRadioMode(enabled, source = null) {
  // Instant visual feedback on the button; the server confirms shortly via
  // the next snapshot (_onPlayerSnapshot re-applies the class from
  // _snapshot.radio_mode either way, so this never needs its own variable).
  _byIds(..._RADIO_BTN_IDS).forEach(b => b.classList.toggle('active', enabled));
  const extra = {enabled};
  if (source) extra.source = source;
  _sendPlayerCommand('radio_mode', extra);
}

function radioBtnClick(e) {
  const btn = e.currentTarget;
  // The click that ends a long press must neither toggle the radio nor reach
  // the document listener that closes the menu it just opened.
  if (btn._radioHoldFired) { btn._radioHoldFired = false; e.stopPropagation(); return; }
  toggleRadioMode(!_snapshot.radio_mode, _radioSource());
}

function showRadioMenu(anchorEl) {
  closeTrackMenu();
  const current = _radioSource();
  const menu = document.createElement('div');
  menu.id = 'track-menu';
  menu.className = 'track-menu radio-menu';
  menu.innerHTML = `<div class="radio-menu-title">${tr('Radio plays from')}</div>` +
    _RADIO_SOURCES.map(src => `
      <div class="track-menu-item radio-menu-item${src.id === current ? ' current' : ''}" data-src="${src.id}">
        <span class="radio-menu-check">${src.id === current ? '✓' : ''}</span>
        <span class="radio-menu-text"><span>${escHtml(src.label)}</span><small>${escHtml(src.hint)}</small></span>
      </div>`).join('') +
    (_snapshot.radio_mode
      ? `<div class="track-menu-sep"></div><div class="track-menu-item" data-src="off">${tr('Turn radio off')}</div>`
      : '');
  menu.addEventListener('click', ev => {
    const item = ev.target.closest('[data-src]');
    if (!item) return;
    const src = item.dataset.src;
    closeTrackMenu();
    if (src === 'off') { toggleRadioMode(false); return; }
    _snapshot.radio_source = src;          // optimistic; the snapshot confirms
    toggleRadioMode(true, src);
    const label = _RADIO_SOURCES.find(s => s.id === src)?.label || src;
    showToast(`Radio: ${label}`, 'info');
  });
  menu.style.visibility = 'hidden';
  document.body.appendChild(menu);
  const r = anchorEl.getBoundingClientRect();
  const w = menu.offsetWidth, h = menu.offsetHeight;
  const left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 8));
  const top = r.top > h + 12 ? r.top - h - 6 : r.bottom + 6;
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  menu.style.visibility = '';
  setTimeout(() => document.addEventListener('click', closeTrackMenu, {once: true}), 50);
}

const _RADIO_HOLD_MS = 450;
function _initRadioHold() {
  _byIds(..._RADIO_BTN_IDS).forEach(btn => {
    if (btn._radioHoldInit) return;
    btn._radioHoldInit = true;
    let timer = null, startX = 0, startY = 0;
    const cancel = () => { clearTimeout(timer); timer = null; };
    btn.addEventListener('pointerdown', e => {
      if (e.button && e.button !== 0) return;
      btn._radioHoldFired = false;
      startX = e.clientX; startY = e.clientY;
      cancel();
      timer = setTimeout(() => {
        timer = null;
        btn._radioHoldFired = true;
        if (navigator.vibrate) navigator.vibrate(15);
        showRadioMenu(btn);
      }, _RADIO_HOLD_MS);
    });
    btn.addEventListener('pointermove', e => {
      if (timer && Math.hypot(e.clientX - startX, e.clientY - startY) > 10) cancel();
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(ev => btn.addEventListener(ev, cancel));
    btn.addEventListener('contextmenu', e => {
      e.preventDefault(); e.stopPropagation();
      cancel();
      if (!btn._radioHoldFired) showRadioMenu(btn);
    });
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _initRadioHold);
else _initRadioHold();

// ── Send a command to the shared server-side player state ───────────────────
// Every device — active or passive — sends actions here; the server decides
// what they mean and broadcasts the result to everyone via /api/player/stream.

async function _sendPlayerCommand(cmd, extra = {}) {
  try {
    const r = await fetch('/api/player/command', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({cmd, device_id: _getDeviceId(), room: _room, ...extra}),
    });
    // Refused in someone's jam: the host ended it or removed us. Don't wait
    // for the next heartbeat to find out — check now (it switches us back).
    if (r.status === 403 && _room.startsWith('u:')) _deviceHeartbeat();
    return await r.json();
  } catch { return null; }
}

// ── Player bar rendering ──────────────────────────────────────────────────────

async function refreshNowPlaying() {
  // Legacy no-op: nothing to poll.
}

// The decks (mini player and Now Playing): cover, title and artist on the case.
function _renderDecks(track) {
  document.querySelectorAll('.gdeck').forEach(d => {
    const cover = track?.cover_url || '';
    const c = d.querySelector('.gdeck-cover');
    if (c && c.dataset.cover !== cover) { c.dataset.cover = cover; c.style.backgroundImage = cover ? `url("${cover.replace(/"/g, '%22')}")` : ''; }
    const t = d.querySelector('.gdeck-title'); if (t) t.textContent = track?.title || 'Grail';
    const a = d.querySelector('.gdeck-artist'); if (a) a.textContent = track?.artist || '';
  });
}

let _barTrackId = null;
function _updatePlayerBar(track) {
  _renderDecks(track);
  const titleEl  = document.getElementById('player-title');
  const artistEl = document.getElementById('player-artist');
  const vinyl    = document.getElementById('player-vinyl');
  const center   = document.getElementById('player-vinyl-center');
  const heartBtn = document.getElementById('player-heart');
  // Format/quality exist twice: in the desktop .player-meta strip and in the
  // mobile player sheet (.player-meta is display:none under the mobile
  // breakpoint, so the sheet copy is the only one a phone ever sees).
  const fmtEls   = _byIds('player-format', 'sheet-format');
  const qualEls  = _byIds('player-quality', 'sheet-quality');

  if (!titleEl) return;

  // Always show player bar on mobile (permanent element)
  const playerBar = document.getElementById('player-bar');
  if (playerBar) playerBar.style.display = '';

  if (!track) {
    _barTrackId = null;
    titleEl.textContent  = tr('Nothing playing');
    artistEl.textContent = tr('Tap to browse library');
    if (vinyl)    vinyl.classList.remove('playing');
    if (heartBtn) heartBtn.style.display = 'none';
    fmtEls.forEach(el => { el.style.display = 'none'; });
    qualEls.forEach(el => { el.style.display = 'none'; });
    const curEl = document.getElementById('player-time-cur');
    const durEl = document.getElementById('player-time-dur');
    if (curEl) curEl.textContent = '—';
    if (durEl) durEl.textContent = '—';
    return;
  }

  titleEl.textContent  = track.title  || '—';
  artistEl.innerHTML   = renderTrackArtistLinks(track);

  if (heartBtn) heartBtn.style.display = '';
  _updateHeartState(track);

  if (vinyl && center) {
    const hash = [...(track.title || '')].reduce((a, c) => a + c.charCodeAt(0), 0);
    center.style.background = _VINYL_COLORS[hash % _VINYL_COLORS.length];
    // Show cover art if available
    const existingCover = vinyl.querySelector('.player-vinyl-cover');
    if (track.cover_url) {
      if (!existingCover) {
        const img = document.createElement('img');
        img.className = 'player-vinyl-cover';
        vinyl.prepend(img);
      }
      vinyl.querySelector('.player-vinyl-cover').src = track.cover_url;
      vinyl.classList.add('has-cover');
    } else {
      existingCover?.remove();
      vinyl.classList.remove('has-cover');
    }
  }

  _updateMediaSession(track);

  const suffix = (track.format || track.suffix || '').toUpperCase();
  const br = track.bitRate || (track.bitrate ? Math.round(track.bitrate / 1000) : null);
  fmtEls.forEach(el => {
    if (suffix) {
      el.textContent = br ? `${suffix} · ${br}` : suffix;
      el.style.display = '';
    } else {
      el.style.display = 'none';
    }
  });

  const q = _qualityBadgeInfo(track.quality_verdict, track.quality_cutoff_hz);
  qualEls.forEach(el => {
    if (q) {
      el.textContent = q.label;
      el.setAttribute('data-tooltip', q.title);
      el.setAttribute('tabindex', '0');
      el.className = `player-quality ${q.cls}`;
      el.style.display = '';
    } else {
      el.removeAttribute('data-tooltip');
      el.style.display = 'none';
    }
  });

  // Reset the scrubber only for a new track. Every snapshot passes through
  // here; resetting on each one left the bar at 0 while paused (no
  // 'timeupdate' comes to fill it back in) under a time that said 0:52.
  if (track.id !== _barTrackId) {
    _barTrackId = track.id;
    _setScrubPct(0);
  } else {
    const a = _audio();
    if (_deviceIsActive && a && a.duration) _setScrubPct((a.currentTime / a.duration) * 100);
  }
  const durEl = document.getElementById('player-time-dur');
  if (durEl) durEl.textContent = track.duration ? _fmtTime(track.duration) : '—';

  // Sync player sheet
  _updatePlayerSheet(track);
}

// ── Mobile player sheet ───────────────────────────────────────────────────────

// Single source of truth for "the compact layout is active" — must stay in
// step with the mobile @media block in style.css (bottom tab bar + mini
// player pill). Previously hard-coded to 480 here while the stylesheet
// switched the player bar off at 768, so 481–768px wide screens (tablets,
// phones in landscape, split-screen) got no player UI at all: the desktop bar
// was hidden by CSS and the sheet refused to open.
const MOBILE_BREAKPOINT = 768;
function _isMobileLayout() { return window.innerWidth <= MOBILE_BREAKPOINT; }

function _mobilePlayerBarClick(e) {
  // A computer: the cassette or the track's name opens Now Playing (as a tap
  // on the mini player does in the app). A phone: anywhere on the pill.
  if (!_isMobileLayout()) {
    if (e.target.closest('#player-vinyl, .player-title')) openPlayerSheet();
    return;
  }
  if (e.target.closest('button')) return; // don't intercept pause btn
  openPlayerSheet();
}

function openPlayerSheet() {
  document.getElementById('player-sheet')?.classList.remove('hidden');
  _updatePlayerSheet(_snapshot.current_track);
  _renderVolumeSheet();
  // Re-sync icon/time from the real <audio> element rather than trusting
  // whatever's currently sitting in the DOM — #sheet-play-icon/
  // #player-time-cur-sheet are only ever written by native play/pause/
  // timeupdate events, which might not have fired since the template's
  // hardcoded defaults (▶︎, "0:00") were last overwritten, or might be
  // stale if this device has been active for a while without the sheet
  // being open to receive those updates live.
  const audio = _audio();
  if (audio && _deviceIsActive) {
    _setPlayIcon(!audio.paused);
    if (audio.duration) _setTimeDisplay(audio.currentTime, (audio.currentTime / audio.duration) * 100);
  }
}

function closePlayerSheet() {
  document.getElementById('player-sheet')?.classList.add('hidden');
  // Lyrics shown in the player go with it.
  if (document.getElementById('lyrics-view')?.classList.contains('lyrics-inline')) closeLyrics();
}

// ── Drag-to-dismiss for bottom sheets (player sheet, queue & devices popovers) ──

function _initSheetDrag(handleEl, sheetEl, closeFn) {
  if (!handleEl || !sheetEl) return;
  let startY = 0, dy = 0, dragging = false;

  function onMove(e) {
    if (!dragging) return;
    const y = e.touches ? e.touches[0].clientY : e.clientY;
    dy = Math.max(0, y - startY);
    sheetEl.style.transform = `translateY(${dy}px)`;
  }
  function onEnd() {
    if (!dragging) return;
    dragging = false;
    sheetEl.style.transition = 'transform .25s cubic-bezier(.32,.72,0,1)';
    if (dy > 90) closeFn();
    sheetEl.style.transform = '';
    setTimeout(() => { sheetEl.style.transition = ''; }, 260);
    document.removeEventListener('touchmove', onMove);
    document.removeEventListener('touchend', onEnd);
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onEnd);
  }
  function onStart(e) {
    dragging = true;
    dy = 0;
    startY = e.touches ? e.touches[0].clientY : e.clientY;
    sheetEl.style.transition = 'none';
    document.addEventListener('touchmove', onMove, {passive: true});
    document.addEventListener('touchend', onEnd);
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onEnd);
  }
  handleEl.addEventListener('touchstart', onStart, {passive: true});
  handleEl.addEventListener('mousedown', onStart);
}

function _updatePlayerSheet(track) {
  const sheet = document.getElementById('player-sheet');
  if (!sheet || sheet.classList.contains('hidden')) return;
  const titleEl  = document.getElementById('sheet-title');
  const artistEl = document.getElementById('sheet-artist');
  const labelEl  = null;   // the deck draws the cover now (_renderDecks)
  _renderDecks(track);
  if (titleEl)  titleEl.textContent = track?.title || '—';
  if (artistEl) artistEl.innerHTML  = track ? renderTrackArtistLinks(track) : '';
  if (labelEl) {
    const hash = [...(track?.title || '')].reduce((a, c) => a + c.charCodeAt(0), 0);
    labelEl.style.background = _VINYL_COLORS[hash % _VINYL_COLORS.length];
    // Only when the cover changes: this runs on every snapshot (pause, resume,
    // heartbeat), and a fresh <img> each time made the cover blink.
    const cover = track?.cover_url || '';
    if (labelEl.dataset.cover !== cover) {
      labelEl.dataset.cover = cover;
      labelEl.innerHTML = cover ? `<img src="${escAttr(cover)}" alt="">` : '';
    }
  }
  const durEl = document.getElementById('player-time-dur-sheet');
  if (durEl) durEl.textContent = track?.duration ? _fmtTime(track.duration) : '—';
}

// ── Liked tracks (heart button) ───────────────────────────────────────────────
// Cache of beets_ids known to be liked, lazily populated on first check and
// kept in sync by our own toggles — good enough for a single-session UI
// affordance without a round-trip on every snapshot tick.
let _likedIdsCache = null;
let _heartCheckedTrackId = null;

// Two separate heart buttons exist in the DOM — #player-heart in the
// compact mini player bar (base.html, becomes visible via _updatePlayerBar
// whenever a track is active) and #player-sheet-heart in the full-screen
// player overlay — both must reflect the same liked state.
function _playerHeartBtns() {
  return [document.getElementById('player-heart'), document.getElementById('player-sheet-heart')].filter(Boolean);
}

async function _updateHeartState(track) {
  const btns = _playerHeartBtns();
  if (!btns.length) return;
  if (!track?.id) { btns.forEach(b => b.classList.remove('is-liked')); _heartCheckedTrackId = null; return; }
  if (_heartCheckedTrackId === track.id) return;
  _heartCheckedTrackId = track.id;
  if (_likedIdsCache === null) {
    try {
      const r = await fetch('/api/library/liked/ids');
      _likedIdsCache = new Set(await r.json());
    } catch { _likedIdsCache = new Set(); }
  }
  const liked = _likedIdsCache.has(track.id);
  btns.forEach(b => b.classList.toggle('is-liked', liked));
}

// Right-click on the currently-playing track's name (mini bar or full sheet)
// opens the same track menu a library row's ⋯/right-click does.
function showCurrentTrackMenu(event) {
  const track = _snapshot.current_track;
  if (!track) { event.preventDefault(); return; }
  showTrackMenu({
    artist: track.artist || '', title: track.title || '', album: track.album || '',
    id: track.id || null, cover: track.cover_url || '',
    artists: (track.artists || []).map(a => a.name),
  }, event);
}

async function toggleLikedCurrentTrack() {
  const track = _snapshot.current_track;
  if (!track?.id) return;
  try {
    const r = await fetch(`/api/library/liked/${track.id}/toggle`, {method: 'POST'});
    const res = await r.json();
    if (_likedIdsCache) {
      if (res.liked) _likedIdsCache.add(track.id); else _likedIdsCache.delete(track.id);
    }
    _playerHeartBtns().forEach(b => b.classList.toggle('is-liked', res.liked));
  } catch { showToast(tr('Network error'), 'error'); }
}

// Per-row heart button (trackCardHtml, visible on row hover) — same toggle
// endpoint as the player hearts, kept in sync with the same cache so liking
// a track from a list and from the now-playing player never disagree.
async function toggleLikedTrack(beetsId, btnEl) {
  try {
    const r = await fetch(`/api/library/liked/${beetsId}/toggle`, {method: 'POST'});
    const res = await r.json();
    if (_likedIdsCache) {
      if (res.liked) _likedIdsCache.add(beetsId); else _likedIdsCache.delete(beetsId);
    }
    btnEl.classList.toggle('is-liked', res.liked);
    if (_snapshot?.current_track?.id === beetsId) {
      _playerHeartBtns().forEach(b => b.classList.toggle('is-liked', res.liked));
    }
  } catch { showToast(tr('Network error'), 'error'); }
}

// Applies known liked state to every heart rendered in containerEl — call
// after populating any track list, since trackCardHtml renders hearts in
// their default (unliked) state synchronously with no way to know real
// status ahead of time.
async function syncLikedHearts(containerEl) {
  if (!containerEl) return;
  if (_likedIdsCache === null) {
    try {
      const r = await fetch('/api/library/liked/ids');
      _likedIdsCache = new Set(await r.json());
    } catch { _likedIdsCache = new Set(); }
  }
  containerEl.querySelectorAll('.track-heart-btn[data-track-id]').forEach(btn => {
    const id = parseInt(btn.dataset.trackId, 10);
    btn.classList.toggle('is-liked', _likedIdsCache.has(id));
  });
}

function _renderVolumeSheet() {
  _renderVolume();
}

// ── Media Session API (lock screen / OS media controls) ──────────────────────

function _updateMediaSession(track) {
  if (!('mediaSession' in navigator)) return;
  const ms = navigator.mediaSession;
  ms.metadata = new MediaMetadata({
    title:  track.title  || '',
    artist: track.artist || '',
    album:  track.album  || '',
    // The lock screen picks the size it wants; one URL listed at several sizes
    // is the usual way to let it scale the same image.
    artwork: track.cover_url
      ? [96, 192, 256, 384, 512].map(n => ({src: track.cover_url, sizes: `${n}x${n}`}))
      : [],
  });
  const audio = () => _audio();
  const seekTo = t => {
    const a = audio();
    if (_deviceIsActive && a) a.currentTime = t;
    _sendPlayerCommand('seek', {position: t});
  };
  const handlers = {
    play:          () => {
      const a = audio();
      pbLog(`mediaSession:play ${_audioState()}`);
      // Locked phone, paused in the background: iOS reports play() as done but
      // the element stays silent at the same position (every case in the
      // playback log). Reopen the track right away instead of finding that
      // out 1.5 s later.
      // play() has to run right here, synchronously inside the lock-screen
      // tap — an await first (looking the track up in the cache) can lose the
      // permission to start audio. _verifyResumeProgress reopens it if needed.
      if (a?.paused) { _assertAudioSession(); playerTogglePlay(); }
      // The lock screen shows "pause" while the stream is hung, so the user taps
      // "play": re-open the stream at the same spot instead of doing nothing.
      else if (a && _deviceIsActive) _reloadCurrentAudio(a.currentTime);
    },
    pause:         () => { pbLog(`mediaSession:pause ${_audioState()}`); if (audio() && !audio().paused) playerTogglePlay(); },
    stop:          () => { pbLog(`mediaSession:stop ${_audioState()}`); if (audio() && !audio().paused) playerTogglePlay(); },
    previoustrack: () => playerPrev(),
    nexttrack:     () => playerNext(),
    seekto:        d => seekTo(d.seekTime || 0),
    // Deliberately NOT seekbackward/seekforward: with those registered iOS shows
    // ±10 s buttons in place of previous/next track on the lock screen.
    seekbackward:  null,
    seekforward:   null,
  };
  // Not every browser knows every action — an unsupported one throws.
  for (const [action, fn] of Object.entries(handlers)) {
    try { ms.setActionHandler(action, fn); } catch {}   // null clears any earlier handler
  }
}

// Lets the lock screen draw a real scrubber. Throttled: timeupdate fires ~4x/s.
let _msPositionAt = 0;
function _updateMediaPosition() {
  if (!('mediaSession' in navigator) || !navigator.mediaSession.setPositionState) return;
  const audio = _audio();
  if (!audio || !isFinite(audio.duration) || !audio.duration) return;
  const now = Date.now();
  if (now - _msPositionAt < 1000) return;
  _msPositionAt = now;
  try {
    navigator.mediaSession.setPositionState({
      duration: audio.duration, playbackRate: audio.playbackRate || 1,
      position: Math.min(audio.currentTime, audio.duration),
    });
  } catch {}
}

// ── Shared player state (SSE) ─────────────────────────────────────────────────
// Single source of truth lives on the server (PlayerState in web/app.py).
// Every tab opens this stream on load and re-renders from each snapshot —
// no local queue mutation, no localStorage persistence, no per-device
// divergence. A page reload just re-subscribes and gets the current state
// back immediately (subscribe() pushes a snapshot right away).

let _lastAudioTrackId    = null;
let _wasActiveDevice     = false;
// Volume is deliberately NOT one shared number anymore. There are two
// independent levels and the slider edits whichever one is actually making
// sound here:
//   _deviceVolume/_deviceMuted — the shared PlayerState level, i.e. the
//     volume of the *remote* renderer (the cast client's mpv). Lives on the
//     server, same for everyone, edited via the `volume`/`mute` commands.
//   _streamVolume/_streamMuted — this browser's own <audio> level while it
//     is the active device. Purely local (localStorage), never broadcast:
//     turning down the stream in one tab must not turn down the speaker in
//     the kitchen, and vice versa.
let _deviceVolume        = 1.0;
let _deviceMuted         = false;
let _deviceVolumeSeen    = false;   // has a snapshot ever set the two above?
let _streamVolume        = _loadStreamVolume();
let _streamMuted         = _loadStreamMuted();
let _progressTicker      = null;
let _progressTickerTrackId = null;
let _lastTickerPosition  = 0;

// Which player this tab is driving: 'me' (your own queue, played on your own
// devices) or 'd:<id>' — a shared speaker's jam, one queue everyone with
// access controls. Per tab (sessionStorage): two tabs may sit in different
// rooms, and a reload keeps you where you were.
let _room = (() => { try { return sessionStorage.getItem('groove_room') || 'me'; } catch { return 'me'; } })();
let _playerES = null;
let _lastSeekSeq = null;     // see _onPlayerSnapshot
// Where the current track should start from after the app reopened. iOS does not
// load an <audio> until play(), so setting currentTime up front is silently lost;
// it is applied again the moment playback actually begins (see _applyRestorePos).
let _restorePos = null;       // {id, pos}
let _bootSeen = false;       // has the first snapshot since this page/app opened been handled?

function _startPlayerStream() {
  if (_playerES) _playerES.close();
  const es = _playerES = new EventSource('/api/player/stream?room=' + encodeURIComponent(_room));
  es.onmessage = (e) => {
    if (_playerES !== es) return;
    try { _onPlayerSnapshot(JSON.parse(e.data)); } catch {}
  };
  es.onerror = () => {}; // EventSource auto-reconnects on its own
}

// Switch between your own player and a shared speaker's jam.
async function switchRoom(room) {
  if (room === _room) return;
  // Joining a jam silences your own player first — otherwise this device would
  // keep playing your private queue under the speaker's music.
  if (_room === 'me' && room !== 'me') await _sendPlayerCommand('pause');
  _room = room;
  _lastSeekSeq = null;
  try { sessionStorage.setItem('groove_room', room); } catch {}
  _snapshot = {queue: []};
  _lastAudioTrackId = null;
  _startPlayerStream();
  closeDevicesPopover();
  const jamHost = room.startsWith('u:') && _jam.joined?.room === room ? _jam.joined.host_name : null;
  showToast(room === 'me' ? tr('Back to your own player')
          : jamHost ? `${tr('Joined {0}\'s jam', jamHost)}` : tr('Controlling the shared speaker'), 'success');
}

function _onPlayerSnapshot(snap) {
  // We just moved to the next track locally (see _onAudioEnded) and the server
  // has not caught up yet — a snapshot still naming the previous track must not
  // pull the audio back to it.
  if (_optimisticIdx >= 0) {
    const caughtUp = snap.current_track?.id === _optimisticId || snap.current_idx >= _optimisticIdx;
    if (caughtUp || Date.now() - _optimisticAt > 8000) _optimisticIdx = -1;
    else if (_deviceIsActive) return;
  }
  // First state after the app (re)opens. If the server still has this device as the
  // one playing, restore the track and position but DON'T start the sound: opening the
  // app must never make noise by itself (and iOS refuses autoplay without a tap anyway —
  // which used to surface as a red "Play failed" error). The server is told, so every
  // other screen shows "paused" too; one tap on play continues from the same place.
  if (!_bootSeen) {
    _bootSeen = true;
    pbLog(`boot snapshot: status=${snap.status} track=${snap.current_track?.id} pos=${Number(snap.position).toFixed(1)}s active=${snap.active_device_id} me=${_getDeviceId()}`);
    if (snap.status === 'playing' && snap.active_device_id === _getDeviceId()) {
      snap = {...snap, status: 'paused'};
      _sendPlayerCommand('pause');
      pbLog(`boot: server said "playing" for this device at ${Number(snap.position).toFixed(1)}s; restored as paused`);
    }
  }
  _snapshot = {...snap, queue: snap.queue || []};
  window._snapRecvAt = performance.now();   // lyrics.js extrapolates position from here
  const track = _snapshot.current_track;
  _onPreviewSnapshot(_snapshot);

  // Only the *device* level comes off the snapshot. This browser's stream
  // level is local and must survive every broadcast — an earlier version
  // overwrote it here, which is exactly why the slider appeared to control
  // nothing but the remote renderer.
  //
  // The one exception is a genuine change: someone on another device moved
  // the slider while *we* are the renderer, which can only mean "turn down
  // what I'm hearing", so we adopt it. Distinguishing a real change from a
  // routine snapshot is what _deviceVolumeSeen is for — without it the very
  // first snapshot (the server persists volume across restarts) would look
  // like a change and clobber the restored local level on every page load.
  const volChanged = _deviceVolumeSeen &&
    (snap.volume !== _deviceVolume || snap.muted !== _deviceMuted);
  _deviceVolume = snap.volume;
  _deviceMuted  = snap.muted;
  _deviceVolumeSeen = true;
  _renderRadioButtons();
  if (_playerShuffle !== !!snap.shuffle) { _playerShuffle = !!snap.shuffle; _renderShuffleButtons(); }

  _deviceIsActive = _snapshot.active_device_id === _getDeviceId();

  // Someone moved the slider on ANOTHER device: this one is the speaker, so it
  // has to follow. Routine snapshots carry the same seek_seq and are ignored.
  if (typeof snap.seek_seq === 'number') {
    if (_lastSeekSeq !== null && snap.seek_seq !== _lastSeekSeq && _deviceIsActive) {
      const a = _audio();
      if (a && a.src && isFinite(snap.position)) { try { a.currentTime = snap.position; } catch {} }
    }
    _lastSeekSeq = snap.seek_seq;
  }

  if (volChanged && _deviceIsActive && !_systemVolumeOnly) {
    _streamVolume = snap.volume;
    _streamMuted  = snap.muted;
    _saveStreamVolume();
  }

  _updatePlayerBar(track);
  _renderVolume();
  _renderQueuePopover();
  _renderDeviceBadge(snap);

  if (_deviceIsActive) {
    // Icon is driven by this device's own <audio> play/pause events
    // (wired in _initAudio) instead of raw server status — found that
    // trusting server status here made the icon lie after a reload, when
    // the browser silently blocked the resulting autoplay (see
    // _reconcileActiveAudio's doPlay below).
    _stopProgressTicker();
    _reconcileActiveAudio(snap);
    _syncBuffer();
  } else {
    _setPlayIcon(snap.status === 'playing');
    if (_wasActiveDevice) {
      const audio = _audio();
      if (audio && !audio.paused) audio.pause();
    }
    _lastAudioTrackId = null;
    _wasActiveDevice = false;
    _startProgressTicker(snap);
  }

  if (_devicesPopoverOpen) _refreshDevicesPopover();
}

// Reconcile THIS device's <audio> element to match the shared state. Only
// seeks/reloads when the track actually changed or we just became active —
// routine snapshots for an already-correctly-playing track are a no-op so
// native playback isn't interrupted.
function _reconcileActiveAudio(snap) {
  _initAudio();
  const audio = _audio();
  if (!audio) return;
  const track = snap.current_track;
  const trackId = track ? track.id : null;
  const trackChanged = trackId !== _lastAudioTrackId;
  if (trackChanged) _applyStreamVolumeToAudio();
  const justBecameActive = !_wasActiveDevice;

  if (trackChanged || justBecameActive) {
    if (!trackId) {
      audio.pause();
      audio.src = '';
    } else {
      const seekTo = snap.position || 0;
      audio.src = _streamUrl(trackId, seekTo);
      audio.load();
      pbLog(`load track ${trackId} at ${seekTo.toFixed(1)}s (server status ${snap.status})`);
      _restorePos = seekTo > 1 ? {id: trackId, pos: seekTo} : null;
      const doPlay = () => {
        if (seekTo > 0) audio.currentTime = seekTo;
        if (snap.status === 'playing') {
          // Browsers frequently block autoplay right after a page
          // reload since this call isn't tied to a user gesture. A
          // successful play() fires the 'play' event (wired in
          // _initAudio) which sets the icon correctly on its own — this
          // catch only needs to handle the failure case, so the icon
          // doesn't keep claiming "playing" for audio that never started.
          _playAudio(audio);
        }
      };
      if (audio.readyState >= 1) doPlay();
      else audio.addEventListener('loadedmetadata', doPlay, {once: true});
    }
    _lastAudioTrackId = trackId;
  } else {
    if (snap.status === 'playing' && audio.paused) _playAudio(audio);
    else if (snap.status !== 'playing' && !audio.paused) audio.pause();
    // Deliberately does NOT touch audio.currentTime here. An earlier attempt
    // to reconcile position on every routine snapshot (so a seek from a
    // *different* device would reach whichever device is actually playing)
    // caused a cascade of worse regressions — this device's own heartbeat
    // echoing back a since-superseded position and rewinding already-heard
    // audio, phantom restarts, "resume" restarting from 0, stale sheet UI —
    // all tracing back to that one change. Reverted; a real fix for
    // cross-device seeks needs a mechanism that can tell "a genuine seek
    // just happened" apart from "routine snapshot, nothing changed" (the
    // current snapshot shape can't distinguish them), not a threshold.
  }
  _applyStreamVolumeToAudio();
  _wasActiveDevice = true;
}

// Passive devices have no real <audio> playing — interpolate a progress bar
// from the last known position instead (same math the server uses).
function _startProgressTicker(snap) {
  const track = snap.current_track;
  clearInterval(_progressTicker);
  _progressTicker = null;
  _progressTickerTrackId = track ? track.id : null;
  if (!track) return;

  const dur = track.duration || 0;
  const startPos = snap.position || 0;
  const startAt  = Date.now();
  _lastTickerPosition = startPos;
  _setTimeDisplay(startPos, dur > 0 ? (startPos / dur) * 100 : 0);

  if (snap.status !== 'playing') return;
  _progressTicker = setInterval(() => {
    const cur = startPos + (Date.now() - startAt) / 1000;
    _lastTickerPosition = dur > 0 ? Math.min(cur, dur) : cur;
    const pct = dur > 0 ? (_lastTickerPosition / dur) * 100 : 0;
    _setTimeDisplay(_lastTickerPosition, pct);
  }, 1000);
}

function _stopProgressTicker() {
  clearInterval(_progressTicker);
  _progressTicker = null;
  _progressTickerTrackId = null;
}

// "Playing on X" badge under the artist name — tappable to reclaim playback.
function _renderDeviceBadge(snap) {
  const artistEl  = document.getElementById('player-artist');
  const sheetRow  = document.getElementById('sheet-device-row');
  const sheetLabel = document.getElementById('sheet-device-label');
  let badge = document.getElementById('player-device-badge');

  // A jam guest hears the music wherever the host plays it; taking the
  // playback over to the guest's own phone would just stop it for the host.
  const jamHost = _room.startsWith('u:') ? (_jam.joined?.host_name || tr('the host')) : null;
  // No speaker at all (the last one paused and went away): nothing is playing
  // anywhere, and Play here simply claims it — reopening the app used to show
  // "Playing on another device" for a track that was paused on this very phone.
  if (_deviceIsActive || !snap.current_track || (!snap.active_device_id && !jamHost)) {
    badge?.remove();
    if (sheetRow) sheetRow.style.display = 'none';
    return;
  }

  const activeDev = _knownDevices.find(d => d.device_id === snap.active_device_id);
  const activeName = jamHost ? `${tr('{0}\'s device', jamHost)}` : (activeDev?.device_name || tr('another device'));
  const playHere = document.getElementById('sheet-play-here-btn');
  if (playHere) playHere.style.display = jamHost ? 'none' : '';
  if (!badge && artistEl) {
    badge = document.createElement('div');
    badge.id = 'player-device-badge';
    badge.className = 'player-device-badge';
    badge.style.cursor = 'pointer';
    badge.title = tr('Tap to play here');
    badge.addEventListener('click', e => {
      e.stopPropagation();
      if (_room.startsWith('u:')) { openDevicesPopover(); return; }
      transferPlayback(_getDeviceId());
    });
    artistEl.after(badge);
  }
  if (badge) badge.textContent = `${tr('Playing on {0}', activeName)}`;
  if (sheetRow)   sheetRow.style.display = 'flex';
  if (sheetLabel) sheetLabel.textContent  = `${tr('Playing on {0}', activeName)}`;
}

// ── Sidebar library stats ─────────────────────────────────────────────────────

async function _refreshSidebarStats() {
  try {
    const r = await fetch('/api/beets/stats');
    if (!r.ok) return;
    const d = await r.json();
    const countEl = document.getElementById('sidebar-track-count');
    if (countEl) {
      if (d.available && d.songCount) {
        countEl.textContent = `${tr('{0} tracks · {1} albums', d.songCount, d.albumCount)}`;
      } else if (!d.available) {
        countEl.textContent = tr('Library not indexed');
      }
    }
  } catch {}
}

// ── Download helper ───────────────────────────────────────────────────────────

async function downloadTrack(data) {
  try {
    const r = await fetch('/api/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    const res = await r.json();
    if (res.status === 'already_in_library') {
      showToast(tr('Already in library'), 'info');
    } else if (res.download_id) {
      showToast(`Queued: ${data.title}`, 'success');
      _searchPicked();
      loadFullQueue();
    } else {
      showToast(res.error || tr('Download failed'), 'error');
    }
  } catch (e) {
    showToast(tr('Network error'), 'error');
  }
}

// ── Downloads page (/downloads): searches still open, then the downloads ─────
// As in the app: searches on top (open one to pick a copy), then what is
// downloading, what failed, and the last few done.

let _dlpShowAllDone = false;

function renderDownloadsPage() {
  const body = document.getElementById('dlp-body');
  if (!body) return;
  const items = _lastQueueItems || [];
  const active = items.filter(i => i.status === 'queued' || i.status === 'downloading');
  const failed = items.filter(i => i.status === 'failed' || i.status === 'cancelled');
  const done = items.filter(i => i.status === 'completed');
  let html = '';
  if (_drawerTabs.length) {
    html += `<div class="dlp-section"><h2>${tr('Searches')}</h2><div class="dlp-sub">${tr('Open one to pick a copy')}</div>` +
      _drawerTabs.slice().reverse().map(t => {
        const n = (t.results || []).length;
        const [artist, ...rest] = (t.label || '').split(' — ');
        const title = rest.join(' — ') || artist;
        const state = t.status === 'searching' ? '<span class="drawer-tab-spin"></span>'
          : (t.status === 'error' || t.status === 'interrupted') ? '<span class="dlp-search-state failed">' + tr('Failed') + '</span>'
          : t.status === 'stale' ? '<span class="dlp-search-state">' + tr('Search again') + '</span>'
          : n ? `<span class="dlp-search-state found">${tr('{0} found ›', n)}</span>` : '<span class="dlp-search-state">' + tr('Nothing found') + '</span>';
        return `<div class="dlp-search" onclick="switchDrawerTab(${t.id});openDrawer()">
          <span class="dlp-search-ic">${t.kind === 'album' || /\[album\]$/.test(t.label) ? '▤' : '♪'}</span>
          <div class="dlp-search-txt"><div class="dlp-search-title">${escHtml(title)}</div>
            ${rest.length ? `<div class="dlp-search-artist">${escHtml(artist)}</div>` : ''}</div>
          ${state}
          <button class="dlp-x" title="${tr('Remove')}" onclick="closeDrawerTab(${t.id}, event)">×</button>
        </div>`;
      }).join('') + '</div>';
  }
  if (active.length) {
    html += `<div class="dlp-section"><h2>${tr('Downloading')}</h2>${active.map(_queueItemHtml).join('')}</div>`;
  }
  if (failed.length) {
    html += `<div class="dlp-section"><h2>${tr('Failed')}</h2>${failed.slice().reverse().map(_queueItemHtml).join('')}</div>`;
  }
  if (done.length) {
    const shown = _dlpShowAllDone ? done.slice().reverse() : done.slice().reverse().slice(0, 5);
    html += `<div class="dlp-section"><h2>${tr('Done')}</h2>${shown.map(_queueItemHtml).join('')}
      ${done.length > 5 ? `<button class="dlp-more" onclick="_dlpShowAllDone=!_dlpShowAllDone;renderDownloadsPage()">${_dlpShowAllDone ? tr('Show fewer') : `${tr('Show all {0}', done.length)}`}</button>` : ''}
      <div class="dlp-foot">${tr('Done downloads leave this list after 2 days, failed ones after a week. The music stays in your library.')}</div></div>`;
  }
  if (!html) html = '<div class="dlp-empty">' + tr('Nothing downloading') + '</div>';
  body.innerHTML = html;
  const clear = document.getElementById('dlp-clear');
  if (clear) clear.hidden = !(failed.length || done.length || _drawerTabs.some(t => t.status !== 'searching'));
}

// Clear: what's done and failed, and the searches that have finished.
async function downloadsPageClear() {
  _drawerTabs.filter(t => t.status !== 'searching').forEach(t => closeDrawerTab(t.id));
  try { await fetch('/api/queue/clear_done', {method: 'POST'}); } catch {}
  await loadFullQueue();
}

// ── Search Drawer ─────────────────────────────────────────────────────────────

const _drawerTabs = [];
let _drawerActiveId = null; // null = queue view
let _drawerOpen = false;

// A copy picked from the search open in the drawer: as in the app, that
// search has done its job and leaves the list.
function _searchPicked() {
  if (!_drawerOpen || _drawerActiveId === null) return;
  const id = _drawerActiveId;
  setTimeout(() => closeDrawerTab(id), 1200);
}

function _saveDrawerState() {
  try { sessionStorage.setItem('drawer_open', _drawerOpen ? '1' : '0'); } catch {}
}

function openDrawer() {
  _drawerOpen = true;
  document.getElementById('search-drawer').classList.add('open');
  // With no search open this draws the "search for…" hint instead of leaving a blank panel.
  if (_drawerActiveId === null && typeof _renderDrawer === 'function') _renderDrawer();
  document.getElementById('nav-queue-btn')?.classList.add('active');
  _saveDrawerState();
}

function closeDrawer() {
  _drawerOpen = false;
  document.getElementById('search-drawer').classList.remove('open');
  document.getElementById('nav-queue-btn')?.classList.remove('active');
  _saveDrawerState();
}

function toggleDrawer() {
  if (_drawerOpen) closeDrawer(); else openDrawer();
}

function drawerSearch({artist = '', title = '', album = '', sources = null}) {
  const srcLabel = sources && sources.length === 1 ? ` [${sources[0]}]` : '';
  const label = ([artist, title || album].filter(Boolean).join(' — ') || tr('Search')) + srcLabel;
  const existing = _drawerTabs.find(t => t.label === label);
  if (existing) {
    _drawerActiveId = existing.id;
    _renderDrawer();
    openDrawer();
    return;
  }
  const id = Date.now();
  const tab = {id, at: Date.now(), label, status: 'searching', results: [], controller: new AbortController(), sources, artist, title, album};
  _drawerTabs.push(tab);
  _drawerActiveId = id;
  _renderDrawer();
  openDrawer();
  _runDrawerSearch(tab, {artist, title, album, sources});
  _saveDrawerTabs();
}

// ── Album-peer search (Soulseek full-album) — a drawer tab like any other ──
// Moved here from recommendations.js: was previously rendered inline inside
// Discover's album view; now opens as a drawer tab like every other search,
// consistent with the rest of the app.

function drawerAlbumSearch(artist, album) {
  const label = `${artist} — ${album} [album]`;
  const existing = _drawerTabs.find(t => t.label === label);
  if (existing) {
    _drawerActiveId = existing.id;
    _renderDrawer();
    openDrawer();
    return;
  }
  const id = Date.now();
  const tab = {id, at: Date.now(), label, status: 'searching', results: [], kind: 'album', artist, album};
  _drawerTabs.push(tab);
  _drawerActiveId = id;
  _renderDrawer();
  openDrawer();
  _runAlbumPeerSearch(tab);
  _saveDrawerTabs();
}

async function _runAlbumPeerSearch(tab) {
  try {
    const r = await fetch(
      `/api/search/album?artist=${encodeURIComponent(tab.artist)}&album=${encodeURIComponent(tab.album)}`
    );
    const results = await r.json();
    tab.results = Array.isArray(results) ? results : [];
    tab.status = r.ok ? 'done' : 'error';
  } catch {
    // The request died (page backgrounded, network drop) — not "no peers".
    _searchInterrupted(tab);
  }
  if (_drawerActiveId === tab.id) _renderDrawer();
}

// Live reachability signal per peer — shown so a stalled/offline source is
// obvious before it's picked, instead of discovering it 15 minutes into a
// stuck download. See search/soulseek.py::_availability_tier for the source.
const _AVAILABILITY_LABEL = {
  available: tr('Available'),
  queued:    tr('Queued'),
  away:      tr('Away'),
  offline:   tr('Offline'),
  unknown:   tr('Unknown'),
};

function _availabilityBadgeHtml(r) {
  const tier = r.availability || 'unknown';
  const label = _AVAILABILITY_LABEL[tier] || _AVAILABILITY_LABEL.unknown;
  let title = label;
  if (tier === 'queued' && typeof r.queue_length === 'number' && r.queue_length > 0) {
    title += ` ${tr('· {0} ahead', r.queue_length)}`;
  }
  return `<span class="peer-avail peer-avail-${escAttr(tier)}" title="${escAttr(title)}">
    <span class="peer-avail-dot"></span>${escHtml(label)}
  </span>`;
}

// ── Album folder vs. the album's real tracklist ──────────────────────────────
// The server matches each folder's files to the tracklist (iTunes/MusicBrainz)
// and sends r.match = {expected, matched, extra:[filename], missing:[title],
// exact, source}; files carry in_album / album_track. Folders come ranked
// closest-to-the-album first.
let _albumSrcSeq = 0;
const _albumSrcStore = {};

function _albumMatchBadgeHtml(m, fileCount) {
  if (!m) return '';
  if (m.exact) {
    return `<span class="album-match album-match-ok" title="All ${m.expected} tracks of the album (${escAttr(m.source)}), nothing else">✓ ${m.expected}/${m.expected}</span>`;
  }
  const bits = [];
  if (m.missing.length) bits.push(`${m.missing.length} missing`);
  if (m.extra.length) bits.push(`${tr('{0} not on album', m.extra.length)}`);
  return `<span class="album-match album-match-warn" title="Album has ${m.expected} tracks (${escAttr(m.source)}); this folder has ${fileCount} files">${tr('⚠ {0} files · album {1} · {2}', fileCount, m.expected, bits.join(', '))}</span>`;
}

function _registerAlbumSource(username, files, match, artist, album) {
  const id = ++_albumSrcSeq;
  _albumSrcStore[id] = {username, files: files || [], match: match || null, artist, album};
  return id;
}

// Download a stored source. With a tracklist mismatch the user first picks
// which files to take (the ones not on the album start unticked).
async function downloadAlbumSource(srcId, btn) {
  const src = _albumSrcStore[srcId];
  if (!src) return;
  const files = await pickAlbumFiles(src);
  if (!files) return;
  await downloadAlbumFromPeer(src.username, files, src.artist, src.album, null, btn);
}

// Resolves to the files to download, or null when cancelled.
function pickAlbumFiles(src) {
  const m = src.match;
  if (!m || m.exact) return Promise.resolve(src.files);
  return new Promise(resolve => {
    document.getElementById('album-pick-modal')?.remove();
    const modal = document.createElement('div');
    modal.id = 'album-pick-modal';
    modal.className = 'pl-picker-modal';
    const done = val => { modal.remove(); resolve(val); };
    const name = f => f.filename.replace(/\\/g, '/').split('/').pop();
    const order = [...src.files].sort((a, b) => (b.in_album ? 1 : 0) - (a.in_album ? 1 : 0));
    const rows = order.map(f => {
      const idx = src.files.indexOf(f);
      return `
      <label class="album-pick-row${f.in_album ? '' : ' album-pick-extra'}">
        <input type="checkbox" data-idx="${idx}" ${f.in_album ? 'checked' : ''}>
        <span class="album-pick-name">${escHtml(name(f))}
          ${f.in_album
            ? `<span class="album-pick-track">→ ${escHtml(f.album_track || '')}</span>`
            : '<span class="album-pick-tag">' + tr('not on album') + '</span>'}
        </span>
        <span class="album-pick-meta">${escHtml([f.quality_label, f.size_mb].filter(Boolean).join(' · '))}</span>
      </label>`;
    }).join('');
    const missing = m.missing.length ? `
      <div class="album-pick-missing">
        <div class="album-pick-subtitle">${tr('Not in this folder ({0}):', m.missing.length)}</div>
        ${m.missing.map(t => `<div>• ${escHtml(t)}</div>`).join('')}
      </div>` : '';
    modal.innerHTML = `
      <div class="pl-picker-box album-pick-box">
        <div class="pl-picker-handle"><div class="qp-drag"></div></div>
        <div class="pl-picker-header">
          <span class="pl-picker-title">${tr('Folder ≠ album')}</span>
          <button class="btn-icon" data-act="cancel">×</button>
        </div>
        <div class="album-pick-summary">
          ${tr('The album has')} <b>${m.expected}</b> ${tr('tracks ({0}); this folder has', escHtml(m.source))}
          <b>${src.files.length}</b> ${tr('files — {0} match the tracklist{1}{2}.', m.matched, m.extra.length ? `, <b>${m.extra.length}</b> ${tr('are not on the album')}` : '', m.missing.length ? `, <b>${m.missing.length}</b> ${tr('album tracks are missing')}` : '')}
        </div>
        <div class="pl-picker-list album-pick-list">${rows}${missing}</div>
        <div class="album-pick-actions">
          <button class="btn btn-ghost btn-sm" data-act="all">${tr('Tick all')}</button>
          <button class="btn btn-ghost btn-sm" data-act="cancel">${tr('Cancel')}</button>
          <button class="btn btn-primary btn-sm" data-act="ok"></button>
        </div>
      </div>`;
    const boxes = () => [...modal.querySelectorAll('input[type=checkbox]')];
    const okBtn = modal.querySelector('[data-act=ok]');
    const refresh = () => {
      const n = boxes().filter(b => b.checked).length;
      okBtn.textContent = `${tr('↓ Download {0}', n)}`;
      okBtn.disabled = n === 0;
    };
    modal.addEventListener('change', refresh);
    modal.addEventListener('click', e => {
      if (e.target === modal) return done(null);
      const act = e.target.closest('[data-act]')?.dataset.act;
      if (act === 'cancel') done(null);
      else if (act === 'all') { boxes().forEach(b => { b.checked = true; }); refresh(); }
      else if (act === 'ok') done(boxes().filter(b => b.checked).map(b => src.files[+b.dataset.idx]));
    });
    refresh();
    document.body.appendChild(modal);
  });
}

function _renderAlbumPeers(el, results, artist, album) {
  if (!Array.isArray(results) || !results.length) {
    el.innerHTML = '<div class="disc-msg">' + tr('No album sources found on Soulseek') + '</div>';
    return;
  }
  const ref = results.find(r => r.match)?.match;
  el.innerHTML = `
    <div class="info-section-title">${tr('Soulseek Album Sources')}</div>
    ${ref
      ? `<div class="album-peers-ref">${tr('Album has {0} tracks ({1}) — closest copies first', ref.expected, escHtml(ref.source))}</div>`
      : '<div class="album-peers-ref">No tracklist found for this album — track counts can\'t be checked</div>'}
    <div class="album-peers-list">
      ${results.map((r, i) => {
        const srcId = _registerAlbumSource(r.username, r.files, r.match, artist, album);
        const uJ = escAttr(JSON.stringify(r.username));
        const aJ = escAttr(JSON.stringify(artist));
        const alJ = escAttr(JSON.stringify(album));
        const qualLabel = r.best_format === 'FLAC' ? 'FLAC' : 'MP3';
        const qualClass = r.best_format === 'FLAC' ? 'peer-qual-hi' : 'peer-qual-lo';
        return `
          <div class="album-peer-card" id="peer-card-${i}">
            <div class="album-peer-row">
              <div class="album-peer-info">
                <span class="album-peer-name">${escHtml(r.username)}</span>
                ${_availabilityBadgeHtml(r)}
                <span class="${qualClass}">${escHtml(qualLabel)}</span>
                <span class="album-peer-meta">${tr('{0} tracks · {1}★', r.track_count, r.avg_quality.toFixed(1))}</span>
                ${_albumMatchBadgeHtml(r.match, (r.files || []).length)}
              </div>
              <div class="album-peer-btns">
                <button class="btn btn-primary btn-sm" onclick="downloadAlbumSource(${srcId}, this)">
                  ${tr('↓ Download{0}', r.match && !r.match.exact ? '…' : ' ' + r.track_count)}
                </button>
                <button class="btn btn-ghost btn-sm"
                  onclick="browseAlbumUser(${uJ},${aJ},${alJ},'peer-browse-${i}')">
                  ${tr('Browse')}
                </button>
              </div>
            </div>
            <div class="album-peer-folder" title="${escAttr(r.folder || '')}">${escHtml(r.folder_name)}${
              r.artist_unverified ? ' · <em title="This peer\'s folders don\'t name the artist — only the album title matches">' + tr('artist not named') + '</em>' : ''}</div>
            <div class="album-peer-files">
              ${(r.files || []).slice(0, 4).map(f => {
                const n = f.filename.replace(/\\/g, '/').split('/').pop();
                const meta = [f.quality_label, f.size_mb].filter(Boolean).join(' · ');
                return `<span class="album-peer-file${f.in_album === false ? ' album-peer-file-extra' : ''}"${f.in_album === false ? ' title="Not on the album"' : ''}>${escHtml(n)}${meta ? ` <span class="album-peer-file-meta">(${escHtml(meta)})</span>` : ''}</span>`;
              }).join('')}
              ${(r.files || []).length > 4 ? `<span class="album-peer-file-more">${tr('+{0} more', r.files.length - 4)}</span>` : ''}
            </div>
            <div id="peer-browse-${i}" class="album-peer-browse"></div>
          </div>`;
      }).join('')}
    </div>`;
}

async function downloadAlbumFromPeer(username, files, artist, album, cardId, btnEl) {
  const card = cardId ? document.getElementById(cardId) : null;
  const btn = btnEl || card?.querySelector('.btn-primary');
  if (btn) { btn.disabled = true; btn.textContent = tr('Queuing…'); }
  try {
    const resp = await fetch('/api/download/album', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username, files, artist, album}),
    });
    const data = await resp.json();
    if (data.enqueued) _searchPicked();
    const skipped = data.skipped || [];
    if (btn) {
      btn.textContent = `${tr('✓ {0} queued', data.enqueued)}` + (skipped.length ? ` ${tr('· {0} already in library', skipped.length)}` : '');
      if (skipped.length) btn.title = tr('Already in library: ') + skipped.join(', ');
    }
    if (skipped.length) {
      showToast(`${tr('Skipped {0} already in library: {1}{2}', skipped.length, skipped.slice(0, 3).join(', '), skipped.length > 3 ? '…' : '')}`);
    }
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = tr('↓ Retry'); }
    alert(tr('Download failed: ') + e);
  }
}

async function browseAlbumUser(username, artist, album, browseElId) {
  const el = document.getElementById(browseElId);
  if (!el) return;
  el.innerHTML = '<span class="disc-msg" style="padding:8px 0">' + tr('Browsing user…') + '</span>';
  try {
    const resp = await fetch(
      `/api/browse/find_album?username=${encodeURIComponent(username)}&artist=${encodeURIComponent(artist)}&album=${encodeURIComponent(album)}`
    ).then(r => r.json());
    const match = resp.match;
    if (!match) {
      el.innerHTML = '<span class="disc-msg" style="padding:8px 0">' + tr('No matching folder found in user shares') + '</span>';
      return;
    }
    const srcId = _registerAlbumSource(username, match.files, match.match, artist, album);
    el.innerHTML = `
      <div class="album-browse-match">
        <span class="album-peer-folder">${escHtml(match.directory)}</span>
        ${_albumMatchBadgeHtml(match.match, (match.files || []).length)}
        <button class="btn btn-primary btn-sm" onclick="downloadAlbumSource(${srcId}, this)">
          ${tr('↓ Download{0} from browse', match.match && !match.match.exact ? '…' : ' ' + match.file_count)}
        </button>
      </div>
      <div class="album-peer-files">
        ${(match.files || []).map(f => {
          const n = f.filename.replace(/\\/g, '/').split('/').pop();
          const meta = [f.quality_label, f.size_mb].filter(Boolean).join(' · ');
          return `<span class="album-peer-file${f.in_album === false ? ' album-peer-file-extra' : ''}">${escHtml(n)}${meta ? ` <span class="album-peer-file-meta">(${escHtml(meta)})</span>` : ''}</span>`;
        }).join('')}
      </div>`;
  } catch (e) {
    el.innerHTML = `<span class="disc-msg" style="padding:8px 0">${tr('Browse failed: {0}', escHtml(String(e)))}</span>`;
  }
}

function switchDrawerTab(id) {
  _drawerActiveId = id; // null = queue
  _renderDrawer();
}

function closeDrawerTab(id, e) {
  e?.stopPropagation();
  const idx = _drawerTabs.findIndex(t => t.id === id);
  if (idx === -1) return;
  _drawerTabs[idx].controller?.abort();
  _drawerTabs.splice(idx, 1);
  if (_drawerActiveId === id) {
    _drawerActiveId = _drawerTabs.length ? _drawerTabs[Math.min(idx, _drawerTabs.length - 1)].id : null;
  }
  _renderDrawer();
  _saveDrawerTabs();
}

// The open search tabs live on the server, per account — so the same searches
// follow a person from phone to laptop instead of each browser keeping its own.
let _drawerTabsLoaded = false;   // never save before the first load, or an empty list would wipe the server copy

function _saveDrawerTabs() {
  if (!_drawerTabsLoaded) return;
  // As in the app: the latest 20, and only for a few hours (peers come and go).
  while (_drawerTabs.length > 20) _drawerTabs.shift();
  const tabs = _drawerTabs.map(t => ({label: t.label, artist: t.artist||'', title: t.title||'', album: t.album||'', sources: t.sources||null, kind: t.kind||null, at: t.at || Date.now()}));
  fetch('/api/me/drawer_tabs', {
    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({tabs}),
  }).catch(() => {});
}

async function _restoreDrawerTabs() {
  try {
    let saved = (await fetch('/api/me/drawer_tabs').then(r => r.json())).tabs || [];
    if (!saved.length) {
      // One-time carry-over of tabs this browser kept before they moved server-side.
      try { saved = JSON.parse(localStorage.getItem('drawer_tabs') || '[]'); localStorage.removeItem('drawer_tabs'); } catch {}
    }
    _drawerTabsLoaded = true;
    const fresh = Date.now() - 6 * 3600 * 1000;
    saved = saved.filter(s => (s.at || 0) > fresh);
    if (!saved.length || _drawerTabs.length) return;
    saved.forEach(s => {
      const id  = Date.now() + Math.random();
      // Restore as 'stale' — do NOT auto-relaunch; user must tap to re-search
      const tab = {id, at: s.at, label: s.label, status: 'stale', results: [], controller: new AbortController(), sources: s.sources, artist: s.artist, title: s.title, album: s.album, kind: s.kind || null};
      _drawerTabs.push(tab);
    });
    _drawerActiveId = _drawerTabs[_drawerTabs.length - 1]?.id ?? null;
    _renderDrawer();
  } catch {}
}

// Searches cut off while the page was in the background resume by
// themselves once it's visible again. iOS often reports the dropped
// connection only after the page is back, so an interruption noticed while
// visible retries too — at most twice, so a real outage doesn't loop.
function _searchInterrupted(tab) {
  tab.status = 'interrupted';
  if (document.visibilityState === 'visible' && (tab.retries || 0) < 2) {
    tab.retries = (tab.retries || 0) + 1;
    setTimeout(() => { if (tab.status === 'interrupted') _reRunTabSearch(tab.id); }, 800);
  }
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  _drawerTabs.filter(t => t.status === 'interrupted').forEach(t => { t.retries = 0; _reRunTabSearch(t.id); });
});

function _reRunTabSearch(tabId) {
  const tab = _drawerTabs.find(t => t.id === tabId);
  if (!tab) return;
  tab.status = 'searching';
  tab.results = [];
  _renderDrawer();
  if (tab.kind === 'album') {
    _runAlbumPeerSearch(tab);
  } else {
    tab.controller = new AbortController();
    _runDrawerSearch(tab, {artist: tab.artist, title: tab.title, album: tab.album, sources: tab.sources});
  }
}

async function _runDrawerSearch(tab, {artist, title, album, sources = null}) {
  // URLSearchParams stringifies an undefined value as the literal text
  // "undefined" rather than omitting it — album is often not passed for a
  // plain track search. That literal word then rode along inside the actual
  // Soulseek query text server-side (search/engine.py joins every non-empty
  // part into one string), silently zeroing out real results. Found live:
  // "Курган — Запах железа" (350 real results via the API directly) showed
  // "No results found" in the UI purely because of this.
  const params = new URLSearchParams({track: title || '', artist: artist || '', album: album || '', min_quality: 1});
  (sources || ['soulseek', 'youtube']).forEach(s => params.append('sources', s));
  // keyed by source so "replace" batches overwrite only that source's results
  const _bySource = {};

  function _mergeBatch(msg) {
    if (msg.replace) {
      _bySource[msg.source] = msg.results;
    } else {
      _bySource[msg.source] = (_bySource[msg.source] || []).concat(msg.results);
    }
    tab.results = Object.values(_bySource).flat();
  }

  try {
    const resp = await fetch('/api/search/stream?' + params, {signal: tab.controller.signal});
    if (!resp.ok) { tab.status = 'error'; _renderDrawer(); return; }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    let finished = false;

    outer: while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const parts = buf.split('\n\n');
      buf = parts.pop(); // keep incomplete chunk
      for (const chunk of parts) {
        const line = chunk.startsWith('data: ') ? chunk.slice(6) : chunk;
        if (!line.trim()) continue;
        let msg;
        try { msg = JSON.parse(line); } catch { continue; }
        if (msg.type === 'results') {
          _mergeBatch(msg);
          if (_drawerActiveId === tab.id) _renderDrawer();
        }
        if (msg.type === 'done' || msg.type === 'error') { finished = true; break outer; }
      }
    }
    // A stream that ends without "done" was cut off, not finished.
    if (finished) tab.status = 'done'; else _searchInterrupted(tab);
  } catch (e) {
    // iOS drops the connection when the page goes to the background; the
    // server then stops searching too. That's "interrupted", not "nothing".
    if (e.name === 'AbortError') tab.status = 'cancelled'; else _searchInterrupted(tab);
  }
  if (_drawerActiveId === tab.id) _renderDrawer();
}

function _renderDrawer() {
  renderDownloadsPage();
  const tabsEl = document.getElementById('drawer-tabs');
  const resultsEl = document.getElementById('drawer-results');
  if (!tabsEl || !resultsEl) return;

  // Downloads live in one place only — the Downloads button/popover. The
  // drawer is just for searches, so with no search open it shows a hint.
  const queueActive = _drawerActiveId === null;
  tabsEl.innerHTML =
    _drawerTabs.map(t => `
      <div class="drawer-tab${t.id === _drawerActiveId ? ' active' : ''}" onclick="switchDrawerTab(${t.id})">
        ${t.status === 'searching' ? '<span class="drawer-tab-spin"></span>' : ''}
        ${t.status === 'stale' ? '<span class="drawer-tab-stale" title="' + tr('Click to re-search') + '">↻</span>' : ''}
        <span class="drawer-tab-label" title="${escHtml(t.label)}">${escHtml(t.label)}</span>
        <span class="drawer-tab-close" onclick="closeDrawerTab(${t.id}, event)">×</span>
      </div>`).join('');

  if (queueActive) { _renderDrawerEmpty(); return; }

  const tab = _drawerTabs.find(t => t.id === _drawerActiveId);
  if (!tab) { resultsEl.innerHTML = ''; return; }

  const stillSearching = tab.status === 'searching';

  if (tab.status === 'interrupted' || tab.status === 'error') {
    const why = tab.status === 'error' ? tr('Search failed.') : tr('Search was interrupted.');
    resultsEl.innerHTML = `<div class="drawer-stale">
      <span class="storage-dim">${why}</span>
      <button class="btn btn-ghost" onclick="_reRunTabSearch(${tab.id})">${tr('↻ Search again')}</button>
    </div>`;
    return;
  }

  if (tab.status === 'stale') {
    resultsEl.innerHTML = `<div class="drawer-stale">
      <button class="btn btn-ghost" onclick="_reRunTabSearch(${tab.id})">${tr('↻ Re-search: {0}', escHtml(tab.label))}</button>
    </div>`;
    return;
  }

  if (tab.kind === 'album') {
    if (stillSearching) {
      resultsEl.innerHTML = '<div class="drawer-searching"><div class="spinner"></div><span>' + tr('Searching Soulseek…') + '</span></div>';
    } else {
      _renderAlbumPeers(resultsEl, tab.results, tab.artist, tab.album);
    }
    return;
  }

  if (stillSearching && !tab.results.length) {
    resultsEl.innerHTML = '<div class="drawer-searching"><div class="spinner"></div><span>' + tr('Searching…') + '</span></div>';
    return;
  }
  if (!tab.results.length) {
    resultsEl.innerHTML = '<div class="drawer-empty">' + tr('No results found') + '</div>';
    return;
  }

  const searchBanner = stillSearching
    ? '<div class="drawer-searching-more"><div class="spinner spinner-sm"></div><span>' + tr('Still searching…') + '</span></div>'
    : '';

  resultsEl.innerHTML = searchBanner + tab.results.map((r, i) => {
    const fmt = (r.format || '').toUpperCase();
    const quality = fmt + (r.bitrate_kbps ? ` ${r.bitrate_kbps}kbps` : '');
    const size = r.file_size_mb ? ` ${tr('· {0}MB', r.file_size_mb)}` : '';
    const avail = r.availability ? _availabilityBadgeHtml(r) : '';
    const badge = `${avail}<span class="source-badge source-${r.source || 'soulseek'}">${escHtml(fmt)}</span> ${escHtml(quality)}${escHtml(size)}`;
    return trackCardHtml(r, {
      rowId: `dr-${tab.id}-${i}`,
      badge,
      showPreview: true,
      extraBtns: [{label: '↓', onclick: `_drawerDownload(${tab.id},${i})`}],
    });
  }).join('');

  // Non-blocking: check which results are already in the library
  _checkDrawerResultsInLibrary(tab);
}

async function _checkDrawerResultsInLibrary(tab) {
  if (!tab.results.length) return;
  const tracks = tab.results.map(r => ({artist: r.artist || '', title: r.title || ''}));
  try {
    const exists = await fetch('/api/library/exists_bulk', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(tracks),
    }).then(r => r.json());
    if (!Array.isArray(exists)) return;
    exists.forEach((inLib, i) => {
      const card = document.getElementById(`dr-${tab.id}-${i}`);
      if (!card) return;
      const cover = card.querySelector('.track-card-cover');
      if (!cover) return;
      if (inLib) {
        cover.style.position = 'relative';
        if (!cover.querySelector('.lib-check-badge')) {
          const badge = document.createElement('div');
          badge.className = 'lib-check-badge';
          badge.title = tr('Already in library');
          badge.textContent = '✓';
          cover.appendChild(badge);
        }
      } else {
        cover.querySelector('.lib-check-badge')?.remove();
      }
    });
  } catch {}
}

// ── Queue popover ─────────────────────────────────────────────────────────────

let _queuePopoverOpen = false;

function openQueuePopover() {
  _queuePopoverOpen = true;
  document.getElementById('queue-popover').classList.remove('hidden');
  document.getElementById('player-queue-btn')?.classList.add('active');
  _renderQueuePopover();
}

function closeQueuePopover() {
  _queuePopoverOpen = false;
  document.getElementById('queue-popover').classList.add('hidden');
  document.getElementById('player-queue-btn')?.classList.remove('active');
}

function toggleQueuePopover() {
  if (_queuePopoverOpen) closeQueuePopover(); else openQueuePopover();
}

// ── Downloads popover (mobile nav tab) ────────────────────────────────────────

let _downloadsPopoverOpen = false;
let _lastQueueItems = [];

function openDownloadsPopover() {
  _downloadsPopoverOpen = true;
  document.getElementById('downloads-popover').classList.remove('hidden');
  document.getElementById('nav-downloads-btn')?.classList.add('active');
  _renderDownloadsPopover(_lastQueueItems);
  loadFullQueue();
  setTimeout(() => document.addEventListener('click', _dlOutsideClick), 0);
}

function closeDownloadsPopover() {
  _downloadsPopoverOpen = false;
  document.getElementById('downloads-popover')?.classList.add('hidden');
  document.getElementById('nav-downloads-btn')?.classList.remove('active');
  document.removeEventListener('click', _dlOutsideClick);
}

function toggleDownloadsPopover() {
  _downloadsPopoverOpen ? closeDownloadsPopover() : openDownloadsPopover();
}

function _dlOutsideClick(e) {
  const pop = document.getElementById('downloads-popover');
  const navBtn = document.getElementById('nav-downloads-btn');
  if (pop && !pop.contains(e.target) && !navBtn?.contains(e.target)) {
    closeDownloadsPopover();
  }
}

function _renderDownloadsPopover(items) {
  _lastQueueItems = items;
  const listEl = document.getElementById('downloads-popover-list');
  if (!listEl || !_downloadsPopoverOpen) return;

  const metaEl = document.getElementById('downloads-popover-meta');
  const active = items.filter(i => i.status === 'queued' || i.status === 'downloading');
  if (metaEl) metaEl.textContent = active.length ? `${active.length} ACTIVE` : '';

  if (items.length === 0) {
    listEl.innerHTML = '<div class="qp-empty">' + tr('No downloads yet') + '</div>';
    return;
  }
  const sorted = [...items].sort((a, b) =>
    (_STATUS_ORDER[a.status] ?? 9) - (_STATUS_ORDER[b.status] ?? 9)
  );
  listEl.innerHTML = sorted.map(_queueItemHtml).join('');
}

function _renderQueuePopover() {
  const popover = document.getElementById('queue-popover');
  if (!popover || !_queuePopoverOpen || _qpDrag) return;   // not under a dragged row

  // Count only remaining (from current track onwards)
  const remaining = _snapshot.queue.slice(_snapshot.current_idx >= 0 ? _snapshot.current_idx : 0);
  const totalSec = remaining.reduce((s, t) => s + (t.duration || 0), 0);
  const totalMin = Math.round(totalSec / 60);
  const metaEl = document.getElementById('qp-meta');
  if (metaEl) metaEl.textContent = remaining.length
    ? `${tr('{0} TRACKS · {1} MIN', remaining.length, totalMin)}`
    : '';

  const npEl = document.getElementById('qp-now-playing');
  const nuEl = document.getElementById('qp-next-up');
  if (!npEl || !nuEl) return;

  const cur = _snapshot.current_idx >= 0 ? _snapshot.queue[_snapshot.current_idx] : null;

  // Now playing
  if (cur) {
    npEl.innerHTML = `
      <div class="qp-section-label">${tr('NOW PLAYING')}</div>
      <div class="qp-now-item">
        ${cur.cover_url
          ? `<img src="${escHtml(cur.cover_url)}" class="qp-cover" alt="">`
          : `<div class="qp-cover qp-cover-ph">♪</div>`}
        <div class="qp-info">
          <div class="qp-track-title">${escHtml(cur.title || '')}</div>
          <div class="qp-track-artist">${escHtml(cur.artist || '')}</div>
        </div>
        <span class="qp-duration">${cur.duration ? _fmtDur(cur.duration) : ''}</span>
      </div>`;
  } else {
    npEl.innerHTML = '';
  }

  const afterCur = _snapshot.queue.map((s, i) => ({...s, _realIdx: i})).slice(_snapshot.current_idx + 1);
  const userQ   = afterCur.filter(s => s._qsrc === 'user');
  const nextUp  = afterCur.filter(s => s._qsrc !== 'user');

  function _trackItem(song) {
    const ri = song._realIdx;
    const group = song._qsrc === 'user' ? 'user' : 'next';
    return `<div class="qp-track-item" data-ri="${ri}" data-group="${group}" onclick="playerQueueJumpTo(${ri})">
      <span class="qp-handle" title="${tr('Drag to reorder')}" onclick="event.stopPropagation()" onpointerdown="_qpDragStart(event)">⠿</span>
      ${song.cover_url
        ? `<img src="${escHtml(song.cover_url)}" class="qp-cover" alt="">`
        : `<div class="qp-cover qp-cover-ph">♪</div>`}
      <div class="qp-info">
        <div class="qp-track-title">${escHtml(song.title || '')}</div>
        <div class="qp-track-artist">${escHtml(song.artist || '')}${_addedByHtml(song)}</div>
      </div>
      <span class="qp-duration">${song.duration ? _fmtDur(song.duration) : ''}</span>
      <button class="qp-remove" onclick="event.stopPropagation();playerQueueRemove(${ri});_renderQueuePopover()" title="${tr('Remove')}">×</button>
    </div>`;
  }

  let html = '';
  if (!cur && !userQ.length && !nextUp.length) {
    html = `<div class="qp-empty">${tr('Queue is empty — click ▶︎ or + on a track')}</div>`;
  }
  if (userQ.length) {
    html += `<div class="qp-next-header">
      <span class="qp-section-label" style="padding:0">QUEUE</span>
    </div>` + userQ.map(_trackItem).join('');
  }
  if (nextUp.length) {
    html += `<div class="qp-next-header" style="margin-top:${userQ.length ? 8 : 0}px">
      <span class="qp-section-label" style="padding:0">${tr('NEXT UP')}</span>
    </div>` + nextUp.map(_trackItem).join('');
  }
  nuEl.innerHTML = html;
}

function _fmtDur(sec) {
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

function _renderDrawerEmpty() {
  const resultsEl = document.getElementById('drawer-results');
  if (!resultsEl) return;
  resultsEl.innerHTML = `<div class="disc-msg" style="padding:24px 4px">
    ${tr('Search for an artist or a track above.')}<br>
    <span class="storage-dim">${tr('Downloads are under the Downloads button.')}</span></div>`;
}

function playerQueueJumpTo(idx) {
  const song = _snapshot.queue[idx];
  if (song) playerPlay(song);
}

// Drag a queued track by its handle to a new place. The server moves it, so
// every device (phones, speakers, other browsers) gets the new order.
let _qpDrag = null;
function _qpDragStart(event) {
  if (event.button > 0) return;
  const row = event.target.closest('.qp-track-item');
  if (!row) return;
  event.preventDefault();
  event.stopPropagation();
  const rows = [...row.parentElement.querySelectorAll(`.qp-track-item[data-group="${row.dataset.group}"]`)];
  _qpDrag = {row, rows, from: rows.indexOf(row), to: rows.indexOf(row), y0: event.clientY,
             h: row.getBoundingClientRect().height || 1};
  row.classList.add('qp-dragging');
  document.addEventListener('pointermove', _qpDragMove);
  document.addEventListener('pointerup', _qpDragEnd);
  document.addEventListener('pointercancel', _qpDragEnd);
}
function _qpDragMove(e) {
  const d = _qpDrag;
  if (!d) return;
  e.preventDefault();
  const dy = e.clientY - d.y0;
  d.to = Math.max(0, Math.min(d.rows.length - 1, d.from + Math.round(dy / d.h)));
  d.rows.forEach((r, i) => {
    if (r === d.row) { r.style.transform = `translateY(${dy}px)`; return; }
    let by = 0;
    if (i > d.from && i <= d.to) by = -d.h;
    else if (i >= d.to && i < d.from) by = d.h;
    r.style.transform = by ? `translateY(${by}px)` : '';
  });
}
function _qpDragEnd() {
  const d = _qpDrag;
  _qpDrag = null;
  document.removeEventListener('pointermove', _qpDragMove);
  document.removeEventListener('pointerup', _qpDragEnd);
  document.removeEventListener('pointercancel', _qpDragEnd);
  if (!d) return;
  d.rows.forEach(r => { r.style.transform = ''; });
  d.row.classList.remove('qp-dragging');
  if (d.to === d.from) return;
  const from = +d.row.dataset.ri, to = +d.rows[d.to].dataset.ri;
  const q = _snapshot.queue;
  _sendPlayerCommand('reorder', {from_idx: from, to_idx: to, track_id: q[from]?.id});
  q.splice(to, 0, q.splice(from, 1)[0]);   // at once; the snapshot confirms it
  _renderQueuePopover();
}

function playerQueueRemove(idx) {
  // With the track's id: in a jam someone else may have moved the queue since.
  _sendPlayerCommand('remove', {idx, track_id: _snapshot.queue[idx]?.id});
}

// Who put a track in the queue — only said while several people share it.
function _addedByHtml(song) {
  const together = _room !== 'me' || (_jam.guests || []).some(g => g.status === 'joined');
  return together && song._added_by && song._qsrc !== 'radio' ? ` ${tr('· added by {0}', escHtml(song._added_by))}` : '';
}

function _drawerDownload(tabId, idx) {
  const tab = _drawerTabs.find(t => t.id === tabId);
  const r = tab?.results[idx];
  if (!r) return;

  const _LOSSLESS = new Set(['flac', 'wav', 'aiff', 'ape', 'alac']);
  const selectedFmt = (r.format || '').toLowerCase();
  const isLossless = _LOSSLESS.has(selectedFmt);

  const _titleTokens = s => new Set((s || '').toLowerCase().match(/\w+/g) || []);
  const _titleSim = (a, b) => {
    const ta = _titleTokens(a), tb = _titleTokens(b);
    const inter = [...ta].filter(t => tb.has(t)).length;
    const union = new Set([...ta, ...tb]).size;
    return union ? inter / union : 0;
  };
  // Extract last path component from soulseek URL, strip ext + track number + separators
  const _filenameTitle = url => {
    const raw = (url || '').replace(/\\/g, '/');
    const fname = raw.split('/').pop().replace(/\.[^.]+$/, '');
    return fname.replace(/^\d+[\s.\-]+/, '').replace(/[_\-]+/g, ' ').trim();
  };

  // Candidates must be the same song. Use filename-based title (not inferred/query title)
  // for similarity — avoids the case where _infer_artist_title falls back to query_track
  // for all unparseable filenames, making every result look identical (Jaccard = 1.0).
  // Sort: lossless first (user's preferred quality), then lossy as last resort.
  // Never leave candidates empty just because no other lossless source exists.
  const candidates = (tab.results || [])
    .filter((c, i) => {
      if (i === idx || c.source !== 'soulseek' || !c.download_url) return false;
      const fileTitle = _filenameTitle(c.download_url);
      if (_titleSim(r.title, fileTitle) < 0.3) return false;
      if (isLossless) return _LOSSLESS.has((c.format || '').toLowerCase());
      return true;
    })
    .map(c => ({download_url: c.download_url, file_size_bytes: c.file_size_bytes}));
  downloadTrack({
    source: r.source, title: r.title, artist: r.artist, album: r.album,
    download_url: r.download_url, source_id: r.source_id,
    year: r.year, genre: r.genre, format: r.format,
    bitrate_kbps: r.bitrate_kbps, duration_seconds: r.duration_seconds,
    file_size_bytes: r.file_size_bytes,
    cover_url: r.cover_url,
    candidates,
  });
}

// ── Spectral quality badge (real audio-content check, not container bitrate) ──

function _qualityBadgeInfo(verdict, cutoffHz) {
  if (!verdict || verdict.startsWith('OK')) return null;
  const khz = cutoffHz ? `${(cutoffHz / 1000).toFixed(1)}kHz` : 'unknown';
  // Icon-only — the volume slider used to visibly shrink when a text label
  // like "⚠ borderline" appeared next to it. Full explanation lives in the
  // hover tooltip instead (data-tooltip, see the [data-tooltip] CSS rule).
  if (verdict.startsWith('BORDERLINE')) {
    return {
      cls: 'quality-borderline', label: 'i',
      title: `${tr('Frequencies end around {0} — probably from a high-bitrate lossy source (256–320 kbps). Sounds fine for most listening.', khz)}`,
    };
  }
  if (verdict.startsWith('SUSPICIOUS')) {
    return {
      cls: 'quality-suspicious', label: 'i',
      title: `${tr('Frequencies end around {0} — this lossless file was probably made from a lossy source.', khz)}`,
    };
  }
  if (verdict.startsWith('CORRUPTED')) {
    return {
      cls: 'quality-low', label: 'i',
      title: tr('The audio stops decoding partway through — you may want to re-download it.'),
    };
  }
  // LOW-QUALITY and anything else unrecognized
  return {
    cls: 'quality-low', label: 'i',
    title: `${tr('Frequencies end around {0} — lower quality than the format suggests.', khz)}`,
  };
}

// ── Shared track card ─────────────────────────────────────────────────────────

function trackCardHtml(track, {
  rowId       = null,
  rowOnclick  = null,
  extraBtns   = [],
  badge       = null,
  menuId      = null,
  showPreview = false,
} = {}) {
  const artist = track.artist || '';
  const title  = track.title  || track.name || '';
  const album  = track.album  || '';
  const menuJ  = escAttr(JSON.stringify({
    artist, title, album, id: menuId, cover: track.cover_url || '',
    artists: (track.artists || []).map(a => a.name),
  }));
  if (badge === null) {
    const q = _qualityBadgeInfo(track.quality_verdict, track.quality_cutoff_hz);
    if (q) badge = `<span class="quality-badge-icon ${q.cls}" data-tooltip="${escAttr(q.title)}" tabindex="0">${escHtml(q.label)}</span>`;
  }
  const cover  = track.cover_url
    ? `<img src="${escHtml(track.cover_url)}" class="track-card-cover" alt="" loading="lazy">`
    : `<div class="track-card-cover track-card-ph">♪</div>`;
  const albumHtml = track.album ? _albumLinkSpan(artist, track.album) : '';
  const restMeta = [
    track.year ? String(track.year) : null,
    track.duration ? formatDuration(track.duration) : null,
  ].filter(Boolean).join(' · ');
  const addedBy = track.added_by ? ` · <span class="track-added-by" title="Downloaded by ${escAttr(track.added_by)}">+${escHtml(track.added_by)}</span>` : '';
  const idAttr      = (rowId ? ` id="${escHtml(rowId)}"` : '') + (menuId ? ` data-tid="${menuId}"` : '');
  const offlineMark = menuId && _offlineIds.has(Number(menuId))
    ? '<span class="offline-badge" title="' + tr('Saved on this device — plays without a connection') + '">⤓</span> ' : '';
  const onclickAttr = rowOnclick ? ` onclick="${rowOnclick}"` : '';
  const extraHtml   = extraBtns.map(b =>
    `<button class="btn btn-ghost btn-sm${b.danger ? ' track-danger-btn' : ''}${b.cls ? ' ' + b.cls : ''}" onclick="event.stopPropagation();${b.onclick}">${escHtml(b.label)}</button>`
  ).join('');
  // Only for rows with a real beets id (menuId) — drawer/raw search results
  // (no menuId) aren't downloaded yet, so there's nothing to like.
  const heartHtml = menuId ? `
    <button class="btn btn-icon track-heart-btn" data-track-id="${menuId}"
            onclick="event.stopPropagation();toggleLikedTrack(${menuId},this)" title="${tr('Like')}">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 1 0-7.8 7.8l1 1.1L12 21l7.8-7.5 1-1.1a5.5 5.5 0 0 0 0-7.8z"/>
      </svg>
    </button>` : '';
  return `
    <div class="track-card"${idAttr}${onclickAttr} oncontextmenu="showTrackMenu(${menuJ},event)">
      ${cover}
      <div class="track-card-body">
        <div class="track-card-title">${offlineMark}${escHtml(title)}</div>
        <div class="track-card-meta">${renderTrackArtistLinks(track)}${albumHtml ? ' · ' + albumHtml : ''}${restMeta ? ' · ' + escHtml(restMeta) : ''}${addedBy}</div>
        ${badge ? `<div class="track-card-badge">${badge}</div>` : ''}
      </div>
      <div class="track-card-actions">
        ${heartHtml}
        ${showPreview ? previewBtnHtml(artist, title, album) : ''}
        ${extraHtml}
        <button class="btn btn-icon track-menu-btn" onclick="showTrackMenu(${menuJ},event)" title="${tr('More')}">⋯</button>
      </div>
    </div>`;
}

// ── Track context menu ────────────────────────────────────────────────────────

let _menuActions = [];

function showTrackMenu(params, event) {
  event.preventDefault();
  event.stopPropagation();
  closeTrackMenu();
  const artist = params.artist || '';
  const title  = params.title  || '';
  const album  = params.album  || '';
  const cover  = params.cover  || '';

  const id = params.id || null;
  // Prefer the real per-collaborator names (params.artists, from
  // metadata/postprocess.py's fingerprint resolution) when present — exact,
  // no guessing. Otherwise fall back to a regex split of the flat "artist"
  // string (same separators as renderArtistLinks, but skipping its async
  // MB verification here — a context menu opens synchronously on click, and
  // an occasional wrong split just sends to a Discover page that finds
  // nothing, easily retried, not worth the extra latency to avoid).
  const artistNames = (params.artists && params.artists.length > 1)
    ? params.artists
    : _splitArtistNames(artist);
  const goToArtistItems = artistNames.length > 1
    ? artistNames.map(name => ({ label: `${tr('Go to artist: {0}', name)}`, fn: () => navigateToDiscover('artist', name) }))
    : artist ? [{ label: tr('Go to artist'), fn: () => navigateToDiscover('artist', artist) }] : [];
  _menuActions = [
    id     ? { label: tr('Play next'),     fn: () => playerPlayNextById(id) } : null,
    id     ? { label: tr('Add to queue'),  fn: () => playerEnqueueById(id) } : null,
    id     ? { label: tr('Save offline'),  fn: () => saveTracksOffline([id]) } : null,
    id     ? { sep: true } : null,
    { label: tr('Search everywhere'), fn: () => drawerSearch({artist, title, sources: null}) },
    { label: tr('Search Soulseek'),   fn: () => drawerSearch({artist, title, sources: ['soulseek']}) },
    { label: tr('Search YouTube'),    fn: () => drawerSearch({artist, title, sources: ['youtube']}) },
    { sep: true },
    ...goToArtistItems,
    album  ? { label: tr('Go to album'),   fn: () => navigateToDiscover('album', artist, album) } : null,
    title  ? { label: tr('Similar tracks'),fn: () => navigateToDiscover('similar', artist, title, id) } : null,
    { sep: true },
    id     ? { label: tr('Add to playlist'), fn: () => addToPlaylistPromptById(id) } : null,
    { sep: true },
    id     ? { label: tr('Track info'), fn: () => openTrackInfoModal(id) } : null,
    id     ? { label: tr('Delete track'), fn: () => deleteTrack(id, title), danger: true } : null,
  ].filter(Boolean);

  const menu = document.createElement('div');
  menu.id = 'track-menu';
  menu.className = 'track-menu';
  const headerHtml = (title || artist) ? `
    <div class="track-menu-header">
      ${cover ? `<img src="${escHtml(cover)}" class="track-menu-header-cover" alt="">`
              : `<div class="track-menu-header-cover track-card-ph">♪</div>`}
      <div class="track-menu-header-meta">
        <div class="track-menu-header-title">${escHtml(title || tr('Unknown'))}</div>
        <div class="track-menu-header-artist">${escHtml(artist)}</div>
      </div>
    </div>` : '';
  menu.innerHTML = headerHtml + _menuActions.map((item, i) =>
    item.sep
      ? `<div class="track-menu-sep"></div>`
      : `<div class="track-menu-item${item.danger ? ' track-menu-danger' : ''}" onclick="_menuActions[${i}].fn();closeTrackMenu()">${escHtml(item.label)}</div>`
  ).join('');

  // Right-click (contextmenu) has no meaningful "anchor element" — the whole
  // row is the target, not a small button — so it opens at the cursor
  // instead of a button's bounding rect. Same vertical flip-up-if-no-room
  // logic either way, plus horizontal clamping (a right-click near either
  // screen edge — e.g. the mini player's track name, hard against the left
  // edge — used to push the menu off-screen since it only ever anchored via
  // `right`, which grows unboundedly as the click point nears the left edge).
  let anchorLeft, anchorTop, anchorBottom;
  if (event.type === 'contextmenu') {
    anchorLeft   = event.clientX;
    anchorTop    = event.clientY;
    anchorBottom = event.clientY;
  } else {
    const rect = event.currentTarget.getBoundingClientRect();
    anchorLeft   = rect.right; // menu's right edge lines up with the button, like before
    anchorTop    = rect.top;
    anchorBottom = rect.bottom;
  }
  menu.style.visibility = 'hidden';
  document.body.appendChild(menu);
  const menuW = menu.offsetWidth;
  const menuH = menu.offsetHeight;

  const left = event.type === 'contextmenu' ? anchorLeft : anchorLeft - menuW;
  menu.style.left = `${Math.max(8, Math.min(left, window.innerWidth - menuW - 8))}px`;

  // Always whole on screen: below the click if it fits, else above, else
  // as low as it can go; taller than the window, it scrolls.
  const room = window.innerHeight - 16;
  if (menuH > room) { menu.style.maxHeight = `${room}px`; menu.style.overflowY = 'auto'; }
  const h = Math.min(menuH, room);
  let top = anchorBottom + 4;
  if (top + h > window.innerHeight - 8) top = anchorTop - h - 4;
  top = Math.max(8, Math.min(top, window.innerHeight - h - 8));
  menu.style.top = `${top}px`;
  menu.style.visibility = '';
  setTimeout(() => document.addEventListener('click', closeTrackMenu, {once: true}), 50);
}

function closeTrackMenu() {
  document.getElementById('track-menu')?.remove();
}

// Reachable from every track's "⋯" menu (library, albums, artists, liked,
// playlists themselves) since all of them render via trackCardHtml with a
// real beets_id — unlike search.js's addToPlaylistPrompt(), which operates
// on not-yet-downloaded Soulseek/YouTube search results (no beets_id yet),
// so it's kept separate rather than merged into this one.
// Tappable picker rather than the old numbered `prompt()` ("1. Chill\n2. …\n
// Enter number:") — that dialog is unreadable past a handful of playlists and
// on iOS/Android it renders as a single-line text field, which made adding to
// a playlist effectively a desktop-only feature. Also folds in "New playlist"
// so a track can seed the first one without a detour to the Library tab.
let _plPickerTrackId = null;

async function addToPlaylistPromptById(beetsId) {
  _plPickerTrackId = beetsId;
  closePlaylistPicker();
  let playlists = [];
  try {
    const r = await fetch('/api/library/playlists');
    playlists = await r.json();
  } catch {
    showToast(tr('Could not load playlists'), 'error');
    return;
  }
  const rows = playlists.map(p => `
    <button class="pl-picker-item" onclick="_plPickerAdd(${escAttr(JSON.stringify(p.id))}, ${escAttr(JSON.stringify(p.name || ''))})">
      <span class="pl-picker-name">${escHtml(p.name)}</span>
      <span class="playlist-count">${p.songCount || 0}</span>
    </button>`).join('');
  const modal = document.createElement('div');
  modal.id = 'playlist-picker';
  modal.className = 'pl-picker-modal';
  modal.onclick = e => { if (e.target === modal) closePlaylistPicker(); };
  modal.innerHTML = `
    <div class="pl-picker-box">
      <div class="pl-picker-handle"><div class="qp-drag"></div></div>
      <div class="pl-picker-header">
        <span class="pl-picker-title">${tr('Add to playlist')}</span>
        <button class="btn-icon" onclick="closePlaylistPicker()">×</button>
      </div>
      <div class="pl-picker-list">
        ${rows || '<div class="lib-pl-empty">' + tr('No playlists yet') + '</div>'}
      </div>
      <button class="pl-picker-item pl-picker-new" onclick="_plPickerCreate()">${tr('＋ New playlist…')}</button>
    </div>`;
  document.body.appendChild(modal);
}

function closePlaylistPicker() {
  document.getElementById('playlist-picker')?.remove();
}

async function _plPickerAdd(playlistId, playlistName) {
  const beetsId = _plPickerTrackId;
  closePlaylistPicker();
  if (beetsId == null) return;
  try {
    const r = await fetch(`/api/library/playlists/${encodeURIComponent(playlistId)}/tracks`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({song_ids: [beetsId]}),
    });
    const res = await r.json();
    showToast(res.success ? `${tr('Added to {0}', playlistName)}` : tr('Failed to add'), res.success ? 'success' : 'error');
    // Keep the Library tab's sidebar counts honest when it's the page we're on.
    if (res.success && typeof loadPlaylists === 'function') loadPlaylists();
  } catch {
    showToast(tr('Network error'), 'error');
  }
}

async function _plPickerCreate() {
  const name = prompt(tr('New playlist name:'));
  if (!name?.trim()) return;
  try {
    const r = await fetch('/api/library/playlists', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name.trim()}),
    });
    if (!r.ok) { showToast(tr('Failed to create'), 'error'); return; }
    const created = await r.json();
    await _plPickerAdd(created.id, created.name);
  } catch { showToast(tr('Network error'), 'error'); }
}

// Small floating "which source?" menu — same 3 choices as the track menu's
// search section (Search everywhere / Soulseek / YouTube), reused wherever
// a lone download action needs to ask which source first (currently:
// Discover's per-item "↓ Download" buttons).
function showSourceMenu(event, {artist = '', title = '', album = ''} = {}) {
  event.stopPropagation();
  closeTrackMenu();
  const actions = [
    { label: tr('Search everywhere'), fn: () => drawerSearch({artist, title, album, sources: null}) },
    { label: tr('Search Soulseek'),   fn: () => drawerSearch({artist, title, album, sources: ['soulseek']}) },
    { label: tr('Search YouTube'),    fn: () => drawerSearch({artist, title, album, sources: ['youtube']}) },
  ];
  _menuActions = actions;

  const menu = document.createElement('div');
  menu.id = 'track-menu';
  menu.className = 'track-menu';
  menu.innerHTML = actions.map((item, i) =>
    `<div class="track-menu-item" onclick="_menuActions[${i}].fn();closeTrackMenu()">${escHtml(item.label)}</div>`
  ).join('');

  const rect = event.currentTarget.getBoundingClientRect();
  menu.style.visibility = 'hidden';
  menu.style.right = `${window.innerWidth - rect.right}px`;
  document.body.appendChild(menu);
  const room = window.innerHeight - 16;
  if (menu.offsetHeight > room) { menu.style.maxHeight = `${room}px`; menu.style.overflowY = 'auto'; }
  const h = Math.min(menu.offsetHeight, room);
  let top = rect.bottom + 4;
  if (top + h > window.innerHeight - 8) top = rect.top - h - 4;
  menu.style.top = `${Math.max(8, Math.min(top, window.innerHeight - h - 8))}px`;
  menu.style.visibility = '';
  setTimeout(() => document.addEventListener('click', closeTrackMenu, {once: true}), 50);
}

// ── Track info modal ──────────────────────────────────────────────────────────
// File/quality metadata for one track — distinct from Discover's Last.fm-style
// "track info" (bio/similar/top-tracks), which stays reachable via "Go to
// artist" etc. Closes via the × button or Escape (registered in the global
// keydown handler below).

async function openTrackInfoModal(id) {
  const modal = document.getElementById('track-info-modal');
  const body  = document.getElementById('track-info-body');
  if (!modal || !body) return;
  modal.classList.remove('hidden');
  body.innerHTML = '<div class="spinner"></div>';
  try {
    const t = await fetch(`/api/beets/song/${id}`).then(r => r.json());
    body.innerHTML = _trackInfoHtml(t);
  } catch {
    body.innerHTML = '<div class="disc-msg">' + tr('Failed to load track info') + '</div>';
  }
}

function closeTrackInfoModal() {
  document.getElementById('track-info-modal')?.classList.add('hidden');
}

function _trackInfoHtml(t) {
  const tags = [];
  if ((t.bitdepth || 0) >= 24 || (t.samplerate || 0) >= 96000) tags.push('HI-RES');
  if (['FLAC', 'ALAC', 'WAV', 'AIFF'].includes((t.format || '').toUpperCase())) tags.push('LOSSLESS');

  const field = (label, value) => `
    <div class="ti-field">
      <div class="ti-field-label">${escHtml(label)}</div>
      <div class="ti-field-value">${value != null && value !== '' ? escHtml(String(value)) : '—'}</div>
    </div>`;

  const fileSizeMb = t.filesize ? `${(t.filesize / 1_048_576).toFixed(1)} MB` : null;

  return `
    <div class="ti-header">
      ${t.cover_url ? `<img class="ti-cover" src="${escHtml(t.cover_url)}" alt="">` : '<div class="ti-cover track-card-ph">♪</div>'}
      <div class="ti-meta">
        <div class="ti-title">${escHtml(t.title || tr('Unknown'))}</div>
        <div class="ti-artist">${escHtml(t.artist || '')}${t.album ? ' — ' + escHtml(t.album) : ''}</div>
        <div class="ti-tags">${tags.map(tag => `<span class="ti-tag-chip">${tag}</span>`).join('')}</div>
      </div>
    </div>

    <div class="ti-section-title">${tr('Tags')}</div>
    <div class="ti-grid">
      ${field(tr('Title'), t.title)}
      ${field(tr('Artist'), t.artist)}
      ${field(tr('Album'), t.album)}
      ${field(tr('Album artist'), t.albumartist)}
      ${field(tr('Track no.'), t.track ? `${t.track}` : null)}
      ${field(tr('Year'), t.year)}
      ${field(tr('Genre'), t.genre)}
      ${field(tr('Composer'), t.composer)}
    </div>

    <div class="ti-section-title">${tr('Quality &amp; File')}</div>
    <div class="ti-grid">
      ${field(tr('Format'), t.format)}
      ${field(tr('Bitrate'), t.bitRate ? `${t.bitRate} kbps` : null)}
      ${field(tr('Sample rate'), t.samplerate ? `${(t.samplerate / 1000).toFixed(1)} kHz` : null)}
      ${field(tr('Bit depth'), t.bitdepth ? `${t.bitdepth}-bit` : null)}
      ${field(tr('Channels'), t.channels)}
      ${field(tr('Duration'), t.duration ? formatDuration(t.duration) : null)}
      ${field(tr('File size'), fileSizeMb)}
      ${field(tr('Quality check'), t.quality_verdict || 'OK')}
      ${field(tr('Soulseek peer'), t.soulseek_peer)}
    </div>

    <div class="ti-actions">
      <button class="btn btn-primary" onclick="playerPlayById(${t.id});closeTrackInfoModal()">${tr('▶︎ Play now')}</button>
      <button class="btn btn-ghost" onclick="playerEnqueueById(${t.id});closeTrackInfoModal()">${tr('+ Add to queue')}</button>
    </div>`;
}

function _cleanArtistName(raw) {
  return (raw || '')
    .split(/\s*[•\/,]\s*/)[0]      // "A • B" or "A, B" → take first
    .replace(/^\d+[\.\-]\s*/, '')  // "15. Artist" or "15 - Artist" → strip number
    .replace(/\s+feat\.?.+$/i, '') // "Artist feat. X" → strip featuring
    .trim();
}

function goToArtistPage(artist) {
  navigateToDiscover('artist', _cleanArtistName(artist));
}

// Navigation to Discover page (or in-place if already there)
// Opening an artist/album/track from the full-screen player, a queue or the
// devices sheet must close those first — otherwise they stay on top of the page
// that was just opened and it looks like nothing happened.
function _dismissOverlays() {
  closePlayerSheet();
  closeQueuePopover?.();
  closeDevicesPopover?.();
  closeDownloadsPopover?.();
  closeTrackMenu?.();
}

function navigateToDiscover(type, ...args) {
  _dismissOverlays();
  // recommendations.js is loaded on every page (base.html), so `typeof
  // discoverShowArtist === 'function'` is always true and can't tell us
  // whether we're actually looking at the Discover page — #view-home only
  // exists in recommendations.html, so its presence is the real signal.
  const home = document.getElementById('view-home');
  if (home && !home.closest('.spa-page[hidden]')) {
    // We're on Discover, show in-place
    if (type === 'artist')  discoverShowArtist(args[0]);
    if (type === 'album')   discoverShowAlbum(args[0], args[1]);
    if (type === 'track')   discoverShowTrack(args[0], args[1]);
    if (type === 'similar') discoverShowSimilar(args[0], args[1], args[2]);
    if (type === 'search')  discoverShowSearch(args[0], args[1] || null);
    return;
  }
  // Not on Discover — SPA-navigate there (same smooth transition regular
  // nav-link clicks use) with query params initDiscover() reads on load.
  const p = new URLSearchParams();
  if (type === 'artist')  p.set('artist', args[0]);
  if (type === 'similar') { p.set('similar_artist', args[0]); p.set('similar_title', args[1]||''); if (args[2]) p.set('similar_id', args[2]); }
  if (type === 'album')   { p.set('artist', args[0]); p.set('album', args[1]); }
  if (type === 'track')   { p.set('artist', args[0]); p.set('track', args[1]); }
  if (type === 'search')  { p.set('q', args[0]); if (args[1]) p.set('tab', args[1]); }
  _spaNavigate('/recommendations?' + p.toString());
}

// Aliases kept so any remaining calls work
function showArtistOverlay(name) { navigateToDiscover('artist', name); }
function closeArtistOverlay() {}
function showAlbumOverlay(artist, album) { navigateToDiscover('album', artist, album); }
function closeAlbumOverlay() {}
function openArtistInfoTab(name) { navigateToDiscover('artist', name); }
function openAlbumInfoTab(artist, album) { navigateToDiscover('album', artist, album); }
function openTrackInfoTab(artist, title) { navigateToDiscover('track', artist, title); }

// ── Drawer search input ───────────────────────────────────────────────────────

// ── Drawer search — Last.fm autocomplete ──────────────────────────────────────

let _drawerSuggestTimer = null;
let _drawerSuggestOpen = false;

function _drawerSearchInput(e) {
  const q = e.target.value.trim();
  clearTimeout(_drawerSuggestTimer);
  _closeDrawerSuggest();
  if (q.length < 2) return;
  _drawerSuggestTimer = setTimeout(() => _fetchDrawerSuggest(q), 280);
}

async function _fetchDrawerSuggest(q) {
  try {
    const r = await fetch(`/api/suggest?q=${encodeURIComponent(q)}&type=all`);
    const data = await r.json();
    if (document.getElementById('drawer-search-input')?.value.trim() !== q) return;
    data.q = q;
    _showDrawerSuggest(data);
  } catch {}
}

function _showDrawerSuggest(data) {
  _closeDrawerSuggest();
  const artists = data.artists || [];
  const tracks  = data.tracks  || [];

  const box = document.createElement('div');
  box.id = 'drawer-suggest';
  box.className = 'drawer-suggest';
  // First row: the full, tabbed results page for what's typed (same as Enter).
  box.innerHTML = `<div class="ds-item ds-all" onclick="_drawerSearchEnter()">
    <span class="ds-icon">⌕</span>${tr('All results for “{0}”', escHtml(data.q || ''))}<span class="ds-meta">${tr('Enter')}</span></div>`;

  if (artists.length) {
    box.innerHTML += `<div class="ds-group">${tr('Artists')}</div>` +
      artists.slice(0, 4).map(a => `
        <div class="ds-item" onclick="_drawerPickArtist(${escAttr(JSON.stringify(a.name))})">
          <span class="ds-icon">🎤</span>${escHtml(a.name)}
          ${a.fans ? `<span class="ds-meta">${tr('{0} fans', Number(a.fans).toLocaleString())}</span>` : ''}
        </div>`).join('');
  }
  if (tracks.length) {
    box.innerHTML += `<div class="ds-group">${tr('Tracks')}</div>` +
      tracks.slice(0, 4).map(t => `
        <div class="ds-item" onclick="_drawerPickTrack(${escAttr(JSON.stringify({artist: t.artist, title: t.title}))})">
          <span class="ds-icon">♪</span>${escHtml(t.title)}
          <span class="ds-meta">${escHtml(t.artist || '')}</span>
        </div>`).join('');
  }

  const bar = document.querySelector('.drawer-search-bar');
  if (bar) { bar.style.position = 'relative'; bar.appendChild(box); }
  _drawerSuggestOpen = true;
}

function _closeDrawerSuggest() {
  document.getElementById('drawer-suggest')?.remove();
  _drawerSuggestOpen = false;
}

function _drawerPickArtist(name) {
  _closeDrawerSuggest();
  const inp = document.getElementById('drawer-search-input');
  if (inp) inp.value = '';
  navigateToDiscover('artist', name);
}

function _drawerPickTrack(params) {
  _closeDrawerSuggest();
  const inp = document.getElementById('drawer-search-input');
  if (inp) inp.value = '';
  navigateToDiscover('track', params.artist, params.title);
}

function _drawerSearchEnter() {
  const inp = document.getElementById('drawer-search-input');
  if (!inp) return;
  const raw = inp.value.trim();
  if (raw.length < 2) return;
  clearTimeout(_drawerSuggestTimer);
  _closeDrawerSuggest();
  const sep = raw.includes(' — ') ? ' — ' : (raw.includes(' - ') ? ' - ' : null);
  inp.value = '';
  // "Artist — Title" opens on the Tracks tab with both words as the query.
  navigateToDiscover('search', sep ? raw.split(sep).map(x => x.trim()).join(' ') : raw, sep ? 'tracks' : null);
}

function focusDrawerSearch() {
  openDrawer();
  setTimeout(() => document.getElementById('drawer-search-input')?.focus(), 60);
}

function showTrackInfoModal(artist, title) {
  openTrackInfoTab(artist, title);
}

// ── Toast ─────────────────────────────────────────────────────────────────────

function showToast(message, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  el.textContent = message;
  el.style.cssText = `
    position:fixed;bottom:80px;right:24px;z-index:9999;
    background:var(--bg3);border:1px solid var(--border);
    color:var(--text);padding:10px 16px;border-radius:8px;
    font-size:13px;box-shadow:0 4px 12px rgba(0,0,0,0.4);
    animation:fadeInUp 0.2s ease;
  `;
  if (type === 'success') el.style.borderColor = 'var(--green)';
  if (type === 'error') el.style.borderColor = 'var(--red)';
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 3000);
}

// ── Shared renderers ──────────────────────────────────────────────────────────

function escHtml(str) {
  return String(str || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function escAttr(s) {
  return String(s || '').replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}

function renderStars(rating) {
  const filled = '★'.repeat(rating);
  const empty  = '☆'.repeat(5 - rating);
  return `<span class="quality-stars" title="${rating}/5 stars">${filled}${empty}</span>`;
}

function qualityLabel(item) {
  if (!item.format) return '';
  const fmt = item.format.toUpperCase();
  if (fmt === 'FLAC') {
    if (item.sample_rate_hz >= 96000) return `FLAC ${item.bit_depth || 24}bit/${Math.round(item.sample_rate_hz/1000)}kHz`;
    return 'FLAC 16bit/44.1kHz';
  }
  if (fmt === 'MP3') return item.bitrate_kbps ? `MP3 ${item.bitrate_kbps}kbps` : 'MP3';
  return fmt + (item.bitrate_kbps ? ` ${item.bitrate_kbps}kbps` : '');
}

function formatSize(bytes) {
  if (!bytes) return '';
  return (bytes / 1048576).toFixed(1) + ' MB';
}

function formatDuration(seconds) {
  if (!seconds) return '';
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

// ── SPA navigation ────────────────────────────────────────────────────────────

// The main tabs stay alive once opened: their page is only hidden when another
// tab is shown, so coming back finds it exactly as it was left — same Discover
// view, Library tab, filters, loaded lists and scroll position — with nothing
// re-fetched. Pending loads keep rendering into the hidden page. Other pages
// (peer browse, …) are fetched fresh each time and dropped when
// left.
const _SPA_KEEP = ['/recommendations', '/library', '/peers'];
// Kept only as the exact page, not its sub-pages: /peers/<user> is a different
// page per peer and must load fresh — keyed by prefix it was answered by the
// kept peers list, so opening a peer just showed the list again.
const _SPA_KEEP_EXACT = new Set(['/peers']);

function _spaKey(path) {
  return _SPA_KEEP.find(k => path === k || (!_SPA_KEEP_EXACT.has(k) && path.startsWith(k + '/'))) || null;
}

function _spaCurrentPage() {
  return document.querySelector('main.content > .spa-page:not([hidden])');
}

// Inner scrollers (e.g. .discover-content) lose their position while the page is
// display:none, so remember each one along with the window's.
function _spaSaveScroll(page) {
  page._spaScroll = {
    y: window.scrollY,
    inner: [...page.querySelectorAll('*')].filter(el => el.scrollTop > 0).map(el => [el, el.scrollTop]),
  };
}

function _spaRestoreScroll(page) {
  const s = page._spaScroll;
  const apply = () => {
    window.scrollTo(0, s ? s.y : 0);
    s?.inner.forEach(([el, top]) => { if (page.contains(el)) el.scrollTop = top; });
  };
  apply();
  requestAnimationFrame(apply);
}

function _spaShowPage(page, path, title, bodyClass) {
  const cur = _spaCurrentPage();
  if (cur && cur !== page) {
    if (cur.dataset.spaKey) { _spaSaveScroll(cur); cur.hidden = true; }
    else cur.remove();
  }
  page.hidden = false;
  page._spaTitle = title;
  page._spaBodyClass = bodyClass;
  document.body.className = bodyClass;
  document.title = title;
  document.querySelectorAll('.nav-link').forEach(l => {
    const lPath = l.getAttribute('href');
    l.classList.toggle('active', !!lPath && (path === lPath || path.startsWith(lPath + '/')));
  });
}

let _spaNavSeq = 0;

async function _spaNavigate(url, pushState = true) {
  _dismissOverlays();
  const seq = ++_spaNavSeq;
  const u = new URL(url, location.origin);
  const path = u.pathname;
  const key = _spaKey(path);
  const main = document.querySelector('main.content');
  const cached = key && main?.querySelector(`:scope > .spa-page[data-spa-key="${key}"]`);

  if (cached) {
    const cur = _spaCurrentPage();
    const same = cur === cached;
    _spaShowPage(cached, path, cached._spaTitle || document.title, cached._spaBodyClass ?? document.body.className);
    if (pushState) history.pushState({spa: url}, '', url);
    // Opened from elsewhere with a target (an artist, an album, a search) — show
    // it on top of the kept Discover history. Going back (popstate) just shows
    // the page as it was.
    if (key === '/recommendations' && pushState && u.search && typeof discoverApplyParams === 'function') {
      discoverApplyParams(u.searchParams);
    } else if (!same) {
      _spaRestoreScroll(cached);
    }
    return;
  }

  try {
    const html = await fetch(url, {headers: {'X-SPA': '1'}}).then(r => r.text());
    // Another tab was picked while this one was loading — that one wins.
    if (seq !== _spaNavSeq) return;
    const doc = new DOMParser().parseFromString(html, 'text/html');

    // The page HTML always comes fresh from the server, but this tab keeps the
    // scripts it loaded at the start. A phone app left open across an update then
    // shows new buttons wired to functions that don't exist yet ("nothing
    // happens"). When the server's script version differs from ours, do a full
    // load instead of swapping the page in.
    const _ver = d => d.querySelector('script[src*="/static/app.js"]')?.getAttribute('src') || '';
    if (_ver(document) && _ver(doc) && _ver(document) !== _ver(doc)) { location.href = url; return; }

    const newMain = doc.querySelector('main.content');
    if (!newMain || !main) { location.href = url; return; }

    const page = document.createElement('div');
    page.className = 'spa-page';
    if (key) page.dataset.spaKey = key;
    page.innerHTML = newMain.innerHTML;
    page.hidden = true;
    main.appendChild(page);
    _spaShowPage(page, path, doc.title, doc.body.className);
    window.scrollTo(0, 0);
    if (pushState) history.pushState({spa: url}, '', url);

    // Re-execute inline scripts so page-specific JS initialises correctly
    page.querySelectorAll('script:not([src])').forEach(old => {
      const s = document.createElement('script');
      s.textContent = old.textContent;
      document.body.appendChild(s);
      s.remove();
    });

    _spaInit(path);
  } catch {
    location.href = url;
  }
}

// The page the server rendered goes into its own .spa-page wrapper like any
// page opened later, so it can be kept too.
function _spaWrapInitialPage() {
  const main = document.querySelector('main.content');
  if (!main || main.querySelector(':scope > .spa-page')) return;
  const page = document.createElement('div');
  page.className = 'spa-page';
  const key = _spaKey(location.pathname);
  if (key) page.dataset.spaKey = key;
  page._spaTitle = document.title;
  page._spaBodyClass = document.body.className;
  while (main.firstChild) page.appendChild(main.firstChild);
  main.appendChild(page);
  if (!history.state?.spa) history.replaceState({spa: location.pathname + location.search}, '', location.href);
}

function _spaInit(path) {
  if (path.startsWith('/library')) {
    if (typeof loadAllTracks === 'function') loadAllTracks();
    if (typeof loadPlaylists === 'function') loadPlaylists();
    if (typeof loadSharingStatus === 'function') loadSharingStatus();
  }
  if (path.startsWith('/recommendations')) {
    if (typeof initDiscover === 'function') initDiscover();
  }
}

function _spaWireLinks() {} // kept for compat; global interceptor below handles everything

window.addEventListener('popstate', e => {
  if (e.state?.spa) _spaNavigate(e.state.spa, false);
});

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  _initAudio();
  _refreshSidebarStats();
  _byIds('player-shuffle-btn', 'sheet-shuffle-btn')
    .forEach(b => b.classList.toggle('active', _playerShuffle));
  _startPlayerStream();
  loadFullQueue();
  _startQueuePoll();
  // Restore drawer open state (skip on mobile — full-screen overlay is jarring on load)
  try { if (!_isMobileLayout() && sessionStorage.getItem('drawer_open') === '1') openDrawer(); } catch {}
  _restoreDrawerTabs();
  _spaWrapInitialPage();
  _spaWireLinks();
  _startDeviceHeartbeat();

  // Global SPA interceptor — handle all internal links without page reload
  document.addEventListener('click', e => {
    const a = e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (a.target && a.target !== '_self') return;
    if (a.hasAttribute('download')) return;
    const href = a.getAttribute('href');
    if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:')) return;
    try {
      const url = new URL(href, location.origin);
      if (url.origin !== location.origin) return;
      e.preventDefault();
      _spaNavigate(url.pathname + url.search);
    } catch {}
  });

  _initSheetDrag(document.getElementById('player-sheet-handle'), document.getElementById('player-sheet-inner'), closePlayerSheet);
  _initSheetDrag(document.getElementById('devices-popover-handle'), document.getElementById('devices-popover'), closeDevicesPopover);
  _initSheetDrag(document.getElementById('queue-popover-handle'), document.getElementById('queue-popover'), closeQueuePopover);
  _initSheetDrag(document.getElementById('downloads-popover-handle'), document.getElementById('downloads-popover'), closeDownloadsPopover);

  // Cmd/Ctrl+K → open drawer & focus search
  document.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
      e.preventDefault();
      focusDrawerSearch();
    }
    if (e.key === 'Escape') {
      closeArtistOverlay();
      closeTrackMenu();
      closeDevicesPopover();
      closeQueuePopover();
      closeDownloadsPopover();
      closeTrackInfoModal();
      closePlaylistPicker();
      if (typeof closePlayerSheet === 'function') closePlayerSheet();
    }
  });
});

// ── Device management ─────────────────────────────────────────────────────────
// Devices are a thin presence registry now — "who's connected, who can I cast
// to." Playback state itself is NOT stored per-device anymore; it all lives
// in the shared PlayerState (see _startPlayerStream above).

let _deviceId = null;
let _deviceNameCache = null;
let _deviceHeartbeatTimer = null;
let _deviceIsActive = false;
let _devicesPopoverOpen = false;
let _knownDevices = [];
let _sharedSpeakers = [];
// Jam on someone's own player (accounts.jam_* / /api/jam*). Updated from every
// heartbeat: {guests, invites, joined}.
let _jam = {guests: [], invites: [], joined: null, guests_can_pick: true};
let _jamUsers = [];            // who can be invited (fetched when the popover opens)
let _jamPickerOpen = false;
let _jamSeen = false;         // who's in is known: from now on a new guest is news
const _jamAnswered = new Set(); // host ids answered here, until the server agrees

// The id of this browser/app installation (stable; lives in localStorage).
function _getDeviceBase() {
  let base = localStorage.getItem('groove_device_id_base');
  if (!base) {
    base = 'dev-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
    localStorage.setItem('groove_device_id_base', base);
  }
  return base;
}

function _isInstalledApp() {
  return window.navigator.standalone === true ||
         (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
}

function _getDeviceId() {
  if (_deviceId) return _deviceId;
  const base = _getDeviceBase();
  let id;
  if (_isInstalledApp()) {
    // The installed app is one instance. Its id must survive being closed and
    // reopened: sessionStorage does not (it is wiped when the app is killed), so a
    // restart used to produce a NEW device while the server still had the old one
    // as the speaker — "playing on another device" and a manual "Play here".
    id = base;
  } else {
    // Browser tabs: one id per tab (a reload keeps it), so two tabs stay distinct.
    id = sessionStorage.getItem('groove_device_id');
    if (!id) {
      id = `${base}-${Math.random().toString(36).slice(2, 6)}`;
      sessionStorage.setItem('groove_device_id', id);
    }
  }
  _deviceId = id;
  return id;
}

// What kind of device this is. iOS in "desktop" mode (and every iPad) reports a
// Macintosh user agent, which is why an iPhone showed up as "Mac Safari"; a Mac that
// has a touch screen does not exist, so touch points give it away.
function _deviceKind() {
  const ua = navigator.userAgent;
  const touch = (navigator.maxTouchPoints || 0) > 1;
  if (/iPhone/.test(ua)) return 'iPhone';
  if (/iPad/.test(ua)) return 'iPad';
  if (/Macintosh/.test(ua) && touch) return Math.min(screen.width, screen.height) < 500 ? 'iPhone' : 'iPad';
  if (/Android/.test(ua)) return 'Android';
  if (/Mac/.test(ua)) return 'Mac';
  if (/Windows/.test(ua)) return 'Windows';
  return 'Linux';
}

function _getDeviceName() {
  if (_deviceNameCache) return _deviceNameCache;
  let name = localStorage.getItem('groove_device_name');
  if (!name) {
    const ua = navigator.userAgent;
    const kind = _deviceKind();
    const app = _isInstalledApp() ? ' app' : '';
    const br = _isInstalledApp() ? '' : (/Chrome|CriOS/.test(ua) ? ' Chrome' : /Firefox|FxiOS/.test(ua) ? ' Firefox' : /Safari/.test(ua) ? ' Safari' : '');
    name = kind + (app || br);
  }
  _deviceNameCache = name;
  return name;
}

// Details shown next to the device in the Devices list (all of it is what a web page
// is allowed to know — iOS does not expose battery level or the mobile network).
function _deviceInfo() {
  const ua = navigator.userAgent;
  const osMatch = ua.match(/(?:iPhone|CPU) OS (\d+)[_.](\d+)/) || ua.match(/Version\/(\d+)\.(\d+)/);
  const kind = _deviceKind();
  const ios = /iPhone|iPad/.test(kind);
  return {
    kind,
    os: osMatch ? `${ios ? 'iOS' : 'OS'} ${osMatch[1]}.${osMatch[2]}` : '',
    mode: _isInstalledApp() ? tr('installed app') : 'browser',
    build: document.querySelector('script[src*="/static/app.js"]')?.getAttribute('src')?.split('?v=')[1] || '',
    screen: `${screen.width}×${screen.height}`,
    online: navigator.onLine,
    offline_saved: _offlineIds.size,
    buffered: 0,
  };
}

async function _deviceHeartbeat() {
  const audio = _audio();
  try {
    const body = { device_id: _getDeviceId(), device_base: _getDeviceBase(), device_name: _getDeviceName(), device_info: _deviceInfo() };
    // Only while genuinely playing — nothing should be drifting while
    // paused, so there's no reason to report/trust a position then, and
    // mobile browsers (iOS Safari especially) can reset a backgrounded
    // <audio>'s currentTime to 0 while paused; reporting that faithfully
    // corrupted the server's remembered pause position to 0, so pressing
    // Play again restarted the track from the beginning instead of resuming.
    if (_deviceIsActive && audio && !audio.paused) body.position_sec = Math.round(audio.currentTime);
    const resp = await fetch('/api/player/heartbeat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    }).then(r => r.json());
    if (resp.peer_count !== undefined) {
      document.getElementById('devices-dot')?.classList.toggle('hidden', resp.peer_count <= 1);
    }
    if (resp.jam) _onJamState(resp.jam);
  } catch {}
  try {
    _knownDevices = await fetch('/api/player/devices').then(r => r.json());
    _sharedSpeakers = await _fetchSpeakers();
    await _fetchPendingSpeakers();
    if (_devicesPopoverOpen) _renderDevicesPopover();
  } catch {}
}

// The speakers this player may use; in a jam also the host's.
async function _fetchSpeakers() {
  const room = _room.startsWith('u:') ? _room : 'me';
  const list = await fetch('/api/player/shared?room=' + encodeURIComponent(room)).then(r => r.json());
  return Array.isArray(list) ? list : [];
}

function _startDeviceHeartbeat() {
  clearInterval(_deviceHeartbeatTimer);
  _deviceHeartbeat();
  _deviceHeartbeatTimer = setInterval(_deviceHeartbeat, 8000);
}

// Position is otherwise only reported every 8s — on a reload/tab-close that
// gap means the server's belief about position can be stale by nearly that
// long. sendBeacon fires reliably even as the page is torn down (a normal
// fetch can get cancelled mid-flight), so this shrinks the gap to ~zero.
window.addEventListener('pagehide', () => {
  if (!_deviceIsActive) return;
  const audio = _audio();
  if (!audio) return;
  // Only report a position the element really has. A paused or never-started
  // element reads 0 (iOS doesn't load anything until play), and sending that
  // erased the saved place every time the app was opened and closed again without
  // playing — the next Play then began at the start of the track.
  if (audio.paused || audio.readyState < 2 || !(audio.currentTime > 0)) return;
  const body = JSON.stringify({
    device_id: _getDeviceId(),
    device_name: _getDeviceName(),
    device_base: _getDeviceBase(),
    position_sec: Math.round(audio.currentTime),
  });
  navigator.sendBeacon?.('/api/player/heartbeat', new Blob([body], {type: 'application/json'}));
});

async function _refreshDevicesPopover() {
  try {
    _knownDevices = await fetch('/api/player/devices').then(r => r.json());
    _sharedSpeakers = await _fetchSpeakers();
    await _fetchPendingSpeakers();
    const j = await fetch('/api/jam').then(r => r.json());
    _jamUsers = j.users || [];
    _onJamState(j, false);
  } catch {}
  _renderDevicesPopover();
}

async function toggleDevicesPopover() {
  _devicesPopoverOpen ? closeDevicesPopover() : openDevicesPopover();
}

async function openDevicesPopover() {
  _devicesPopoverOpen = true;
  const pop = document.getElementById('devices-popover');
  pop?.classList.remove('hidden');
  await _refreshDevicesPopover();
  setTimeout(() => document.addEventListener('click', _devOutsideClick), 0);
}

function closeDevicesPopover() {
  _devicesPopoverOpen = false;
  _askSpeaker = null;
  document.getElementById('devices-popover')?.classList.add('hidden');
  document.removeEventListener('click', _devOutsideClick);
}

function _devOutsideClick(e) {
  const pop = document.getElementById('devices-popover');
  const btn = document.getElementById('player-devices-btn');
  if (pop && !pop.contains(e.target) && !btn?.contains(e.target)) {
    closeDevicesPopover();
  }
}

// Speakers (e.g. the Pi). Like Spotify Connect: "Play here" sends THIS
// player's queue to the speaker, and it shows up among your devices while it
// plays for you (player/speakers.py). Pressing "Play here" on the phone takes
// the music back; the speaker returns to idle by itself.
const _SPEAKER_ICON = `<svg class="dp-device-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a10 10 0 0 1 0 14"/></svg>`;
let _pendingSpeakers = [];

async function _fetchPendingSpeakers() {
  try { _pendingSpeakers = await fetch('/api/speakers/pending').then(r => r.json()); }
  catch { _pendingSpeakers = []; }
  if (_pendingSpeakers.length) document.getElementById('devices-dot')?.classList.remove('hidden');
}

function _sharedSpeakersHtml() {
  // A speaker already playing for this player is listed with the devices above.
  // (In a jam those are this person's own devices, not the host's: list them all.)
  const inJam = _room.startsWith('u:');
  const list = _sharedSpeakers.filter(sp => inJam || !_knownDevices.some(d => d.shared_id === sp.id));
  const pending = _pendingSpeakers.map(p => `
    <div class="dp-item dp-pending">
      <div class="dp-item-info">
        <div class="dp-name">${_SPEAKER_ICON}${escHtml(p.name)}</div>
        <div class="dp-track">${tr('New speaker wants to connect · code {0}', escHtml(p.code))}</div>
      </div>
      <button class="btn btn-sm btn-primary dp-transfer-btn" onclick="speakerAnswer(${escAttr(JSON.stringify(p.code))}, true)">${tr('Add')}</button>
      <button class="jam-x" title="${tr('Dismiss')}" onclick="speakerAnswer(${escAttr(JSON.stringify(p.code))}, false)">×</button>
    </div>`).join('');
  if (!list.length && !pending) return '';
  return `<div class="dp-section">${tr('Speakers')}</div>` + pending + list.map(sp => {
    const id = escAttr(JSON.stringify(sp.id));
    // Someone else is listening there: say so, and let the person choose.
    if (sp.busy_with && sp.online && _askSpeaker === sp.id) {
      const who = escHtml(sp.busy_with);
      return `<div class="dp-item" style="flex-wrap:wrap;gap:8px" onclick="event.stopPropagation()">
        <div class="dp-item-info" style="flex-basis:100%">
          <div class="dp-name">${_SPEAKER_ICON}${escHtml(sp.name)}</div>
          <div class="dp-track" style="white-space:normal"><strong>${who}</strong> ${tr('is listening here. Join their jam and share the queue, or stop their music and play yours?')}</div>
        </div>
        <button class="btn btn-sm btn-primary" onclick="jamJoinSpeaker(${id})">${tr('Join {0}\'s jam', who)}</button>
        <button class="btn btn-sm btn-ghost" onclick="speakerPlayHere(${id}, true)">${tr('Play mine')}</button>
        <button class="jam-x" title="${tr('Cancel')}" onclick="_askSpeaker=null;_renderDevicesPopover()">×</button>
      </div>`;
    }
    const busy = inJam && sp.here ? tr('Playing this jam') : sp.playing_for
      ? `${tr('Playing for {0}{1}', escHtml(sp.playing_for), sp.current_track ? ` · ${escHtml(sp.current_track.title || '')}` : '')}`
      : (sp.online ? tr('Ready') : tr('Offline'));
    return `<div class="dp-item">
      <div class="dp-item-info">
        <div class="dp-name">${_SPEAKER_ICON}${escHtml(sp.name)}</div>
        <div class="dp-track dp-idle">${busy}</div>
      </div>
      ${sp.online && !(inJam && sp.here)
        ? `<button class="btn btn-sm btn-primary dp-transfer-btn" onclick="event.stopPropagation();speakerPlayHere(${id})">${tr('Play here')}</button>`
        : ''}
    </div>`;
  }).join('');
}

let _askSpeaker = null;   // speaker id whose "someone is listening" choice is open

async function jamJoinSpeaker(speakerId) {
  _askSpeaker = null;
  const data = await _jamPost('/api/jam/join', {speaker_id: speakerId});
  if (data?.joined?.room) switchRoom(data.joined.room);
  else _refreshDevicesPopover();
}

async function speakerPlayHere(speakerId, take = false) {
  const known = _sharedSpeakers.find(x => x.id === speakerId);
  if (!take && known?.busy_with) { _askSpeaker = speakerId; _renderDevicesPopover(); return; }
  _askSpeaker = null;
  try {
    const r = await fetch(`/api/player/speakers/${encodeURIComponent(speakerId)}/play`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({room: _room, take}),
    });
    const res = await r.json();
    // Someone started listening there since the list was loaded.
    if (r.status === 423) { _askSpeaker = speakerId; await _refreshDevicesPopover(); return; }
    if (!r.ok) { showToast(res.error || tr('Could not reach the speaker'), 'error'); return; }
    // This device stops making sound: the speaker plays from now on.
    _deviceIsActive = false;
    _audio()?.pause();
    const sp = _sharedSpeakers.find(x => x.id === speakerId);
    showToast(`${tr('Playing on {0}', sp ? sp.name : tr('the speaker'))}`, 'success');
  } catch { showToast(tr('Could not reach the speaker'), 'error'); }
  closeDevicesPopover();
  _deviceHeartbeat();
}

async function speakerAnswer(code, approve) {
  try {
    const r = await fetch(`/api/speakers/pending/${encodeURIComponent(code)}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({approve}),
    });
    const res = await r.json();
    if (!r.ok) showToast(res.error || tr('Failed'), 'error');
    else if (approve) showToast(`${tr('{0} added — it connects in a few seconds', res.speaker?.name || tr('Speaker'))}`, 'success');
  } catch { showToast(tr('Failed'), 'error'); }
  await _refreshDevicesPopover();
}

function _renderDevicesPopover() {
  const el = document.getElementById('devices-list');
  if (!el) return;
  const myId = _getDeviceId();

  // In a jam the queue belongs to the speaker, so "play on one of my devices"
  // makes no sense here — only the way back and the speaker list are shown.
  if (_room.startsWith('u:')) {
    const host = _jam.joined?.room === _room ? _jam.joined.host_name : 'someone';
    el.innerHTML = `<div class="dp-jam-banner">
        <span>${tr('In')} <strong>${escHtml(host)}</strong>${tr('\'s jam')}</span>
        <button onclick="jamLeave()">${tr('Leave')}</button>
      </div>
      <div class="dp-empty">${tr('You\'re controlling {0}\'s queue — add tracks, skip, pause.', escHtml(host))}</div>`
      + (_jam.joined?.can_pick === false
        ? `<div class="jam-hint">${tr('{0} chooses where it plays.', escHtml(host))}</div>` : _sharedSpeakersHtml());
    return;
  }
  if (_room !== 'me') {
    const sp = _sharedSpeakers.find(x => x.room === _room);
    el.innerHTML = `<div class="dp-jam-banner">
        <span>${tr('Controlling')} <strong>${escHtml(sp ? sp.name : tr('shared speaker'))}</strong></span>
        <button onclick="switchRoom('me')">${tr('Back to my player')}</button>
      </div>` + _sharedSpeakersHtml();
    return;
  }

  if (!_knownDevices.length) {
    el.innerHTML = '<div class="dp-empty">' + tr('No devices connected') + '</div>' + _sharedSpeakersHtml() + _jamHostHtml();
    return;
  }
  // Deduplicate by name when same name appears multiple times (add short ID suffix)
  const nameCounts = {};
  _knownDevices.forEach(d => { nameCounts[d.device_name] = (nameCounts[d.device_name] || 0) + 1; });

  el.innerHTML = _knownDevices.map(dev => {
    const isMe = dev.device_id === myId;
    const isCastClient = dev.is_cast_client;
    const isActive = dev.is_active;
    const suffix = nameCounts[dev.device_name] > 1 && !isCastClient ? ` <span class="dp-this">#${dev.device_id.slice(-4)}</span>` : '';
    const meLabel = isMe ? ` <span class="dp-this">(this)</span>` : '';
    const deviceIcon = isCastClient
      ? `<svg class="dp-device-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a10 10 0 0 1 0 14"/></svg>`
      : `<svg class="dp-device-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8m-4-4v4"/></svg>`;
    const inf = dev.info || {};
    const details = [inf.kind, inf.os, inf.mode, inf.online === false ? 'offline' : '',
                     inf.offline_saved ? `${inf.offline_saved} saved` : '',
                     dev.age_sec > 20 ? `${tr('seen {0}s ago', Math.round(dev.age_sec))}` : ''].filter(Boolean).join(' · ');
    const detailsLine = details ? `<div class="dp-track dp-idle">${escHtml(details)}</div>` : '';
    const trackLine = (isActive && _snapshot.current_track
      ? `<div class="dp-track">${escHtml(_snapshot.current_track.title || '')} · ${escHtml(_snapshot.current_track.artist || '')}</div>`
      : `<div class="dp-track dp-idle">${tr('Idle')}</div>`) + detailsLine;
    const action = isActive
      ? `<span class="dp-playing-label">${tr('Playing')}</span>`
      : `<button class="btn btn-sm btn-primary dp-transfer-btn"
           onclick="transferPlayback('${escHtml(dev.device_id)}')">${tr('Play here')}</button>`;
    return `<div class="dp-item ${isActive ? 'dp-active' : ''}">
      <div class="dp-item-info">
        <div class="dp-name">${deviceIcon}${escHtml(dev.device_name)}${meLabel}${suffix}</div>
        ${trackLine}
      </div>
      ${action}
    </div>`;
  }).join('') + _sharedSpeakersHtml() + _jamHostHtml();
}

// ── Jam on your own player ───────────────────────────────────────────────────
// Kept to one small section in the devices popover: who's in your jam (with
// a × each) and one "Invite" button that opens the list of people. The person
// invited gets a Join / Decline card wherever they are in the app.

function _jamHostHtml() {
  // In someone's jam from another device (or after reopening the app): the way
  // back in, instead of inviting people to a second jam.
  if (_jam.joined) {
    const who = escHtml(_jam.joined.host_name);
    return `<div class="dp-section jam-section">${tr('Jam')}</div>
      <div class="dp-item"><div class="dp-item-info"><div class="dp-name">${tr('You\'re in {0}\'s jam', who)}</div></div>
        <button class="btn btn-sm btn-primary" onclick="switchRoom(${escAttr(JSON.stringify(_jam.joined.room))})">${tr('Open')}</button>
        <button class="jam-x" title="${tr('Leave the jam')}" onclick="event.stopPropagation();jamLeave().then(_renderDevicesPopover)">×</button>
      </div>`;
  }
  const guests = _jam.guests || [];
  const inJam = new Set(guests.map(g => g.id));
  const invitable = _jamUsers.filter(u => !inJam.has(u.id));
  if (!guests.length && !invitable.length) return '';
  const rows = guests.map(g => `
    <div class="dp-item jam-guest">
      <div class="dp-item-info">
        <div class="dp-name">${escHtml(g.username)}</div>
        <div class="dp-track dp-idle">${g.status === 'joined' ? tr('In your jam') : tr('Invited — waiting…')}</div>
      </div>
      <button class="jam-x" title="${g.status === 'joined' ? tr('Remove from jam') : tr('Cancel invite')}"
        onclick="jamRemove(${g.id})">×</button>
    </div>`).join('');
  const picker = _jamPickerOpen && invitable.length ? `
    <div class="jam-picker">
      ${invitable.map(u => `
        <div class="jam-picker-row">
          <span>${escHtml(u.username)}</span>
          <button class="btn btn-sm btn-primary" onclick="jamInvite(${u.id})">${tr('Invite')}</button>
        </div>`).join('')}
    </div>` : '';
  const inviteBtn = invitable.length ? `
    <button class="jam-invite-btn" onclick="event.stopPropagation();_jamPickerOpen=!_jamPickerOpen;_renderDevicesPopover()">
      ${_jamPickerOpen ? tr('Close') : (guests.length ? tr('+ Invite another person') : tr('+ Invite someone to a jam'))}
    </button>` : '';
  const endBtn = guests.length
    ? `<button class="jam-end-btn" onclick="event.stopPropagation();jamEnd()">${tr('End jam')}</button>` : '';
  // Leaving without stopping the music: only a speaker can go on without you.
  const onSpeaker = _knownDevices.some(d => d.is_active && d.is_cast_client);
  const handOver = onSpeaker ? guests.filter(g => g.status === 'joined').map(g => `
    <button class="jam-invite-btn" onclick="event.stopPropagation();jamHandOver(${g.id})">${tr('Leave, {0} keeps it playing', escHtml(g.username))}</button>`).join('') : '';
  return `<div class="dp-section jam-section">${tr('Jam{0}{1}', guests.some(g => g.status === 'joined') ? tr(' · listening together') : '', endBtn)}</div>
    ${guests.length ? '' : '<div class="jam-hint">Let someone add tracks to what you\'re playing.</div>'}
    ${rows}${guests.length ? `<label class="jam-hint" style="display:flex;gap:8px;align-items:center;cursor:pointer" onclick="event.stopPropagation()">
      <input type="checkbox" ${_jam.guests_can_pick ? 'checked' : ''} onchange="jamGuestsCanPick(this.checked)">
      ${tr('Guests can choose the speaker')}</label>` : ''}${handOver}${inviteBtn}${picker}`;
}

async function jamGuestsCanPick(allowed) {
  await _jamPost('/api/jam/settings', {guests_can_pick: allowed});
  _renderDevicesPopover();
}

async function _jamPost(url, body) {
  try {
    const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const data = await r.json();
    if (!r.ok) { showToast(data.error || tr('Something went wrong'), 'error'); return null; }
    _onJamState(data, false);
    return data;
  } catch { showToast(tr('Network error'), 'error'); return null; }
}

async function jamInvite(userId) {
  const u = _jamUsers.find(x => x.id === userId);
  _jamPickerOpen = false;
  if (await _jamPost('/api/jam/invite', {user_id: userId})) {
    showToast(`${tr('Invited {0} — they\'ll get a prompt to join', u ? u.username : '')}`, 'success');
  }
  _renderDevicesPopover();
}

async function jamEnd() {
  if (await _jamPost('/api/jam/end', {})) showToast(tr('Jam ended'), 'info');
  _jamPickerOpen = false;
  _renderDevicesPopover();
}

async function jamHandOver(userId) {
  const name = (_jam.guests || []).find(g => g.id === userId)?.username || tr('Your guest');
  if (!confirm(`${tr('Leave the jam to {0}? The speaker plays on, and this queue replaces {1}\'s own.', name, name)}`)) return;
  if (await _jamPost('/api/jam/hand_over', {user_id: userId})) showToast(`${tr('{0} has the jam now', name)}`, 'success');
  _refreshDevicesPopover();
}

async function jamRemove(userId) {
  await _jamPost('/api/jam/leave', {user_id: userId});
  _renderDevicesPopover();
}

async function jamLeave() {
  const hostId = _room.startsWith('u:') ? Number(_room.slice(2)) : _jam.joined?.host_id;
  if (hostId) await _jamPost('/api/jam/leave', {host_id: hostId});
  if (_room.startsWith('u:')) switchRoom('me');
}

async function jamAnswer(hostId, accept) {
  _jamAnswered.add(hostId);
  _renderJamInvite();
  const data = await _jamPost('/api/jam/respond', {host_id: hostId, accept});
  if (accept && data?.joined?.room) switchRoom(data.joined.room);
}

// Every heartbeat (and every jam action) lands here.
function _onJamState(jam, fromHeartbeat = true) {
  const prevGuests = new Map((_jam.guests || []).map(g => [g.id, g]));
  _jam = {guests: jam.guests || [], invites: jam.invites || [], joined: jam.joined || null,
          guests_can_pick: jam.guests_can_pick !== false};

  // As the host: say when someone accepts or declines.
  if (fromHeartbeat) {
    for (const g of _jam.guests) {
      if (_jamSeen && g.status === 'joined' && prevGuests.get(g.id)?.status !== 'joined') showToast(`${tr('{0} joined your jam', g.username)}`, 'success');
      prevGuests.delete(g.id);
    }
    for (const g of prevGuests.values()) {
      showToast(g.status === 'invited' ? `${tr('{0} declined the jam invite', g.username)}` : `${tr('{0} left your jam', g.username)}`, 'info');
    }
  }

  _jamSeen = true;

  // As a guest: the host ended it or removed you — back to your own player.
  // Or the host left it to someone: to another guest, or to you.
  if (_room.startsWith('u:') && _jam.joined?.room !== _room) {
    if (fromHeartbeat && _jam.joined) {
      switchRoom(_jam.joined.room);
      showToast(`${tr('{0} has the jam now', _jam.joined.host_name)}`, 'info');
    } else {
      switchRoom('me');
      if (fromHeartbeat) {
        fetch('/api/player/state').then(r => r.json())
          .then(s => showToast(s.status === 'playing' ? tr('The jam is yours now') : tr('The jam has ended'), 'info'))
          .catch(() => {});
      } else showToast(tr('The jam has ended'), 'info');
    }
  }

  // Forget answers the server has caught up with.
  for (const id of [..._jamAnswered]) {
    if (!_jam.invites.some(i => i.host_id === id)) _jamAnswered.delete(id);
  }
  _renderJamInvite();
  if (_devicesPopoverOpen) _renderDevicesPopover();
}

function _renderJamInvite() {
  const inv = (_jam.invites || []).find(i => !_jamAnswered.has(i.host_id));
  let el = document.getElementById('jam-invite');
  if (!inv) { el?.remove(); return; }
  if (!el) {
    el = document.createElement('div');
    el.id = 'jam-invite';
    el.className = 'jam-invite';
    document.body.appendChild(el);
  }
  if (el.dataset.host === String(inv.host_id)) return;
  el.dataset.host = String(inv.host_id);
  el.innerHTML = `
    <div class="jam-invite-icon">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
    </div>
    <div class="jam-invite-text"><strong>${escHtml(inv.host_name)}</strong> ${tr('invites you to their jam')}<small>${tr('You\'ll control their queue together')}</small></div>
    <div class="jam-invite-btns">
      <button class="btn btn-sm btn-ghost" onclick="jamAnswer(${inv.host_id}, false)">${tr('Decline')}</button>
      <button class="btn btn-sm btn-primary" onclick="jamAnswer(${inv.host_id}, true)">${tr('Join')}</button>
    </div>`;
}

// Transferring is now just one command — the SSE broadcast tells the newly
// active device to start rendering audio and the old one to stop; neither
// side needs a hand-built take_over payload anymore.
async function transferPlayback(targetDeviceId) {
  const myId = _getDeviceId();
  pbLog(`transferPlayback → ${targetDeviceId === myId ? 'this device' : targetDeviceId} (active was ${_snapshot.active_device_id})`);
  _userPaused = false;   // explicit play gesture, same as pressing play
  // Clicking "Play here" IS an explicit play gesture — the label promises
  // playback starts, so it must start even from a paused shared state. (The
  // rule that playback never resumes *by itself* still holds: that's about
  // snapshot-driven/automatic device switches, which go through
  // _reconcileActiveAudio and never call this function.)
  if (targetDeviceId === myId && _snapshot.current_track) {
    // Optimistic local apply — browsers require play() to stay close to the
    // gesture that triggered it, so this runs ahead of the server round-trip;
    // the next snapshot corrects the exact position.
    _deviceIsActive = true;
    _applyLocalTrack(_snapshot.current_track, _lastTickerPosition, true);
  }
  await _sendPlayerCommand('set_active', {target_device_id: targetDeviceId});
  // set_active is a pure ownership handover server-side, so the shared state
  // has to be told to play separately — otherwise the newly-active device
  // (this one, or a cast client we just pointed at) sits there silently.
  if (_snapshot.current_track && _snapshot.status !== 'playing') {
    await _sendPlayerCommand('resume');
  }
  closeDevicesPopover();
}

// ── Account menu ─────────────────────────────────────────────────────────────

function toggleUserMenu(e) {
  e?.stopPropagation();
  const m = document.getElementById('user-menu');
  if (!m) return;
  m.classList.toggle('hidden');
  if (!m.classList.contains('hidden')) {
    setTimeout(() => document.addEventListener('click', _userMenuOutside), 0);
  }
}
function _userMenuOutside(e) {
  const m = document.getElementById('user-menu');
  if (m && !m.contains(e.target)) { m.classList.add('hidden'); document.removeEventListener('click', _userMenuOutside); }
}
// Removes the music saved on THIS device for offline playback (the ⤓ tracks),
// freeing its storage. The library on the server is untouched, and so are the
// page/cover caches (those have "Clear cache & reload").
async function clearDownloadedMusic() {
  document.getElementById('user-menu')?.classList.add('hidden');
  const st = await offlineStatus();
  if (st === null) { showToast(tr('Offline storage isn’t available on this device'), 'error'); return; }
  if (!st.count) { showToast(tr('No downloaded music on this device'), 'info'); return; }
  if (!confirm(`Remove ${st.count} downloaded track${st.count === 1 ? '' : 's'} (${_fmtBytes(st.bytes)}) from this device?\n\nThey stay in your library and can be downloaded again.`)) return;
  await offlineClearAll();
  _savedIds.clear();
  showToast(`${tr('Removed {0} tracks, freed {1}', st.count, _fmtBytes(st.bytes))}`, 'success');
  // A "Saved only" list and the ⤓ marks must reflect it straight away.
  if (typeof _renderAllTracks === 'function') _renderAllTracks();
  if (!document.getElementById('storage-modal')?.classList.contains('hidden')) renderStorage();
}

function openPlaybackLog() {
  document.getElementById('user-menu')?.classList.add('hidden');
  const pre = document.getElementById('pblog-text');
  const ver = document.querySelector('script[src*="/static/app.js"]')?.getAttribute('src')?.split('?v=')[1] || '?';
  pre.textContent = `build ${ver} · ${_isInstalledApp() ? tr('installed app') : 'browser'} · id ${_getDeviceId()}\n` +
                    (_pbLog.length ? _pbLog.slice(-150).join('\n') : '(empty)');
  document.getElementById('pblog-modal')?.classList.remove('hidden');
  pre.scrollTop = pre.scrollHeight;
}
function openAbout() {
  document.getElementById('user-menu')?.classList.add('hidden');
  document.getElementById('about-modal')?.classList.remove('hidden');
}
// Hidden artists (artist_blocks.py): this person's own, and for the admin
// the ones blocked for everyone. Each can be brought back from here.
function closeArtistBlocks() { document.getElementById('blocks-modal')?.classList.add('hidden'); }
async function openArtistBlocks() {
  document.getElementById('user-menu')?.classList.add('hidden');
  document.getElementById('blocks-modal')?.classList.remove('hidden');
  const body = document.getElementById('blocks-body');
  body.innerHTML = '<div class="spinner"></div>';
  let d;
  try { d = await (await fetch('/api/artists/hidden')).json(); }
  catch { body.innerHTML = '<div class="storage-note">' + escHtml(tr('Failed')) + '</div>'; return; }
  const section = (title, names, note, action, url, key) => {
    const rows = names.length ? names.map(n =>
      `<div class="blocks-row" style="display:flex;align-items:center;gap:10px;padding:6px 0;border-bottom:1px solid var(--border)">
         <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escHtml(n)}</span>
         <button class="btn btn-ghost btn-sm" data-name="${escHtml(n)}" data-url="${url}" data-key="${key}">${escHtml(action)}</button>
       </div>`).join('') : `<div class="storage-note">${escHtml(tr('Nothing yet.'))}</div>`;
    return `<h3 class="storage-h">${escHtml(title)}</h3>${rows}<div class="storage-note" style="margin:8px 0 16px">${escHtml(note)}</div>`;
  };
  body.innerHTML = section(tr('Hidden artists'), d.hidden || [],
      tr('Hidden artists are left out of your library, search, Discover, moods and radio. Only for you.'),
      tr('Show this artist again'), '/api/artists/hide', 'hidden')
    + (d.admin && (d.blocked || []).length ? section(tr('Blocked for everyone'), d.blocked,
      tr('Blocked artists are never downloaded, shown or played, for anyone.'),
      tr('Unblock'), '/api/artists/block', 'blocked') : '');
  body.querySelectorAll('button[data-name]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    const r = await fetch(b.dataset.url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify({name: b.dataset.name, [b.dataset.key]: false})});
    if (r.ok) openArtistBlocks(); else { b.disabled = false; showToast(tr('Failed'), 'error'); }
  });
}
function closeAbout() { document.getElementById('about-modal')?.classList.add('hidden'); }
function closePlaybackLog() { document.getElementById('pblog-modal')?.classList.add('hidden'); }
async function copyPlaybackLog() {
  const text = _pbLog.slice(-150).join('\n');
  try { await navigator.clipboard.writeText(text); showToast(tr('Copied'), 'success'); }
  catch { showToast(tr('Select the text and copy it by hand'), 'info'); }
}
function clearPlaybackLog() {
  _pbLog = []; try { localStorage.removeItem(_PBLOG_KEY); } catch {}
  document.getElementById('pblog-text').textContent = '(empty)';
}

// One tap to get a clean, current copy of the app: empties the page / cover /
// library-list caches, asks the service worker to update itself, and reloads.
// Music saved for offline playback is NOT touched (that has its own button in
// Storage & offline).
async function clearCacheAndReload() {
  document.getElementById('user-menu')?.classList.add('hidden');
  showToast(tr('Clearing cache…'), 'info');
  try { await _swRequest({type: 'CLEAR_CACHE', which: 'all'}, 10000); } catch {}
  try {
    const regs = await navigator.serviceWorker?.getRegistrations?.() || [];
    await Promise.all(regs.map(r => r.update().catch(() => {})));
  } catch {}
  location.reload();
}

async function signOut() {
  // Cached pages and listings belong to this account — don't leave them for the next person on this browser.
  await _swRequest({type: 'CLEAR_CACHE', which: 'all'});
  await fetch('/api/auth/logout', {method: 'POST'});
  location.href = '/login';
}
async function changePassword() {
  const current = prompt(tr('Current password:'));
  if (!current) return;
  const next = prompt(tr('New password (min 6 characters):'));
  if (!next) return;
  const r = await fetch('/api/auth/password', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({current, new: next}),
  });
  const d = await r.json().catch(() => ({}));
  showToast(r.ok ? tr('Password changed') : (d.error || tr('Failed')), r.ok ? 'success' : 'error');
  document.getElementById('user-menu')?.classList.add('hidden');
}

// ── Offline audio (service worker) ───────────────────────────────────────────
// Registration is best-effort: a service worker needs a trusted secure
// context, so on a home-lab host whose CA isn't installed on the device this
// simply won't register — everything else keeps working, only offline saving
// is unavailable. See web/static/sw.js for why playback isn't cached
// implicitly.

let _swReady = null;

function _initServiceWorker() {
  if (!('serviceWorker' in navigator)) return;
  _swReady = navigator.serviceWorker.register('/sw.js', {scope: '/'})
    .then(() => navigator.serviceWorker.ready)
    .catch(err => { console.warn('[offline] service worker unavailable:', err.message); return null; });
}

// Round-trip a request to the worker over a MessageChannel.
async function _swRequest(message, timeoutMs = 120000) {
  const reg = await (_swReady || Promise.resolve(null));
  const worker = reg?.active || navigator.serviceWorker?.controller;
  if (!worker) return null;
  return new Promise(resolve => {
    const ch = new MessageChannel();
    ch.port1.onmessage = e => resolve(e.data);
    worker.postMessage(message, [ch.port2]);
    setTimeout(() => resolve(null), timeoutMs);   // large saves take a while
  });
}

// Ids of the tracks saved on THIS device — drives the ⤓ mark on track rows and
// the "Saved only" filter in the library. Kept in step with every change below.
let _offlineIds = new Set();

function _applyOfflineStatus(st) {
  if (!st || !Array.isArray(st.ids)) return st;
  _offlineIds = new Set(st.ids.map(Number));
  markOfflineRows();
  return st;
}

// Adds/removes the ⤓ mark on rows that are already on the page.
function markOfflineRows(root = document) {
  root.querySelectorAll('.track-card[data-tid]').forEach(card => {
    const saved = _offlineIds.has(Number(card.dataset.tid));
    // At the START of the title: the end of a long title or meta line is the part that gets cut off.
    const title = card.querySelector('.track-card-title');
    const badge = title?.querySelector('.offline-badge');
    if (saved && title && !badge) {
      title.insertAdjacentHTML('afterbegin', '<span class="offline-badge" title="' + tr('Saved on this device — plays without a connection') + '">⤓</span> ');
    } else if (!saved && badge) badge.remove();
  });
}

async function _refreshOfflineIds() { return _applyOfflineStatus(await offlineStatus()); }

async function offlineStatus()            { return _swRequest({type: 'STATUS'}, 5000); }
async function offlineClearAll()          { return _applyOfflineStatus(await _swRequest({type: 'CLEAR_ALL'})); }
async function offlineRemove(beetsId)     { return _applyOfflineStatus(await _swRequest({type: 'REMOVE_TRACK', url: `/api/stream/${beetsId}`})); }
async function offlineSaveTracks(beetsIds) {
  return _applyOfflineStatus(await _swRequest({type: 'SAVE_TRACKS', urls: beetsIds.map(id => `/api/stream/${id}`)}));
}

_initServiceWorker();
_swReady?.then(() => _refreshOfflineIds());

// ── Storage & offline panel ──────────────────────────────────────────────────
// What this device keeps: saved tracks (explicit), plus the disposable caches
// (pages, covers, library lists). Everything can be cleared individually.

const _fmtBytes = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GB'
                     : n >= 1048576 ? Math.round(n / 1048576) + ' MB'
                     : Math.round(n / 1024) + ' KB';
const _LIMITS_MB = [1024, 2048, 5120, 10240, 20480, 51200];   // GiB steps, matching the 5 GiB default

// ── Playback buffer settings ─────────────────────────────────────────────────
// How many tracks AHEAD to fetch and how many just-played tracks BEHIND to keep, so
// a dropped connection doesn't stop the music. Not the same thing as saving music
// offline: this window follows the queue and is cleaned up automatically.
const _BUF_FWD_CHOICES  = [0, 3, 5, 8, 10];
const _BUF_BACK_CHOICES = [0, 1, 2, 3, 5];

function _bufSetting(key, choices, dflt) {
  const n = parseInt(localStorage.getItem(key), 10);
  return choices.includes(n) ? n : dflt;
}
const _bufFwd  = () => _bufSetting('groove_buf_fwd',  _BUF_FWD_CHOICES,  5);
const _bufBack = () => _bufSetting('groove_buf_back', _BUF_BACK_CHOICES, 2);

async function openStorage() {
  document.getElementById('user-menu')?.classList.add('hidden');
  document.getElementById('storage-modal')?.classList.remove('hidden');
  // Ask the browser not to evict our caches under storage pressure (iOS also
  // drops idle sites' data after ~7 days; an installed home-screen app is exempt).
  try { await navigator.storage?.persist?.(); } catch {}
  renderStorage();
}
function closeStorage() { document.getElementById('storage-modal')?.classList.add('hidden'); }

async function renderStorage() {
  const el = document.getElementById('storage-body');
  if (!el) return;
  const st = await offlineStatus();
  if (!st) {
    el.innerHTML = `<h3 class="storage-h">${tr('Storage &amp; offline')}</h3>
      <p class="storage-note">${tr('Offline storage isn\'t available here. It needs a secure (HTTPS, trusted certificate) page — add the app to the home screen from Safari over the trusted address.')}</p>`;
    return;
  }
  let est = {}, persisted = false;
  try { est = await navigator.storage.estimate(); persisted = await navigator.storage.persisted(); } catch {}
  const limitMb = Math.round(st.maxBytes / 1048576);
  const pct = Math.min(100, Math.round(st.bytes / st.maxBytes * 100));
  const bf = _bufFwd(), bb = _bufBack(), buf = st.buffer || {count: 0, bytes: 0};
  el.innerHTML = `
    <h3 class="storage-h">${tr('Storage &amp; offline')}</h3>
    <div class="storage-row"><span>${tr('Saved tracks')}</span><strong>${st.count} · ${_fmtBytes(st.bytes)}</strong></div>
    <div class="sidebar-stats-bar storage-bar"><div class="sidebar-stats-fill" style="width:${pct}%"></div></div>
    <div class="storage-row">
      <span>${tr('Limit for saved tracks')}</span>
      <select class="select-sm" onchange="setStorageLimit(this.value)">
        ${_LIMITS_MB.concat(_LIMITS_MB.includes(limitMb) ? [] : [limitMb]).sort((a, b) => a - b)
            .map(m => `<option value="${m}" ${m === limitMb ? 'selected' : ''}>${m >= 1024 ? +(m / 1024).toFixed(1) + ' GB' : m + ' MB'}</option>`).join('')}
      </select>
    </div>
    <div class="storage-note" style="margin-top:0">${tr('Full original files, never re-encoded, kept until you remove them. Save whole albums, artists, playlists and likes with the “⤓ Save offline” buttons.')}</div>
    <div class="storage-actions">
      <button class="btn btn-ghost btn-sm" ${st.count ? '' : 'disabled'} onclick="clearSavedTracks()">${tr('Remove saved tracks')}</button>
    </div>

    <div class="storage-sep"></div>
    <div class="storage-h2">${tr('Playback buffer')}</div>
    <div class="storage-note" style="margin:0 0 6px">${tr('Keeps a few tracks around the one playing, so a dropped connection doesn\'t stop the music. It is cleaned up automatically as the queue moves on, and is separate from saved music.')}</div>
    <div class="storage-row">
      <span>${tr('Tracks ahead')}</span>
      <select class="select-sm" onchange="setBufFwd(this.value)">
        ${_BUF_FWD_CHOICES.map(n => `<option value="${n}" ${n === bf ? 'selected' : ''}>${n || tr('Off')}</option>`).join('')}
      </select>
    </div>
    <div class="storage-row">
      <span>${tr('Keep after playing')}</span>
      <select class="select-sm" onchange="setBufBack(this.value)">
        ${_BUF_BACK_CHOICES.map(n => `<option value="${n}" ${n === bb ? 'selected' : ''}>${n || tr('None')}</option>`).join('')}
      </select>
    </div>
    <div class="storage-row"><span>${tr('Buffered now')}</span><span>${tr('{0} tracks · {1}', buf.count, _fmtBytes(buf.bytes))}</span>
      <button class="btn btn-ghost btn-sm" ${buf.count ? '' : 'disabled'} onclick="clearBuffer()">${tr('Clear')}</button></div>

    <div class="storage-sep"></div>
    <div class="storage-row"><span>${tr('Cover art')}</span><span>${st.covers} images</span>
      <button class="btn btn-ghost btn-sm" onclick="clearAppCache('covers')">${tr('Clear')}</button></div>
    <div class="storage-row"><span>${tr('Pages &amp; app files')}</span><span>${st.pages} items</span>
      <button class="btn btn-ghost btn-sm" onclick="clearAppCache('pages')">${tr('Clear')}</button></div>
    <div class="storage-row"><span>${tr('Library lists')}</span><span>${st.data} items</span>
      <button class="btn btn-ghost btn-sm" onclick="clearAppCache('data')">${tr('Clear')}</button></div>
    <div class="storage-actions">
      <button class="btn btn-ghost btn-sm" onclick="clearAppCache('all')">${tr('Clear all caches')}</button>
    </div>

    <div class="storage-note">
      ${tr('This site uses {0} of {1} allowed · protected from eviction: {2}', est.usage ? _fmtBytes(est.usage) : '—', est.quota ? _fmtBytes(est.quota) : '—', persisted ? 'yes' : 'no')}
    </div>
    ${st.items.length ? `<div class="storage-sep"></div><div class="storage-h2">${tr('Saved tracks')}</div>
      <div id="storage-saved" class="storage-saved">${tr('Loading…')}</div>` : ''}`;
  if (st.items.length) _renderSavedList(st.items);
}

async function _renderSavedList(items) {
  const box = document.getElementById('storage-saved');
  if (!box) return;
  const rows = await Promise.all(items.sort((a, b) => b.savedAt - a.savedAt).slice(0, 100).map(async it => {
    let t = null;
    try { t = await fetch(`/api/beets/song/${it.id}`).then(r => r.ok ? r.json() : null); } catch {}
    const name = t ? `${escHtml(t.title || '')} <span class="storage-dim">— ${escHtml(t.artist || '')}</span>` : `${tr('Track #{0}', it.id)}`;
    return `<div class="storage-row"><span class="storage-saved-name">${name}</span>
      <span class="storage-dim">${_fmtBytes(it.size)}</span>
      <button class="btn btn-ghost btn-sm" onclick="removeSavedTrack(${it.id})">✕</button></div>`;
  }));
  box.innerHTML = rows.join('') + (items.length > 100 ? `<div class="storage-note">${tr('…and {0} more', items.length - 100)}</div>` : '');
}

async function setStorageLimit(mb) { await _swRequest({type: 'SET_LIMIT', bytes: Number(mb) * 1048576}); renderStorage(); }
async function clearAppCache(which) { await _swRequest({type: 'CLEAR_CACHE', which}); showToast(tr('Cleared'), 'success'); renderStorage(); }
async function removeSavedTrack(id) { await offlineRemove(id); _savedIds.delete(id); renderStorage(); }
async function clearSavedTracks() {
  if (!confirm(tr('Remove all tracks saved for offline playback from this device?'))) return;
  await offlineClearAll(); _savedIds.clear(); renderStorage();
}

const _savedIds = new Set();

function setBufFwd(n)  { try { localStorage.setItem('groove_buf_fwd',  String(parseInt(n, 10))); } catch {} _syncBuffer(); renderStorage(); }
function setBufBack(n) { try { localStorage.setItem('groove_buf_back', String(parseInt(n, 10))); } catch {} _syncBuffer(); renderStorage(); }
async function clearBuffer() { await _swRequest({type: 'BUFFER_CLEAR'}, 10000); renderStorage(); }

// Tell the worker which tracks surround the one playing. It fetches the missing
// "ahead" ones (nearest first) and deletes everything outside the window, so the
// buffer follows the queue and tidies up behind it. Only the device that is
// actually playing needs one. Called on every state change; debounced.
let _bufSyncTimer = null;
function _syncBuffer() {
  clearTimeout(_bufSyncTimer);
  _bufSyncTimer = setTimeout(_doSyncBuffer, 400);
}

async function _doSyncBuffer() {
  if (!_deviceIsActive) return;
  const fwd = _bufFwd(), back = _bufBack();
  if (!fwd && !back) { await _swRequest({type: 'BUFFER_CLEAR'}, 5000); return; }
  const q = _snapshot.queue || [], idx = _snapshot.current_idx;
  if (idx < 0 || !q[idx]) return;
  const ahead  = q.slice(idx + 1, idx + 1 + fwd).map(t => t.id).filter(Boolean);
  const behind = q.slice(Math.max(0, idx - back), idx).map(t => t.id).filter(Boolean);
  // The current track first: resuming with the phone locked can only use
  // what is already on the phone (the network request through the sleeping
  // service worker hung until the screen was unlocked) — see _cachedAudioUrl.
  await _swRequest({type: 'BUFFER_SYNC', want: [q[idx].id, ...ahead], keep: [...behind, q[idx].id, ...ahead]}, 5000);
}
window.addEventListener('online', _syncBuffer);
