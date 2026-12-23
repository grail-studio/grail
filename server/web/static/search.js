// ── State ─────────────────────────────────────────────────────────────────────

let minQuality = 1;
let filtersVisible = false;
let _resultStore = [];
let _albumStore = [];
let _searchAbortController = null;

// ── Filter panel ──────────────────────────────────────────────────────────────

function toggleFilters() {
  filtersVisible = !filtersVisible;
  document.getElementById('filter-panel').classList.toggle('collapsed', !filtersVisible);
}

function setMinQuality(val) {
  minQuality = val;
  document.querySelectorAll('.star-btn').forEach(btn => {
    btn.classList.toggle('active', parseInt(btn.dataset.val) <= val);
  });
}

// ── Search ────────────────────────────────────────────────────────────────────

let _currentExpectedDuration = null;

async function doSearch() {
  const track  = document.getElementById('q-track').value.trim();
  const artist = document.getElementById('q-artist').value.trim();
  const album  = document.getElementById('q-album').value.trim();

  if (!track && !artist && !album) {
    showToast(tr('Enter at least one search term'), 'error');
    return;
  }

  closeAllDropdowns();
  showSearchResults();

  const sources = [...document.querySelectorAll('.source-cb:checked')].map(c => c.value);
  const params = new URLSearchParams({
    track, artist, album,
    min_quality: minQuality,
    flac_only: document.getElementById('flac-only').checked,
    duration_type: document.getElementById('duration-type').value,
    genre: document.getElementById('genre').value.trim(),
    year_from: document.getElementById('year-from').value,
    year_to: document.getElementById('year-to').value,
  });
  if (_currentExpectedDuration) params.set('expected_duration_s', _currentExpectedDuration);
  sources.forEach(s => params.append('sources', s));

  if (_searchAbortController) _searchAbortController.abort();
  _searchAbortController = new AbortController();
  const signal = _searchAbortController.signal;

  showLoading(true);

  try {
    const r = await fetch('/api/search?' + params, { signal });
    if (!r.ok) { const e = await r.json(); throw new Error(e.error || r.statusText); }
    const results = await r.json();
    renderResults(results);
  } catch (err) {
    if (err.name === 'AbortError') return;
    showToast(tr('Search failed: ') + err.message, 'error');
    showLoading(false);
  }
}

// ── Autocomplete ──────────────────────────────────────────────────────────────

function debounce(fn, ms) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
}

const _debouncedSuggestArtist = debounce(fetchSuggestArtist, 300);
const _debouncedSuggestTrack  = debounce(fetchSuggestTrack,  300);

async function fetchSuggestArtist(q) {
  if (q.length < 2) { hideSuggest('artist'); return; }
  try {
    const r = await fetch(`/api/suggest?q=${encodeURIComponent(q)}&type=artist`);
    const data = await r.json();
    renderArtistSuggestions(data.artists || []);
  } catch { hideSuggest('artist'); }
}

async function fetchSuggestTrack(q) {
  if (q.length < 2) { hideSuggest('track'); return; }
  try {
    const r = await fetch(`/api/suggest?q=${encodeURIComponent(q)}&type=track`);
    const data = await r.json();
    renderTrackSuggestions(data.tracks || []);
  } catch { hideSuggest('track'); }
}

function renderArtistSuggestions(artists) {
  const dd = document.getElementById('suggest-artist');
  if (!artists.length) { dd.classList.add('hidden'); return; }
  dd.innerHTML = artists.map(a => `
    <div class="suggest-item" onclick="selectArtist(${escAttr(JSON.stringify(a))})">
      ${a.image_url ? `<img class="suggest-thumb" src="${escHtml(a.image_url)}" alt="" loading="lazy">` : '<div class="suggest-thumb-ph">♪</div>'}
      <div class="suggest-info">
        <span class="suggest-name">${escHtml(a.name)}</span>
        ${a.fans ? `<span class="suggest-meta">${tr('{0} fans', fmtNum(a.fans))}</span>` : ''}
      </div>
    </div>`).join('');
  dd.classList.remove('hidden');
}

function renderTrackSuggestions(tracks) {
  const dd = document.getElementById('suggest-track');
  if (!tracks.length) { dd.classList.add('hidden'); return; }
  dd.innerHTML = tracks.map(t => `
    <div class="suggest-item" onclick="selectTrack(${escAttr(JSON.stringify(t))})">
      <div class="suggest-thumb-ph">♫</div>
      <div class="suggest-info">
        <span class="suggest-name">${escHtml(t.title)}</span>
        <span class="suggest-meta">${escHtml(t.artist)}</span>
      </div>
    </div>`).join('');
  dd.classList.remove('hidden');
}

