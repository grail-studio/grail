// ── Tab switching ─────────────────────────────────────────────────────────────

let _activeLibTab = 'tracks';

function libTab(name, btn) {
  _activeLibTab = name;
  document.querySelectorAll('.lib-tab').forEach(b => b.classList.remove('active'));
  btn?.classList.add('active');
  document.querySelectorAll('.lib-tab-content').forEach(el => el.classList.add('hidden'));
  document.getElementById('tab-' + name)?.classList.remove('hidden');

  // The search box filters whatever tab is showing, so a query typed on one
  // tab must not silently keep filtering the next one. Cleared before the
  // loaders below so a stale query can't re-filter a freshly loaded grid.
  const search = document.getElementById('lib-search');
  const hadQuery = !!(search && search.value);
  if (search) search.value = '';

  // Guard on the caches, not on innerHTML — the panes are never empty after a
  // first attempt (they hold "Loading…" / "Load failed" / an empty-state row),
  // so an innerHTML check made a failed first load permanent.
  if (name === 'tracks') {
    if (hadQuery || !document.getElementById('lib-tracks').children.length) loadAllTracks();
  }
  if (name === 'albums') {
    if (!_allAlbumsCache.length) loadAlbums();
    else if (hadQuery) _renderAlbumsGrid(_allAlbumsCache);
  }
  if (name === 'artists') {
    if (!_allArtistsCache.length) loadArtists();
    else if (hadQuery) _renderArtistsGrid(_allArtistsCache);
  }
  if (name === 'playlists') {
    plBackToList();          // mobile: always land on the list, not a stale detail pane
    loadPlaylists();         // cheap, and picks up playlists created from a track menu
  }
}

// ── Rendering long lists in chunks ───────────────────────────────────────────
// Putting ~500 rows into the page at once made the browser request ~500 cover
// images in one go. Each cover is pulled out of the audio file on the server,
// so they hogged it for many seconds and every other request — the Artists and
// Albums lists — queued up behind them and looked empty. Rows now arrive in
// batches as you scroll, so only what is on (or near) the screen is requested.

function _renderChunked(el, items, htmlFn, {first = 50, step = 50, after = null} = {}) {
  if (el._chunkObserver) el._chunkObserver.disconnect();
  el.innerHTML = '';
  if (!items.length) return;
  const sentinel = document.createElement('div');
  sentinel.className = 'lib-sentinel';
  sentinel.style.cssText = 'height:1px;flex:none;grid-column:1/-1';
  el.appendChild(sentinel);
  let shown = 0;
  const more = n => {
    const batch = items.slice(shown, shown + n);
    sentinel.insertAdjacentHTML('beforebegin', batch.map(htmlFn).join(''));
    shown += batch.length;
    if (after) after(el);
    if (shown >= items.length) { io.disconnect(); sentinel.remove(); return; }
    // Re-arm: the observer only fires on a change, and a tall screen may still show the sentinel.
    io.unobserve(sentinel); io.observe(sentinel);
  };
  const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) more(step); }, {rootMargin: '700px'});
  el._chunkObserver = io;
  more(first);
  io.observe(sentinel);
}

// ── All Tracks ────────────────────────────────────────────────────────────────

// The same sorts as the app (Recently added, Title, Artist, Album, Year), done
// here on the loaded list; the choice is remembered on this device.
let _tracksSort = (() => { try { return localStorage.getItem('grail_tracks_sort') || 'added'; } catch { return 'added'; } })();
let _albumsSort = (() => { try { return localStorage.getItem('grail_albums_sort') || 'added'; } catch { return 'added'; } })();
const _cmp = (a, b) => String(a || '').localeCompare(String(b || ''), undefined, {sensitivity: 'base', numeric: true});

function _sortTracks(list, sort) {
  const t = list.slice();
  const num = x => Number(x) || 0;
  const added = x => Date.parse(x) || num(x);
  switch (sort) {
    case 'title': return t.sort((a, b) => _cmp(a.title, b.title));
    case 'artist': return t.sort((a, b) => _cmp(a.artist, b.artist) || _cmp(a.album, b.album) || num(a.disc) - num(b.disc) || num(a.track) - num(b.track));
    case 'album': return t.sort((a, b) => _cmp(a.album, b.album) || num(a.disc) - num(b.disc) || num(a.track) - num(b.track));
    case 'year': return t.sort((a, b) => num(b.year) - num(a.year) || added(b.added) - added(a.added));
    default: return t.sort((a, b) => added(b.added) - added(a.added));
  }
}

function _sortAlbums(list, sort) {
  const a = list.slice();
  const num = x => Number(x) || 0;
  switch (sort) {
    case 'title': return a.sort((x, y) => _cmp(x.title || x.name, y.title || y.name));
    case 'artist': return a.sort((x, y) => _cmp(x.artist, y.artist) || num(x.year) - num(y.year));
    case 'year': return a.sort((x, y) => num(y.year) - num(x.year));
    default: return a;   // the server's "newest" order
  }
}

