// ── Lyrics view ──────────────────────────────────────────────────────────────
// Full-screen lyrics for the current track, Spotify-style: the line being sung
// is lit, sung lines dim, the view follows along, and tapping a line jumps
// there. Timing comes from the server already corrected for our file
// (lyrics/sync.py); on top of that sits a per-track nudge any listener can set
// (user_offset_ms), shared by everyone.
//
// Position source: this device's <audio> when it is the speaker, otherwise the
// last player snapshot extrapolated by wall clock (same as the progress bar).
// Runs on requestAnimationFrame only while the view is open.

let _lyr = null;              // {trackId, data}
let _lyrOpen = false;
let _lyrRaf = null;
let _lyrIdx = -2;
let _lyrWordIdx = -1;
let _lyrUserScrollUntil = 0;
let _lyrPollTimer = null;
let _lyrPollUntil = 0;
let _lyrSyncMode = false;
let _lyrOffsetSaveTimer = null;
let _lyrLoadingId = null;

// Lines light up this much early: the eye needs a moment to land on them.
const _LYR_LEAD_S = 0.25;

function _lyricsPos() {
  if (_deviceIsActive) {
    const a = _audio();
    return a ? a.currentTime : 0;
  }
  let p = _snapshot.position || 0;
  if (_snapshot.status === 'playing' && window._snapRecvAt) {
    p += (performance.now() - window._snapRecvAt) / 1000;
  }
  const dur = _snapshot.current_track?.duration || 0;
  return dur ? Math.min(p, dur) : p;
}

function _lyricsSeek(sec) {
  sec = Math.max(0, sec);
  _restorePos = null;
  if (_deviceIsActive) {
    const a = _audio();
    if (a) a.currentTime = sec;
  }
  _sendPlayerCommand('seek', {position: sec});
}

// Opened from the full-screen player, the lyrics take the cassette's place in
// it (the controls stay below); elsewhere they have a view of their own.
let _lyrHome = null;      // where #lyrics-view lives when it isn't in the player

function _lyricsInSheet(el) {
  const sheet = document.getElementById('player-sheet');
  const art = document.getElementById('sheet-art');
  if (!sheet || !art || sheet.classList.contains('hidden')) return false;
  if (!_lyrHome) _lyrHome = {parent: el.parentNode, next: el.nextSibling};
  art.after(el);
  el.classList.add('lyrics-inline');
  sheet.classList.add('sheet-lyrics');
  return true;
}

function _lyricsOutOfSheet(el) {
  document.getElementById('player-sheet')?.classList.remove('sheet-lyrics');
  if (!el.classList.contains('lyrics-inline')) return;
  el.classList.remove('lyrics-inline');
  if (_lyrHome) _lyrHome.parent.insertBefore(el, _lyrHome.next);
}

function openLyrics() {
  const el = document.getElementById('lyrics-view');
  if (!el) return;
  if (!_lyricsInSheet(el)) _lyricsOutOfSheet(el);
  el.classList.remove('hidden');
  _lyrOpen = true;
  _lyrUserScrollUntil = 0;
  _lyricsEnsureTrack(true);
  _lyricsLoop();
}

function closeLyrics() {
  const el = document.getElementById('lyrics-view');
  el?.classList.add('hidden');
  if (el) _lyricsOutOfSheet(el);
  _lyrOpen = false;
  if (_lyrRaf) cancelAnimationFrame(_lyrRaf);
  _lyrRaf = null;
  clearTimeout(_lyrPollTimer);
  _lyricsSetSyncMode(false);
}

function toggleLyrics() { _lyrOpen ? closeLyrics() : openLyrics(); }

function _lyricsEnsureTrack(force = false) {
  const t = _snapshot.current_track;
  const id = t?.id || null;
  if (!force && _lyr?.trackId === id) return;
  const title = document.getElementById('lyrics-title');
  const artist = document.getElementById('lyrics-artist');
  if (title) title.textContent = t?.title || '—';
  if (artist) artist.textContent = t?.artist || '';
  if (!force && _lyrLoadingId === id) return;
  _lyr = {trackId: id, data: null};
  _lyrIdx = -2;
  _lyrWordIdx = -1;
  _lyrUserScrollUntil = 0;
  clearTimeout(_lyrPollTimer);
  if (!id) { _lyricsRenderMessage(tr('Nothing playing')); return; }
  _lyricsRenderMessage(tr('Looking for lyrics…'), true);
  _lyrPollUntil = Date.now() + 90000;   // a Soulseek search can take a while
  _lyricsFetch(id);
}