function selectArtist(a) {
  document.getElementById('q-artist').value = a.name;
  hideSuggest('artist');
  showArtistPage(a.name);
}

function selectTrack(t) {
  document.getElementById('q-track').value = t.title;
  document.getElementById('q-artist').value = t.artist;
  hideSuggest('track');
  _currentExpectedDuration = t.duration || null;
  doSearch();
}

function hideSuggest(type) {
  document.getElementById(`suggest-${type}`)?.classList.add('hidden');
}

function closeAllDropdowns() {
  hideSuggest('artist');
  hideSuggest('track');
}

// ── Artist page ───────────────────────────────────────────────────────────────

function showSearchResults() {
  document.getElementById('artist-page').classList.add('hidden');
  document.getElementById('search-results').classList.remove('hidden');
}

function closeArtistPage() {
  showSearchResults();
}

async function showArtistPage(artistName) {
  document.getElementById('search-results').classList.add('hidden');
  const page = document.getElementById('artist-page');
  page.classList.remove('hidden');

  document.getElementById('artist-page-header').innerHTML = '<div class="spinner"></div>';
  document.getElementById('artist-page-tracks').innerHTML = '';
  document.getElementById('artist-page-albums').innerHTML = '';
  document.getElementById('artist-page-similar').innerHTML = '';
  const det = document.getElementById('album-detail');
  if (det) { det.innerHTML = ''; det.classList.add('hidden'); }

  try {
    const r = await fetch(`/api/artist/${encodeURIComponent(artistName)}`);
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
    renderArtistPage(data);
  } catch (err) {
    document.getElementById('artist-page-header').innerHTML = `<p class="error-msg">${tr('Failed to load: {0}', escHtml(err.message))}</p>`;
  }
}

function renderArtistPage(data) {
  const info = data.info || {};
  const headerEl = document.getElementById('artist-page-header');
  headerEl.innerHTML = `
    <div class="artist-hero-inner">
      ${info.image_url ? `<img class="artist-hero-img" src="${escHtml(info.image_url)}" alt="">` : ''}
      <div class="artist-hero-text">
        <h2 class="artist-hero-name">${escHtml(info.name || '')}</h2>
        <div class="artist-hero-meta">
          ${info.fans ? `<span>${tr('{0} fans', fmtNum(info.fans))}</span>` : ''}
          ${(info.tags || []).slice(0, 4).map(t => `<span class="chip">${escHtml(t)}</span>`).join('')}
        </div>
        ${_bioHtml(info.bio)}
      </div>
    </div>`;
  _fitBios(headerEl);

  const tracksEl = document.getElementById('artist-page-tracks');
  if (data.top_tracks && data.top_tracks.length) {
    tracksEl.innerHTML = `<h3>${tr('Top Tracks')}</h3>` +
      data.top_tracks.map((t, i) => `
        <div class="artist-track-row">
          <span class="artist-track-num">${i + 1}</span>
          <span class="artist-track-title">${escHtml(t.title)}</span>
          <span class="artist-track-meta">${t.duration ? formatDuration(t.duration) : ''}</span>
          ${previewBtnHtml(t.artist, t.title)}
          <button class="btn btn-sm btn-ghost"
            onclick="searchFromArtist(${escAttr(JSON.stringify({artist: t.artist, title: t.title, duration: t.duration}))})">
            ${tr('Search Soulseek')}
          </button>
        </div>`).join('');
  }

  const albumsEl = document.getElementById('artist-page-albums');
  const artistName = (data.info || {}).name || '';
  if (data.top_albums && data.top_albums.length) {
    _albumStore = data.top_albums.map(a => ({ artist: artistName, album: a.name }));
    albumsEl.innerHTML = `<h3>${tr('Top Albums')}</h3><div class="artist-albums-grid">` +
      data.top_albums.map((a, i) => `
        <div class="artist-album-card" id="album-card-${i}">
          <div class="album-card-cover" onclick="_albumClick(${i})">
            ${a.image_url ? `<img src="${escHtml(a.image_url)}" alt="" loading="lazy">` : '<div class="album-thumb-ph">♪</div>'}
          </div>
          <span class="album-card-name album-link" onclick="_albumClick(${i})">${escHtml(a.name)}</span>
          <button class="btn btn-sm btn-primary album-dl-btn" onclick="_albumDl(${i})">${tr('↓ Album')}</button>
          <div class="album-dl-status" id="album-dl-${i}"></div>
        </div>`).join('') + '</div>';
  }

  const simEl = document.getElementById('artist-page-similar');
  if (info.similar && info.similar.length) {
    simEl.innerHTML = `<h3>${tr('Similar Artists')}</h3><div class="similar-artists">` +
      info.similar.map(s => `
        <button class="btn btn-ghost chip-btn" onclick="showArtistPage(${escAttr(JSON.stringify(s.name))})">
          ${escHtml(s.name)}
        </button>`).join('') + '</div>';
  }
}