let _albumsNewest = [];   // as the server sends them: newest first

function setAlbumsSort(sort) {
  _albumsSort = sort;
  try { localStorage.setItem('grail_albums_sort', sort); } catch {}
  if (_albumsNewest.length) { _allAlbumsCache = _sortAlbums(_albumsNewest, sort); _renderAlbumsGrid(_allAlbumsCache); }
  else loadAlbums();
}
let _tracksAddedBy = '';      // '' = everyone, 'none' = untagged, else a user id
let _tracksOfflineOnly = false;
let _allTracksCache = [];
let _shownTracks = [];        // exactly what the list shows right now — Play / Shuffle act on this

function setTracksSort(sort) {
  _tracksSort = sort;
  try { localStorage.setItem('grail_tracks_sort', sort); } catch {}
  if (_allTracksCache.length) { _allTracksCache = _sortTracks(_allTracksCache, sort); _renderAllTracks(); }
  else loadAllTracks();
}

async function loadAllTracks(reset = true) {
  const el = document.getElementById('lib-tracks');
  if (!el) return;
  _loadAddedByOptions();
  if (reset) el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  try {
    // Load all tracks in batches
    let all = [], offset = 0;
    while (true) {
      const r = await fetch(`/api/beets/songs/all?count=500&offset=${offset}&sort=artist`);
      const batch = await r.json();
      if (!batch.length) break;
      all = all.concat(batch);
      offset += batch.length;
      if (batch.length < 500) break;
    }
    _allTracksCache = _sortTracks(all, _tracksSort);
    const sel = document.getElementById('lib-tracks-sort');
    if (sel) sel.value = _tracksSort;
    await _refreshOfflineIds();      // so the ⤓ marks are right from the first paint
    _renderAllTracks();
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Load failed') + '</div>'; }
}

function _renderAllTracks() {
  const el = document.getElementById('lib-tracks');
  if (!el) return;
  const by = _tracksAddedBy;
  let rows = !by ? _allTracksCache
    : by === 'none' ? _allTracksCache.filter(t => !t.added_by_id)
    : _allTracksCache.filter(t => String(t.added_by_id) === by);
  if (_tracksOfflineOnly) rows = rows.filter(t => _offlineIds.has(Number(t.id)));
  _shownTracks = rows;
  const countEl = document.getElementById('lib-tracks-count');
  if (countEl) countEl.textContent = (_tracksOfflineOnly || by ? tr('{0} of {1} tracks', rows.length, _allTracksCache.length) : tr('{0} tracks', rows.length));
  if (!rows.length) {
    el.innerHTML = `<div class="placeholder-msg">${_tracksOfflineOnly
      ? tr('Nothing saved on this device yet — use “⤓ Save offline” on a track, album, artist or playlist')
      : tr('No tracks found')}</div>`;
    return;
  }
  _renderChunked(el, rows, t => trackRowHtml(t), {after: c => { syncLikedHearts(c); markOfflineRows(c); }});
}

// Play / shuffle exactly the tracks currently listed — respects the "Added by"
// and "Saved only" filters (and a library search, which sets _shownTracks too).
function playShownTracks(shuffle) {
  if (!_shownTracks.length) { showToast(tr('No tracks to play'), 'info'); return; }
  playerPlayTracks(_shownTracks, shuffle);
}

async function toggleOfflineOnly(btn) {
  _tracksOfflineOnly = !_tracksOfflineOnly;
  btn?.classList.toggle('btn-primary', _tracksOfflineOnly);
  btn?.classList.toggle('btn-ghost', !_tracksOfflineOnly);
  if (_tracksOfflineOnly) await _refreshOfflineIds();   // the freshest list of what is on the device
  _renderAllTracks();
}

function setTracksAddedBy(v) {
  _tracksAddedBy = v;
  _renderAllTracks();
}

async function _loadAddedByOptions() {
  const sel = document.getElementById('lib-added-by');
  if (!sel || sel.dataset.loaded) return;
  try {
    const users = await fetch('/api/users').then(r => r.json());
    sel.innerHTML = '<option value="">' + tr('Added by: everyone') + '</option>' +
      users.map(u => `<option value="${u.id}">${escHtml(u.username)}</option>`).join('') +
      '<option value="none">' + tr('Unknown') + '</option>';
    sel.value = _tracksAddedBy;
    sel.dataset.loaded = '1';
  } catch {}
}

// ── Albums ────────────────────────────────────────────────────────────────────

// Shared by the Albums tab grid and the Artists-tab drill-down — a hover
// overlay play button (stops propagation so it plays immediately instead of
// just navigating into the album like the rest of the card does).
function _albumCardHtml(a, navOnclick) {
  return `
    <div class="lib-album-card" onclick="${navOnclick}">
      <div class="lib-album-cover-wrap">
        <div class="lib-album-cover-inner">
          ${a.cover_url
            ? `<img src="${escHtml(a.cover_url)}" class="lib-album-cover" alt="" loading="lazy">`
            : `<div class="lib-album-cover lib-album-ph">♪</div>`}
          <div class="lib-album-play-overlay" onclick="event.stopPropagation(); _playAlbum(${a.id})">
            <div class="lib-album-play-btn">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
            </div>
          </div>
        </div>
      </div>
      <div class="lib-album-title">${escHtml(a.title || a.name || '')}</div>
      <div class="lib-album-artist">${escHtml(a.artist || '')}</div>
      <div class="lib-album-meta">${a.year || ''}${a.songCount ? ' · ' + a.songCount + ' trk' : ''}</div>
    </div>`;
}

let _allAlbumsCache = [];

async function loadAlbums() {
  const el = document.getElementById('lib-albums');
  _setDrill(el, false);
  el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  const sel = document.getElementById('lib-albums-sort');
  if (sel) sel.value = _albumsSort;
  try {
    const r = await fetch('/api/beets/albums?sort=newest');
    _albumsNewest = await r.json();
    _allAlbumsCache = _sortAlbums(_albumsNewest, _albumsSort);
    _renderAlbumsGrid(_allAlbumsCache);
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Load failed') + '</div>'; }
}

// The Albums/Artists panes are CSS grids of cards. Drilling into one puts a
// header and a track list in the same container, and as grid items those
// became side-by-side columns (squeezed to slivers on a phone). `lib-drill`
// switches the container to a plain vertical stack while a drill-down shows.
function _setDrill(el, on) { el?.classList.toggle('lib-drill', on); }

function _renderAlbumsGrid(albums) {
  const el = document.getElementById('lib-albums');
  _setDrill(el, false);
  if (!albums.length) { el.innerHTML = '<div class="placeholder-msg">' + tr('No albums') + '</div>'; return; }
  const countEl = document.getElementById('lib-albums-count');
  if (countEl) countEl.textContent = tr('{0} albums', albums.length);
  _renderChunked(el, albums, a =>
    _albumCardHtml(a, `showAlbumTracks(${a.id}, ${escAttr(JSON.stringify(a.title || ''))})`),
    {first: 30, step: 30});
}

// Client-side filter over the already-loaded grid — searching while on the
// Albums tab must narrow the albums shown here, not spill into a track
// search (which used to happen: the shared search box always ran a track
// search and fell back to whatever .lib-track-list it could find, and the
// Albums tab has none, so results silently landed in the hidden All Tracks
// pane instead).
function _filterAlbumsView(q) {
  if (!q) { _renderAlbumsGrid(_allAlbumsCache); return; }
  const ql = q.toLowerCase();
  _renderAlbumsGrid(_allAlbumsCache.filter(a =>
    (a.title || a.name || '').toLowerCase().includes(ql) || (a.artist || '').toLowerCase().includes(ql)
  ));
}

async function showAlbumTracks(albumId, albumName) {
  const el = document.getElementById('lib-albums');
  _setDrill(el, true);
  el.innerHTML = `
    <div class="lib-album-back">
      <button class="btn btn-ghost btn-sm" onclick="loadAlbums()">${tr('← Albums')}</button>
      <h3>${escHtml(albumName)}</h3>
      <button class="btn btn-sm btn-primary" onclick="_playAlbum(${albumId})">${tr('▶︎ Play all')}</button>
      <button class="btn btn-sm btn-ghost" onclick="_playAlbum(${albumId}, true)">${tr('⇄ Shuffle')}</button>
      <button class="btn btn-sm btn-ghost" onclick="saveAlbumOffline(${albumId}, this)">${tr('⤓ Save offline')}</button>
    </div>
    <div id="lib-album-tracks" class="lib-track-list"></div>`;
  try {
    const r = await fetch(`/api/beets/album/${albumId}/tracks`);
    const tracks = r.ok ? await r.json() : [];
    const tracksEl = document.getElementById('lib-album-tracks');
    if (!tracks.length) { tracksEl.innerHTML = '<div class="placeholder-msg">' + tr('No tracks') + '</div>'; return; }
    tracksEl.innerHTML = tracks.map(t => trackRowHtml(t)).join('');
    syncLikedHearts(tracksEl);
  } catch {}
}

async function _playAlbum(albumId, shuffle = false) {
  try {
    const r = await fetch(`/api/beets/album/${albumId}/tracks`);
    const tracks = await r.json();
    if (tracks.length) playerPlayTracks(tracks, shuffle);
  } catch { showToast(tr('Could not load album'), 'error'); }
}

async function _playArtist(name, mbid, shuffle) {
  try {
    const params = new URLSearchParams({name});
    if (mbid) params.set('mbid', mbid);
    const tracks = await fetch(`/api/library/artist_tracks?${params}`).then(r => r.json());
    if (tracks.length) playerPlayTracks(tracks, shuffle);
    else showToast(tr('No tracks in library'), 'error');
  } catch { showToast(tr('Could not load tracks'), 'error'); }
}

// ── Artists ───────────────────────────────────────────────────────────────────

const _ARTIST_PALETTE = ['#4e8ef7','#e8a838','#e55353','#2ecc71','#a855f7','#06b6d4','#f97316','#ec4899','#64748b','#10b981'];
function _artistColor(name) {
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return _ARTIST_PALETTE[h % _ARTIST_PALETTE.length];
}

let _allArtistsCache = [];

async function loadArtists() {
  const el = document.getElementById('lib-artists');
  _setDrill(el, false);
  el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  try {
    const r = await fetch('/api/library/artists');
    _allArtistsCache = await r.json();
    _renderArtistsGrid(_allArtistsCache);
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Load failed') + '</div>'; }
}

function _renderArtistsGrid(artists) {
  const el = document.getElementById('lib-artists');
  _setDrill(el, false);
  if (!artists.length) { el.innerHTML = '<div class="placeholder-msg">' + tr('No artists') + '</div>'; return; }
  el.innerHTML = artists.map(a => `
    <div class="lib-artist-card" onclick="showArtistAlbums(${escAttr(JSON.stringify(a.name))}, ${escAttr(JSON.stringify(a.mbid || ''))})">
      <div class="lib-artist-avatar" style="background:${_artistColor(a.name)}">${escHtml((a.name || '?')[0].toUpperCase())}</div>
      <div class="lib-artist-name">${escHtml(a.name)}</div>
      <div class="lib-artist-meta">${a.albumCount} album${a.albumCount === 1 ? '' : 's'}</div>
    </div>`).join('');
}

// Same fix as _filterAlbumsView — search must narrow this grid, not spill
// into a track search that has nowhere sensible to render in this tab.
function _filterArtistsView(q) {
  if (!q) { _renderArtistsGrid(_allArtistsCache); return; }
  const ql = q.toLowerCase();
  _renderArtistsGrid(_allArtistsCache.filter(a => (a.name || '').toLowerCase().includes(ql)));
}

// Uses /api/library/artist_albums (matched by MusicBrainz identity when known,
// see get_artists()/get_albums_by_artist() in beets_library.py) rather than
// filtering /api/beets/albums by exact albumartist string — so a collab like
// "Bicep & Eliza" correctly shows up under "Bicep" too, not just plain "Bicep".
async function showArtistAlbums(name, mbid) {
  const el = document.getElementById('lib-artists');
  _setDrill(el, true);
  el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  try {
    const params = new URLSearchParams({name});
    if (mbid) params.set('mbid', mbid);
    const r = await fetch(`/api/library/artist_albums?${params}`);
    const albums = await r.json();
    const back = `<div class="lib-album-back">
      <button class="btn btn-ghost btn-sm" onclick="loadArtists()">${tr('← Artists')}</button>
      <h3>${escHtml(name)}</h3>
      <button class="btn btn-sm btn-primary" onclick="_playArtist(${escAttr(JSON.stringify(name))}, ${escAttr(JSON.stringify(mbid || ''))}, false)">${tr('▶︎ Play all')}</button>
      <button class="btn btn-sm btn-ghost" onclick="_playArtist(${escAttr(JSON.stringify(name))}, ${escAttr(JSON.stringify(mbid || ''))}, true)">${tr('⇄ Shuffle')}</button>
      <button class="btn btn-sm btn-ghost" onclick="saveArtistOffline(${escAttr(JSON.stringify(name))}, ${escAttr(JSON.stringify(mbid || ''))}, this)">${tr('⤓ Save offline')}</button>
    </div>`;
    if (!albums.length) { el.innerHTML = back + '<div class="placeholder-msg">' + tr('No albums') + '</div>'; return; }
    el.innerHTML = back + `<div class="lib-albums-grid">${albums.map(a =>
      _albumCardHtml(a, `showArtistAlbumTracks(${a.id}, ${escAttr(JSON.stringify(a.title || ''))}, ${escAttr(JSON.stringify(name))}, ${escAttr(JSON.stringify(mbid || ''))})`)
    ).join('')}</div>`;
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Load failed') + '</div>'; }
}

async function showArtistAlbumTracks(albumId, albumName, artistName, artistMbid) {
  const el = document.getElementById('lib-artists');
  _setDrill(el, true);
  el.innerHTML = `
    <div class="lib-album-back">
      <button class="btn btn-ghost btn-sm" onclick="showArtistAlbums(${escAttr(JSON.stringify(artistName))}, ${escAttr(JSON.stringify(artistMbid || ''))})">← ${escHtml(artistName)}</button>
      <h3>${escHtml(albumName)}</h3>
      <button class="btn btn-sm btn-primary" onclick="_playAlbum(${albumId})">${tr('▶︎ Play all')}</button>
      <button class="btn btn-sm btn-ghost" onclick="_playAlbum(${albumId}, true)">${tr('⇄ Shuffle')}</button>
      <button class="btn btn-sm btn-ghost" onclick="saveAlbumOffline(${albumId}, this)">${tr('⤓ Save offline')}</button>
    </div>
    <div id="lib-artist-album-tracks" class="lib-track-list"></div>`;
  try {
    const r = await fetch(`/api/beets/album/${albumId}/tracks`);
    const tracks = r.ok ? await r.json() : [];
    const tracksEl = document.getElementById('lib-artist-album-tracks');
    if (!tracks.length) { tracksEl.innerHTML = '<div class="placeholder-msg">' + tr('No tracks') + '</div>'; return; }
    tracksEl.innerHTML = tracks.map(t => trackRowHtml(t)).join('');
    syncLikedHearts(tracksEl);
  } catch {}
}

// ── Playlists ───────────────────────────────────────

let _playlists = [];
let _activePlaylistId = null;

async function loadPlaylists() {
  try {
    const r = await fetch('/api/library/playlists');
    _playlists = await r.json();
    _renderPlaylistsList(_playlists);
  } catch { showToast(tr('Could not load playlists'), 'error'); }
}

function _renderPlaylistsList(playlists) {
  const ul = document.getElementById('playlist-list');
  if (!ul) return;
  if (!playlists.length) {
    ul.innerHTML = `<li class="lib-pl-empty">${_playlists.length ? tr('No matches') : tr('No playlists yet')}</li>`;
    return;
  }
  // JSON-encoded args, not bare '...' interpolation — escHtml leaves the
  // apostrophe alone, so a playlist called "Rock'n'Roll" used to close the
  // onclick string early and the row silently did nothing when tapped.
  ul.innerHTML = playlists.map(p => `
    <li class="playlist-item${String(p.id) === String(_activePlaylistId) ? ' active' : ''}"
        onclick="selectPlaylist(${escAttr(JSON.stringify(p.id))}, ${escAttr(JSON.stringify(p.name || ''))})">
      <span>${escHtml(p.name)}</span>
      <span class="playlist-count">${p.songCount || 0}</span>
    </li>`).join('');
}

// ── Mobile master/detail ─────────────────────────────────────────────────────
// The two-pane desktop layout doesn't fit a phone, so on narrow screens the
// same markup behaves as a stack: the sidebar is the whole screen until a
// playlist is picked, then the track pane takes over (with a Back button that
// is display:none on desktop, where both panes are visible at once anyway).
function _plShowDetail() {
  document.getElementById('lib-playlists-layout')?.classList.add('pl-detail-open');
}

function plBackToList() {
  document.getElementById('lib-playlists-layout')?.classList.remove('pl-detail-open');
}

function _plBackBtnHtml() {
  return `<button class="btn btn-ghost btn-sm lib-pl-back" onclick="plBackToList()">${tr('← Playlists')}</button>`;
}

// Same fix as _filterAlbumsView/_filterArtistsView — narrows the sidebar
// list by name instead of the search box spilling a track search into it.
function _filterPlaylistsView(q) {
  if (!q) { _renderPlaylistsList(_playlists); return; }
  const ql = q.toLowerCase();
  _renderPlaylistsList(_playlists.filter(p => (p.name || '').toLowerCase().includes(ql)));
}

let _activePlaylistName = '';
let _activePlaylistSongs = [];

let _likedSongs = [];

async function selectLikedTracks() {
  _activePlaylistId = null;
  document.getElementById('liked-playlist-item')?.classList.add('active');
  document.querySelectorAll('#playlist-list .playlist-item').forEach(el => el.classList.remove('active'));
  _plShowDetail();
  const el = document.getElementById('lib-playlist-tracks');
  el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  try {
    const r = await fetch('/api/library/liked');
    _likedSongs = await r.json();
    const header = `
      <div class="lib-playlist-header">
        ${_plBackBtnHtml()}
        <h3>${tr('♥ Liked')}</h3>
        <div class="lib-playlist-header-actions">
          ${_likedSongs.length ? `<button class="btn btn-sm btn-primary" onclick="_playLikedTracks()">${tr('▶︎ Play all')}</button>
          <button class="btn btn-sm btn-ghost" onclick="_playLikedTracks(true)">${tr('⇄ Shuffle')}</button>
          <button class="btn btn-sm btn-ghost" onclick="saveLikedOffline(this)">${tr('⤓ Save offline')}</button>` : ''}
        </div>
      </div>`;
    if (!_likedSongs.length) {
      el.innerHTML = header + '<div class="placeholder-msg">' + tr('No liked tracks yet') + '</div>';
      return;
    }
    el.innerHTML = header + _likedSongs.map(t => trackRowHtml(t)).join('');
    syncLikedHearts(el);
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Failed to load') + '</div>'; }
}

function _playLikedTracks(shuffle = false) {
  if (_likedSongs.length) playerPlayTracks(_likedSongs, shuffle);
}

function _playActivePlaylist(shuffle = false) {
  if (_activePlaylistSongs.length) playerPlayTracks(_activePlaylistSongs, shuffle);
}

async function selectPlaylist(id, name) {
  _activePlaylistId = id;
  _activePlaylistName = name;
  document.getElementById('liked-playlist-item')?.classList.remove('active');
  _plShowDetail();
  loadPlaylists();
  const el = document.getElementById('lib-playlist-tracks');
  el.innerHTML = '<div class="placeholder-msg">' + tr('Loading…') + '</div>';
  try {
    const r = await fetch(`/api/library/playlist/${encodeURIComponent(id)}/songs`);
    _activePlaylistSongs = await r.json();
    _renderActivePlaylist();
  } catch { el.innerHTML = '<div class="placeholder-msg">' + tr('Failed to load') + '</div>'; }
}

function _renderActivePlaylist() {
  const el = document.getElementById('lib-playlist-tracks');
  const idJ = escAttr(JSON.stringify(_activePlaylistId));
  const nameJ = escAttr(JSON.stringify(_activePlaylistName || ''));
  const header = `
    <div class="lib-playlist-header">
      ${_plBackBtnHtml()}
      <h3>${escHtml(_activePlaylistName)}</h3>
      <div class="lib-playlist-header-actions">
        ${_activePlaylistSongs.length ? `<button class="btn btn-sm btn-primary" onclick="_playActivePlaylist()">${tr('▶︎ Play all')}</button>
        <button class="btn btn-sm btn-ghost" onclick="_playActivePlaylist(true)">${tr('⇄ Shuffle')}</button>` : ''}
        ${_activePlaylistSongs.length ? `<button class="btn btn-ghost btn-sm" id="pl-offline-btn" onclick="savePlaylistOffline()">${tr('⤓ Save offline')}</button>` : ''}
        <button class="btn btn-ghost btn-sm" onclick="promptRenamePlaylist(${idJ}, ${nameJ})">${tr('Rename')}</button>
        <button class="btn btn-ghost btn-sm track-danger-btn" onclick="confirmDeletePlaylist(${idJ}, ${nameJ})">${tr('Delete')}</button>
      </div>
    </div>`;
  if (!_activePlaylistSongs.length) {
    el.innerHTML = header + '<div class="placeholder-msg">No tracks yet — use a track\'s ⋯ menu to add one</div>';
    return;
  }
  el.innerHTML = header + _activePlaylistSongs.map((t, i) => _playlistTrackRowHtml(t, i)).join('');
  syncLikedHearts(el);
}

function _playlistTrackRowHtml(t, idx) {
  const total = _activePlaylistSongs.length;
  return trackCardHtml(
    {artist: t.artist || '', artists: t.artists || [], title: t.title || t.name || '', album: t.album || '', year: t.year, duration: t.duration, cover_url: t.cover_url, format: t.format, bitRate: t.bitRate, bitrate: t.bitrate, quality_verdict: t.quality_verdict, quality_cutoff_hz: t.quality_cutoff_hz},
    {
      rowId: `pl-track-${t.id}`,
      rowOnclick: `playerPlayById(${t.id})`,
      menuId: t.id,
      extraBtns: [
        {label: '▶︎', onclick: `playerPlayById(${t.id})`, title: tr('Play now')},
        {label: '↑', onclick: `movePlaylistTrack(${idx}, -1)`, title: tr('Move up')},
        {label: '↓', onclick: `movePlaylistTrack(${idx}, 1)`, title: tr('Move down')},
        {label: '✕', onclick: `removeFromActivePlaylist(${t.id})`, title: tr('Remove from playlist'), danger: true},
      ],
    },
  );
}

async function movePlaylistTrack(idx, delta) {
  const newIdx = idx + delta;
  if (newIdx < 0 || newIdx >= _activePlaylistSongs.length) return;
  [_activePlaylistSongs[idx], _activePlaylistSongs[newIdx]] = [_activePlaylistSongs[newIdx], _activePlaylistSongs[idx]];
  _renderActivePlaylist();
  try {
    await fetch(`/api/library/playlists/${_activePlaylistId}/order`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({beets_ids: _activePlaylistSongs.map(t => t.id)}),
    });
  } catch { showToast(tr('Network error'), 'error'); }
}

async function removeFromActivePlaylist(beetsId) {
  try {
    const r = await fetch(`/api/library/playlists/${_activePlaylistId}/tracks/${beetsId}`, {method: 'DELETE'});
    const res = await r.json();
    if (res.success) {
      _activePlaylistSongs = _activePlaylistSongs.filter(t => t.id !== beetsId);
      _renderActivePlaylist();
      loadPlaylists();
    } else showToast(tr('Failed to remove'), 'error');
  } catch { showToast(tr('Network error'), 'error'); }
}

async function promptRenamePlaylist(id, oldName) {
  const name = prompt(tr('Rename playlist:'), oldName);
  if (!name?.trim() || name.trim() === oldName) return;
  try {
    const r = await fetch(`/api/library/playlists/${id}`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name.trim()}),
    });
    const res = await r.json();
    if (res.success) {
      _activePlaylistName = name.trim();
      _renderActivePlaylist();
      loadPlaylists();
    } else showToast(tr('Rename failed'), 'error');
  } catch { showToast(tr('Network error'), 'error'); }
}

async function confirmDeletePlaylist(id, name) {
  if (!confirm(`${tr('Delete playlist "{0}"? This won\'t delete the tracks themselves.', name)}`)) return;
  try {
    const r = await fetch(`/api/library/playlists/${id}`, {method: 'DELETE'});
    const res = await r.json();
    if (res.success) {
      _activePlaylistId = null;
      _activePlaylistSongs = [];
      document.getElementById('lib-playlist-tracks').innerHTML = '<div class="placeholder-msg">' + tr('Select a playlist') + '</div>';
      plBackToList();
      loadPlaylists();
    } else showToast(tr('Delete failed'), 'error');
  } catch { showToast(tr('Network error'), 'error'); }
}

async function promptCreatePlaylist() {
  const name = prompt(tr('New playlist name:'));
  if (!name?.trim()) return;
  try {
    const r = await fetch('/api/library/playlists', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name.trim()}),
    });
    if (r.ok) { showToast(tr('Playlist created'), 'success'); loadPlaylists(); }
    else showToast(tr('Failed to create'), 'error');
  } catch { showToast(tr('Network error'), 'error'); }
}