async function _lyricsFetch(id) {
  _lyrLoadingId = id;
  let data;
  try {
    const r = await fetch(`/api/lyrics/${id}`);
    data = await r.json();
  } catch {
    data = null;
  }
  if (_lyr?.trackId !== id) return;
  _lyrLoadingId = null;
  if (!data) { _lyricsRenderMessage(tr('Could not load lyrics')); return; }
  if (data.status === 'searching' || data.refreshing) {
    if (data.status !== 'searching' && !_lyr.data) _lyricsSetData(data);
    if (Date.now() < _lyrPollUntil && _lyrOpen) {
      _lyrPollTimer = setTimeout(() => _lyricsFetch(id), 2500);
    } else if (data.status === 'searching') {
      _lyricsRenderMessage(tr('Still searching — check back in a minute'));
    }
    return;
  }
  _lyricsSetData(data);
}

function _lyricsSetData(data) {
  _lyr.data = data;
  _lyrIdx = -2;
  _lyrWordIdx = -1;
  if (data.status === 'instrumental') { _lyricsRenderMessage(tr('♪ Instrumental')); return; }
  if (!data.lines?.length) {
    _lyricsRenderMessage(tr('No lyrics found'), false, true);
    return;
  }
  _lyricsRender();
}

function _lyricsRenderMessage(msg, spinner = false, canRetry = false) {
  const body = document.getElementById('lyrics-body');
  if (!body) return;
  body.classList.remove('synced');
  body.innerHTML = `<div class="lyrics-msg">${spinner ? '<span class="lyrics-spinner"></span>' : ''}${escHtml(msg)}
    ${canRetry ? '<button class="btn btn-sm btn-ghost" onclick="lyricsRefresh()">' + tr('Search again') + '</button>' : ''}</div>`;
  _lyricsRenderFoot();
}

function _lyricsRender() {
  const body = document.getElementById('lyrics-body');
  const d = _lyr.data;
  if (!body || !d) return;
  body.classList.toggle('synced', !!d.synced);
  body.innerHTML = '<div class="lyrics-pad-top"></div>' + d.lines.map((l, i) => {
    const text = l.text || '';
    if (!d.synced) return `<div class="lyr-line plain">${text ? escHtml(text) : '&nbsp;'}</div>`;
    const inner = l.words?.length
      ? l.words.map((w, wi) => `<span class="lyr-w" data-w="${wi}">${escHtml(w.w)}</span>`).join('')
      : (text ? escHtml(text) : '<span class="lyr-note">♪</span>');
    return `<div class="lyr-line${text ? '' : ' gap'}" data-i="${i}" onclick="_lyricsLineClick(${i})">${inner}</div>`;
  }).join('') + '<div class="lyrics-pad-bottom"></div>';
  body.scrollTop = 0;
  _lyricsRenderFoot();
  _lyricsRenderOffset();
}

const _LYR_SOURCES = {local: tr('from the file'), soulseek_sibling: 'Soulseek', soulseek: 'Soulseek', lrclib: 'LRCLIB'};

function _lyricsRenderFoot() {
  const foot = document.getElementById('lyrics-foot');
  const btn = document.getElementById('lyrics-sync-btn');
  const d = _lyr?.data;
  if (btn) btn.style.display = d?.synced ? '' : 'none';
  if (!foot) return;
  if (!d || !d.lines?.length) { foot.innerHTML = ''; return; }
  const src = _LYR_SOURCES[d.source] || d.source;
  let note = '';
  if (d.synced && d.sync_status === 'approx') {
    note = tr('Timing may be a little off for this version — tap ⏱ to adjust.');
  } else if (!d.synced && d.ref_duration && d.local_duration &&
             Math.abs(d.local_duration - d.ref_duration) > 2.5) {
    const delta = Math.round(d.local_duration - d.ref_duration);
    note = `${tr('Not synced: the timed lyrics are for a version {0}s {1}.', Math.abs(delta), delta > 0 ? 'shorter' : 'longer')}`;
  } else if (!d.synced) {
    note = tr('Lyrics are not time-synced.');
  }
  foot.innerHTML = `<span>${tr('Lyrics · {0}', escHtml(src))}</span>${note ? `<span class="lyrics-note">${escHtml(note)}</span>` : ''}
    <button class="lyrics-refresh" onclick="lyricsRefresh()" title="${tr('Search again')}">${tr('Search again')}</button>`;
}

async function lyricsRefresh() {
  const id = _lyr?.trackId;
  if (!id) return;
  try { await fetch(`/api/lyrics/${id}/refresh`, {method: 'POST'}); } catch {}
  _lyrPollUntil = Date.now() + 90000;
  _lyricsRenderMessage(tr('Searching again…'), true);
  clearTimeout(_lyrPollTimer);
  _lyrPollTimer = setTimeout(() => _lyricsFetch(id), 2500);
}

// ── Follow along ─────────────────────────────────────────────────────────────

function _lyricsLoop() {
  if (!_lyrOpen) return;
  _lyricsEnsureTrack();
  _lyricsTick();
  _lyrRaf = requestAnimationFrame(_lyricsLoop);
}

function _lyricsOffsetS() { return (_lyr?.data?.user_offset_ms || 0) / 1000; }