function _albumClick(i) {
  const p = _albumStore[i];
  if (!p) return;
  showAlbumDetail(p, i);
}

async function showAlbumDetail(p, cardIdx) {
  const el = document.getElementById('album-detail');
  if (!el) return;
  el.innerHTML = '<div class="spinner"></div>';
  el.classList.remove('hidden');

  try {
    const r = await fetch(
      `/api/album/tracks?artist=${encodeURIComponent(p.artist)}&album=${encodeURIComponent(p.album)}`
    );
    const data = await r.json();
    let tracks = data.tracks || [];

    // Fallback: search the local library for this album's tracks
    if (!tracks.length) {
      try {
        const r2 = await fetch(
          `/api/library/search?q=${encodeURIComponent(p.album)}&artist=${encodeURIComponent(p.artist)}`
        );
        const lib = await r2.json();
        const songs = (lib.songs || []).filter(s =>
          (s.album || '').toLowerCase() === p.album.toLowerCase()
        );
        if (songs.length) {
          tracks = songs.map((s, i) => ({
            title: s.title || s.name || '',
            duration: s.duration || 0,
            rank: i + 1,
          }));
        }
      } catch {}
    }

    const coverHtml = data.image_url
      ? `<img src="${escHtml(data.image_url)}" class="album-detail-cover" alt="">`
      : (p.image_url ? `<img src="${escHtml(p.image_url)}" class="album-detail-cover" alt="">` : '');

    el.innerHTML = `
      <button class="btn btn-ghost btn-sm" onclick="this.closest('.album-detail').classList.add('hidden')" style="margin-bottom:8px">${tr('× Close')}</button>
      <div class="album-detail-header">
        ${coverHtml}
        <div class="album-detail-info">
          <h3 class="album-detail-name">${escHtml(data.name || p.album)}</h3>
          <div class="album-detail-meta">${renderArtistLinks(data.artist || p.artist, 'showArtistPage')}${tracks.length ? ' · ' + tr('{0} tracks', tracks.length) : ''}</div>
          <button class="btn btn-sm btn-primary" onclick="_albumDl(${cardIdx})">${tr('↓ Download Album')}</button>
          <div class="album-dl-status" id="album-dl-detail"></div>
        </div>
      </div>
      <div class="album-detail-tracks">
        ${tracks.length
          ? tracks.map((t, i) => `
              <div class="artist-track-row">
                <span class="artist-track-num">${t.rank || i + 1}</span>
                <span class="artist-track-title">${escHtml(t.title)}</span>
                <span class="artist-track-meta">${t.duration ? formatDuration(t.duration) : ''}</span>
                ${previewBtnHtml(p.artist, t.title, data.name || p.album)}
                <button class="btn btn-sm btn-ghost"
                  onclick="searchFromArtist(${escAttr(JSON.stringify({artist: p.artist, title: t.title, duration: t.duration}))})">↓</button>
              </div>`).join('')
          : '<div class="album-dl-none" style="padding:12px 0">' + tr('No track listing available — use Download Album to get all tracks') + '</div>'
        }
      </div>`;
  } catch {
    el.innerHTML = '<div class="recs-empty">' + tr('Failed to load album') + '</div>';
  }
}

function _albumDl(i) {
  const p = _albumStore[i];
  if (!p) return;
  searchAndDownloadAlbum(p, i);
}

function searchAlbum(params) {
  document.getElementById('q-artist').value = params.artist;
  document.getElementById('q-album').value = params.album;
  document.getElementById('q-track').value = '';
  showSearchResults();
  doSearch();
}