// ── Renderers ─────────────────────────────────────────────────────────────────

function trackRowHtml(t) {
  const id = t.id;
  return trackCardHtml(
    {artist: t.artist || '', artists: t.artists || [], title: t.title || t.name || '', album: t.album || '', year: t.year, duration: t.duration, cover_url: t.cover_url, format: t.format, bitRate: t.bitRate, bitrate: t.bitrate, quality_verdict: t.quality_verdict, quality_cutoff_hz: t.quality_cutoff_hz},
    {
      rowId: `lib-track-${id}`,
      rowOnclick: `playerPlayById(${id})`,
      menuId: id,
      extraBtns: [
        {label: '▶︎', onclick: `playerPlayById(${id})`, title: tr('Play now'), cls: 'hide-touch'},
        {label: '+', onclick: `playerEnqueueById(${id})`, title: tr('Add to queue')},
      ],
    },
  );
}

function renderTrackList(el, tracks, heading = '') {
  if (!tracks || !tracks.length) {
    el.innerHTML = `<div class="placeholder-msg">${escHtml(heading || tr('No tracks'))}</div>`;
    return;
  }
  const h = heading ? `<div class="lib-section-heading">${escHtml(heading)}</div>` : '';
  el.innerHTML = h + tracks.map(t => trackRowHtml(t)).join('');
  syncLikedHearts(el);
}