function _lyricsTick() {
  const d = _lyr?.data;
  if (!d?.synced || !d.lines?.length) return;
  const t = _lyricsPos() - _lyricsOffsetS() + _LYR_LEAD_S;
  const lines = d.lines;
  // Lines are sorted; walk from the last index (cheap for steady playback).
  let i = Math.max(-1, Math.min(_lyrIdx, lines.length - 1));
  if (i >= 0 && lines[i].t > t) i = -1;
  while (i + 1 < lines.length && lines[i + 1].t <= t) i++;

  const body = document.getElementById('lyrics-body');
  if (i !== _lyrIdx) {
    _lyrIdx = i;
    _lyrWordIdx = -1;
    body.querySelectorAll('.lyr-line.active').forEach(el => el.classList.remove('active'));
    body.querySelectorAll('.lyr-line').forEach(el => {
      const li = +el.dataset.i;
      el.classList.toggle('past', li < i);
    });
    const cur = i >= 0 ? body.querySelector(`.lyr-line[data-i="${i}"]`) : null;
    if (cur) cur.classList.add('active');
    if (Date.now() > _lyrUserScrollUntil) _lyricsScrollTo(cur || body.querySelector('.lyr-line'));
  }
  // Per-word highlight when the LRC has it.
  const words = i >= 0 ? lines[i].words : null;
  if (words?.length) {
    let w = -1;
    while (w + 1 < words.length && words[w + 1].t <= t) w++;
    if (w !== _lyrWordIdx) {
      _lyrWordIdx = w;
      body.querySelectorAll(`.lyr-line[data-i="${i}"] .lyr-w`).forEach(el => {
        el.classList.toggle('sung', +el.dataset.w <= w);
      });
    }
  }
}

function _lyricsScrollTo(el) {
  const body = document.getElementById('lyrics-body');
  if (!el || !body) return;
  const target = el.offsetTop - body.clientHeight * 0.35 + el.offsetHeight / 2;
  body.scrollTo({top: Math.max(0, target), behavior: 'smooth'});
}

function _lyricsUserScrolled() { _lyrUserScrollUntil = Date.now() + 3500; }

function _lyricsLineClick(i) {
  const l = _lyr?.data?.lines?.[i];
  if (!l || typeof l.t !== 'number') return;
  if (_lyrSyncMode) {
    // "This is the line being sung right now" → shift everything to match.
    const off = Math.round((_lyricsPos() - l.t) * 20) * 50;   // 50 ms steps
    _lyricsSetOffset(off);
    showToast(`${tr('Lyrics {0} by {1}s', off >= 0 ? 'delayed' : 'advanced', (Math.abs(off) / 1000).toFixed(2))}`, 'success');
    return;
  }
  _lyrUserScrollUntil = 0;
  _lyricsSeek(l.t + _lyricsOffsetS());
}

// ── Timing nudge ─────────────────────────────────────────────────────────────

function toggleLyricsSync() { _lyricsSetSyncMode(!_lyrSyncMode); }

function _lyricsSetSyncMode(on) {
  _lyrSyncMode = on;
  document.getElementById('lyrics-sync-bar')?.classList.toggle('hidden', !on);
  document.getElementById('lyrics-view')?.classList.toggle('sync-mode', on);
  document.getElementById('lyrics-sync-btn')?.classList.toggle('active', on);
  _lyricsRenderOffset();
}

function lyricsNudge(deltaMs) {
  _lyricsSetOffset((_lyr?.data?.user_offset_ms || 0) + deltaMs);
}

function _lyricsSetOffset(ms) {
  const d = _lyr?.data;
  if (!d) return;
  d.user_offset_ms = Math.max(-30000, Math.min(30000, Math.round(ms)));
  _lyrIdx = -2;     // re-evaluate the current line right away
  _lyricsRenderOffset();
  const id = _lyr.trackId;
  clearTimeout(_lyrOffsetSaveTimer);
  _lyrOffsetSaveTimer = setTimeout(() => {
    fetch(`/api/lyrics/${id}/offset`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({offset_ms: d.user_offset_ms}),
    }).catch(() => {});
  }, 600);
}

function _lyricsRenderOffset() {
  const el = document.getElementById('lyrics-offset-label');
  if (!el) return;
  const ms = _lyr?.data?.user_offset_ms || 0;
  el.textContent = ms === 0 ? tr('In sync') : `${ms > 0 ? '+' : '−'}${(Math.abs(ms) / 1000).toFixed(2)}s`;
}

document.addEventListener('DOMContentLoaded', () => {
  const body = document.getElementById('lyrics-body');
  if (body) {
    body.addEventListener('wheel', _lyricsUserScrolled, {passive: true});
    body.addEventListener('touchmove', _lyricsUserScrolled, {passive: true});
  }
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && _lyrOpen) closeLyrics();
  });
});