async function searchAndDownloadAlbum(params, cardIdx) {
  const statusEl = document.getElementById(`album-dl-${cardIdx}`);
  statusEl.innerHTML = '<span class="album-dl-searching">' + tr('Searching...') + '</span>';

  try {
    const r = await fetch(
      `/api/search/album?artist=${encodeURIComponent(params.artist)}&album=${encodeURIComponent(params.album)}`
    );
    const folders = await r.json();

    if (!folders || folders.length === 0) {
      statusEl.innerHTML = '<span class="album-dl-none">' + tr('Not found') + '</span>';
      return;
    }

    // The server ranks the copies closest to the album's tracklist first.
    const best = folders[0];
    const srcId = _registerAlbumSource(best.username, best.files, best.match, params.artist, params.album);
    const mismatch = best.match && !best.match.exact;
    statusEl.innerHTML = `
      <div class="album-dl-result">
        <span class="album-dl-info">${tr('{0} tracks · {1}', best.track_count, best.best_format)}</span>
        ${_albumMatchBadgeHtml(best.match, (best.files || []).length)}
        ${_availabilityBadgeHtml(best)}
        <button class="btn btn-sm btn-primary" onclick="confirmAlbumDownload(${srcId}, ${cardIdx})">
          ${mismatch ? tr('Choose tracks…') : tr('Download All')}
        </button>
      </div>`;
  } catch (err) {
    statusEl.innerHTML = `<span class="album-dl-none">${tr('Error')}</span>`;
  }
}

async function confirmAlbumDownload(srcId, cardIdx) {
  const src = _albumSrcStore[srcId];
  if (!src) return;
  const files = await pickAlbumFiles(src);
  if (!files) return;
  const params = { username: src.username, files, artist: src.artist, album: src.album };
  const statusEl = document.getElementById(`album-dl-${cardIdx}`);
  statusEl.innerHTML = '<span class="album-dl-searching">' + tr('Queuing...') + '</span>';
  try {
    const r = await fetch('/api/download/album', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params),
    });
    const result = await r.json();
    statusEl.innerHTML = `<span class="album-dl-done">${tr('✓ {0} queued', result.enqueued)}</span>`;
    showToast(`${tr('{0} tracks added to queue', result.enqueued)}`, 'success');
  } catch {
    statusEl.innerHTML = `<span class="album-dl-none">${tr('Failed')}</span>`;
  }
}

function searchFromArtist(t) {
  drawerSearch({artist: t.artist, title: t.title});
}

// ── DOMContentLoaded setup ────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  // Enter key triggers search
  ['q-track','q-artist','q-album'].forEach(id => {
    document.getElementById(id)?.addEventListener('keydown', e => {
      if (e.key === 'Enter') doSearch();
      if (e.key === 'Escape') closeAllDropdowns();
    });
  });

  // Autocomplete on artist input
  document.getElementById('q-artist')?.addEventListener('input', e => {
    _currentExpectedDuration = null;
    _debouncedSuggestArtist(e.target.value.trim());
  });

  // Autocomplete on track input
  document.getElementById('q-track')?.addEventListener('input', e => {
    _currentExpectedDuration = null;
    _debouncedSuggestTrack(e.target.value.trim());
  });

  // Close dropdowns on outside click
  document.addEventListener('click', e => {
    if (!e.target.closest('.suggest-wrap')) closeAllDropdowns();
  });

  // Pre-fill from URL params (e.g. coming from Recommendations page)
  const params = new URLSearchParams(window.location.search);
  if (params.get('artist')) document.getElementById('q-artist').value = params.get('artist');
  if (params.get('track'))  document.getElementById('q-track').value  = params.get('track');
  if (params.get('album'))  document.getElementById('q-album').value  = params.get('album');
  if (params.get('artist') || params.get('track') || params.get('album')) doSearch();
});

// ── Render results ────────────────────────────────────────────────────────────

function showLoading(on) {
  document.getElementById('results-placeholder').classList.toggle('hidden', on);
  document.getElementById('results-loading').classList.toggle('hidden', !on);
  document.getElementById('results-list').classList.add('hidden');
}

function renderResults(results) {
  document.getElementById('results-loading').classList.add('hidden');
  document.getElementById('results-placeholder').classList.add('hidden');

  const list = document.getElementById('results-list');
  list.classList.remove('hidden');

  if (results.length === 0) {
    list.innerHTML = '<div class="placeholder-msg">' + tr('No results found') + '</div>';
    return;
  }

  _resultStore = results;
  list.innerHTML = results.map((r, i) => resultHtml(r, i)).join('');
}