// ── Search ────────────────────────────────────────────────────────────────────

let _searchTimer = null;

// Routes by active tab — searching must narrow whatever grid/list is
// currently shown, not always run a track search (previously this always
// hit /api/beets/search and guessed a .lib-track-list to dump results into;
// Albums/Artists have none, so results silently landed in the hidden All
// Tracks pane instead of filtering the tab the user was actually looking at).
function libSearch(query) {
  clearTimeout(_searchTimer);
  const q = query.trim();
  if (_activeLibTab === 'albums')  { _filterAlbumsView(q); return; }
  if (_activeLibTab === 'artists') { _filterArtistsView(q); return; }
  if (_activeLibTab === 'playlists') { _filterPlaylistsView(q); return; }
  if (!q) {
    if (_activeLibTab === 'tracks') loadAllTracks();
    return;
  }
  _searchTimer = setTimeout(() => _doLibSearch(q), 300);
}

async function _doLibSearch(query) {
  try {
    const r = await fetch('/api/beets/search?q=' + encodeURIComponent(query));
    const data = await r.json();
    const tracks = data.songs || [];
    _shownTracks = tracks;
    renderTrackList(document.getElementById('lib-tracks'), tracks, `${tr('Results for "{0}"', query)}`);
  } catch { showToast(tr('Search error'), 'error'); }
}

// ── Delete track ──────────────────────────────────────────────────────────────

async function deleteTrack(id, title) {
  if (!confirm(`Delete "${title}" from library?\nThis will remove the file permanently.`)) return;
  try {
    const r = await fetch(`/api/beets/song/${id}/delete`, {method: 'POST'});
    const res = await r.json();
    if (res.deleted) {
      document.getElementById(`lib-track-${id}`)?.remove();
      showToast(`Deleted: ${title}`, 'success');
      if (typeof _playerRemoveDeletedTrack === 'function') _playerRemoveDeletedTrack(id);
      if (typeof _drawerTabs !== 'undefined') {
        _drawerTabs.forEach(tab => _checkDrawerResultsInLibrary(tab));
      }
    } else {
      showToast(res.error || tr('Delete failed'), 'error');
    }
  } catch {
    showToast(tr('Network error'), 'error');
  }
}

// ── Init ──────────────────────────────────────────────────────────────────────

// ── Soulseek sharing ──────────────────────────────────────────────────────────
// Only the dedicated "Shared" playlist is ever exposed to the network — the
// backend (sharing.py) hardlinks exactly those tracks into slskd's shared
// directory and empties it again when this is switched off.

async function loadSharingStatus() {
  try {
    const r = await fetch('/api/sharing/status');
    _renderSharingStatus(await r.json());
  } catch {}
}