function resultHtml(r, idx) {
  const cover = r.cover_url
    ? `<img class="result-cover" src="${escHtml(r.cover_url)}" alt="" loading="lazy" onerror="this.replaceWith(coverPlaceholder())">`
    : `<div class="result-cover-placeholder">♪</div>`;

  const score = r.precise_score;
  const scoreBadge = score
    ? `<span class="score-badge score-${score.confidence}" title="${scoreBreakdown(score)}">${score.total}/100</span>`
    : '';

  const transWarn = (score && score.is_transcoded) || r.is_transcoded
    ? `<span class="transcode-warn" title="${tr('The file may have been converted from a lossy source')}">${tr('possible transcode')}</span>`
    : '';

  const metaParts = [
    r.year ? `<span>${r.year}</span>` : '',
    r.label ? `<span>${escHtml(r.label)}</span>` : '',
    r.genre ? `<span>${escHtml(r.genre)}</span>` : '',
    r.duration_seconds ? `<span>${formatDuration(r.duration_seconds)}</span>` : '',
    r.file_size_mb ? `<span>${r.file_size_mb} MB</span>` : '',
    transWarn,
  ].filter(Boolean).join('<span class="sep">·</span>');

  return `
    <div class="result-item${(score && score.is_transcoded) || r.is_transcoded ? ' transcoded' : ''}">
      ${cover}
      <div class="result-info">
        <div class="result-title">${escHtml(r.title)}</div>
        <div class="result-artist">
          ${r.artist ? renderArtistLinks(r.artist, 'showArtistPage') : ''}
          ${r.album ? ' — ' + escHtml(r.album) : ''}
        </div>
        <div class="result-meta">
          <span class="source-badge source-${r.source}">${r.source}</span>
          ${renderStars(r.quality_rating)}
          <span class="quality-label">${qualityLabel(r)}</span>
          ${scoreBadge}
          ${metaParts}
        </div>
      </div>
      <div class="result-actions">
        ${previewBtnHtml(r.artist, r.title, r.album)}
        <button class="btn btn-primary btn-sm" onclick="enqueueFromResult(${idx})">${tr('Download')}</button>
        <button class="btn btn-ghost btn-sm" onclick="addToPlaylistPrompt(${idx})">${tr('+ Playlist')}</button>
      </div>
    </div>`;
}

function scoreBreakdown(s) {
  return [
    `${tr('Duration: {0}/30', s.duration_pts)}`,
    `${tr('Size: {0}/20', s.size_pts)}`,
    `${tr('Transcode check: {0}/20', s.transcode_pts)}`,
    `${tr('Filename: {0}/15', s.filename_pts)}`,
    `${tr('Format: {0}/15', s.format_pts)}`,
    `→ ${s.confidence}`,
  ].join(' | ');
}

function coverPlaceholder() {
  const el = document.createElement('div');
  el.className = 'result-cover-placeholder';
  el.textContent = '♪';
  return el;
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function fmtNum(n) {
  if (!n) return '0';
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
  if (n >= 1_000)     return (n / 1_000).toFixed(0) + 'K';
  return String(n);
}

function escAttr(s) {
  return String(s || '').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// ── Actions ───────────────────────────────────────────────────────────────────

function enqueueFromResult(idx) {
  const r = _resultStore[idx];
  if (!r) return;
  downloadTrack({
    source: r.source,
    source_id: r.source_id,
    title: r.title,
    artist: r.artist,
    album: r.album,
    year: r.year,
    label: r.label,
    genre: r.genre,
    duration_seconds: r.duration_seconds,
    format: r.format,
    bitrate_kbps: r.bitrate_kbps,
    sample_rate_hz: r.sample_rate_hz,
    bit_depth: r.bit_depth,
    file_size_bytes: r.file_size_bytes,
    quality_rating: r.quality_rating,
    download_url: r.download_url,
  });
}

async function addToPlaylistPrompt(resultIdx) {
  const r = _resultStore[resultIdx];
  if (!r) return;
  let playlists;
  try {
    const resp = await fetch('/api/library/playlists');
    playlists = await resp.json();
  } catch {
    showToast(tr('Could not load playlists'), 'error');
    return;
  }

  if (!playlists || playlists.length === 0) {
    showToast(tr('No playlists — create one in the Library tab'), 'info');
    return;
  }

  const name = prompt(
    'Add to playlist:\n' + playlists.map((p, i) => `${i + 1}. ${p.name}`).join('\n') + '\n\nEnter number:'
  );
  const idx = parseInt(name) - 1;
  if (isNaN(idx) || idx < 0 || idx >= playlists.length) return;

  const playlist = playlists[idx];
  try {
    const resp = await fetch(`/api/library/playlists/${playlist.id}/tracks`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ song_ids: [r.source_id] }),
    });
    const res = await resp.json();
    showToast(res.success ? `${tr('Added to {0}', playlist.name)}` : tr('Failed to add'), res.success ? 'success' : 'error');
  } catch {
    showToast(tr('Network error'), 'error');
  }
}