function _renderSharingStatus(s) {
  const toggle = document.getElementById('sharing-toggle');
  const statusEl = document.getElementById('sharing-status');
  const syncBtn = document.getElementById('sharing-sync-btn');
  if (!toggle || !statusEl) return;
  toggle.checked = !!s.enabled;
  statusEl.textContent = s.enabled
    ? `${tr('{0} files shared', s.file_count)}`
    : tr('Off — nothing shared');
  syncBtn?.classList.toggle('hidden', !s.enabled);
}

async function toggleSharing(enabled) {
  const statusEl = document.getElementById('sharing-status');
  if (statusEl) statusEl.textContent = enabled ? tr('Enabling…') : tr('Removing shares…');
  try {
    const r = await fetch('/api/sharing/toggle', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled}),
    });
    const s = await r.json();
    _renderSharingStatus(s);
    if (enabled) loadPlaylists();  // the "Shared" playlist is created on first enable
    showToast(enabled ? tr('Sharing on') : tr('Sharing off — all shares removed'), 'success');
  } catch {
    showToast(tr('Network error'), 'error');
    loadSharingStatus();
  }
}

async function syncSharing() {
  const statusEl = document.getElementById('sharing-status');
  if (statusEl) statusEl.textContent = tr('Syncing…');
  try {
    const r = await fetch('/api/sharing/sync', {method: 'POST'});
    const s = await r.json();
    _renderSharingStatus(s);
    if (s.result?.missing) showToast(`${tr('{0} track(s) missing on disk — skipped', s.result.missing)}`, 'info');
  } catch {
    showToast(tr('Network error'), 'error');
    loadSharingStatus();
  }
}

document.addEventListener('DOMContentLoaded', () => {
  loadAllTracks();
  loadPlaylists();
  loadSharingStatus();
});

// ── Save a playlist for offline playback ─────────────────────────────────────
// Downloads each track in full into the service worker's cache (see
// web/static/sw.js), so the playlist plays with no network at all. Only an
// explicit action ever stores audio — ordinary listening doesn't fill the
// device.

// Saves the ORIGINAL file of each track — no re-encoding, no lower quality —
// into this device's offline cache, one at a time so a slow phone isn't hit with
// a dozen parallel multi-MB downloads and the button can show real progress.
// Tracks already saved are skipped. `btn` (optional) shows the progress.
async function saveTracksOffline(ids, btn = null, idleLabel = tr('⤓ Save offline')) {
  ids = [...new Set((ids || []).filter(Boolean))];
  if (!ids.length) { showToast(tr('Nothing to save'), 'info'); return; }

  const status = await offlineStatus();
  if (status === null) {
    showToast(tr('Offline saving unavailable on this device'), 'error');
    return;
  }
  const have = new Set(status.ids);
  const todo = ids.filter(id => !have.has(id));
  if (!todo.length) { showToast(`${tr('All {0} already saved offline', ids.length)}`, 'success'); return; }

  if (btn) { btn.disabled = true; btn.textContent = `${tr('Saving 0/{0}…', todo.length)}`; }
  let saved = 0, failed = 0;
  for (const id of todo) {
    const res = await offlineSaveTracks([id]);
    if (res && res.saved) saved++; else failed++;
    if (btn) btn.textContent = `${tr('Saving {0}/{1}…', saved + failed, todo.length)}`;
  }
  if (btn) { btn.disabled = false; btn.textContent = idleLabel; }

  const after = await offlineStatus();
  const mb = after ? Math.round(after.bytes / 1048576) : 0;
  let msg = failed ? `${tr('Saved {0}, {1} failed ({2} MB offline)', saved, failed, mb)}`
                   : `${tr('Saved {0} tracks offline ({1} MB)', saved, mb)}`;
  // The oldest saved tracks are dropped when the limit is reached — say so, otherwise
  // a big save silently pushes out what was saved before it.
  if (after && after.bytes > after.maxBytes * 0.95) msg += tr(' — storage limit reached, raise it in Storage & offline');
  showToast(msg, failed || (after && after.bytes > after.maxBytes * 0.95) ? 'info' : 'success');
}

async function savePlaylistOffline() {
  saveTracksOffline(_activePlaylistSongs.map(t => t.id), document.getElementById('pl-offline-btn'));
}

function saveLikedOffline(btn) { saveTracksOffline(_likedSongs.map(t => t.id), btn); }

async function saveAlbumOffline(albumId, btn) {
  try {
    const tracks = await fetch(`/api/beets/album/${albumId}/tracks`).then(r => r.json());
    saveTracksOffline(tracks.map(t => t.id), btn);
  } catch { showToast(tr('Could not load album'), 'error'); }
}

async function saveArtistOffline(name, mbid, btn) {
  try {
    const params = new URLSearchParams({name});
    if (mbid) params.set('mbid', mbid);
    const tracks = await fetch(`/api/library/artist_tracks?${params}`).then(r => r.json());
    saveTracksOffline(tracks.map(t => t.id), btn);
  } catch { showToast(tr('Could not load tracks'), 'error'); }
}
