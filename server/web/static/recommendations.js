// ── Escape helpers (mirrors app.js) ──────────────────────────────────────────
function escHtmlR(s){ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function escAttrR(s){ return String(s||'').replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'); }

// fetch() + JSON that throws on an HTTP error, so a failed request shows
// "Failed to load" instead of rendering the error body as an empty page.
async function _fetchJson(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

async function _postJson(url, body) {
  const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

// ── View history (back navigation) ───────────────────────────────────────────

let _viewHistory = [];

function discoverBack() {
  _viewHistory.pop();
  const prev = _viewHistory[_viewHistory.length - 1];
  if (!prev || prev.type === 'home') {
    _showHome();
  } else {
    _renderInfoView(prev);
    _showInfo();
  }
}

function _showHome() {
  _viewHistory = [{type: 'home'}];
  document.getElementById('view-home').classList.remove('hidden');
  document.getElementById('view-info').classList.add('hidden');
  try { localStorage.removeItem('discover_view'); } catch {}
  loadDiscoverFeed();
}

// ── Home: personal recommendations ───────────────────────────────────────────
// Built server-side (discover_home.py) from one scope: "me" (likes,
// playlists, downloads, plays), the whole library, or one playlist. The last
// feed per scope is kept in memory and localStorage, so returning to the tab
// shows it at once and the network only refreshes it. "New picks" draws a
// different set of seed artists; otherwise the picks stay put for the day.

const _HOME_STATE_KEY = 'discover_home_state';
const _HOME_FEED_KEY  = 'discover_home_feed:';
const _homeFeeds = {};      // `${scope}|${seed}` → feed
let _homeReq = 0;
let _homeShown = null;      // key + built_at of what's on screen

function _homeState() {
  let s = {};
  try { s = JSON.parse(localStorage.getItem(_HOME_STATE_KEY) || '{}') || {}; } catch {}
  const today = new Date().toDateString();
  if (s.day !== today) { s.seed = null; s.day = today; }   // a new day, new picks
  s.scope = s.scope || 'me';
  return s;
}
function _saveHomeState(s) { try { localStorage.setItem(_HOME_STATE_KEY, JSON.stringify(s)); } catch {} }
function _homeKey(s) { return `${s.scope}|${s.seed ?? ''}`; }

function _cachedHomeFeed(s) {
  const k = _homeKey(s);
  if (_homeFeeds[k]) return _homeFeeds[k];
  try {
    const v = JSON.parse(localStorage.getItem(_HOME_FEED_KEY + s.scope) || 'null');
    if (v && v.key === k) return (_homeFeeds[k] = v.feed);
  } catch {}
  return null;
}

async function loadDiscoverFeed({force = false} = {}) {
  const el = document.getElementById('discover-feed');
  if (!el) return;
  const s = _homeState();
  const key = _homeKey(s);
  const cached = _cachedHomeFeed(s);
  _renderHomeScopes(s, cached);
  if (cached && !force) _renderHome(cached, key);
  else if (!cached || force) { _homeShown = null; el.innerHTML = _homeSkeleton(); }

  const req = ++_homeReq;
  const p = new URLSearchParams({scope: s.scope});
  if (s.seed != null) p.set('seed', s.seed);
  if (force) p.set('refresh', '1');
  try {
    const r = await fetch('/api/discover/home?' + p);
    const feed = await r.json();
    if (!r.ok) throw new Error(feed.error || 'failed');
    _homeFeeds[key] = feed;
    try { localStorage.setItem(_HOME_FEED_KEY + s.scope, JSON.stringify({key, feed})); } catch {}
    if (req !== _homeReq || !document.getElementById('discover-feed')) return;
    _renderHomeScopes(s, feed);
    if (_homeShown !== key + feed.built_at) _renderHome(feed, key);
  } catch {
    if (req !== _homeReq) return;
    if (!_homeShown) {
      const el2 = document.getElementById('discover-feed');
      if (el2) el2.innerHTML = `<div class="disc-msg">${tr('Couldn\'t load recommendations.')}
        <button class="btn btn-ghost btn-sm" onclick="loadDiscoverFeed()">${tr('Try again')}</button></div>`;
    }
  }
}

function discoverHomeScope(scope) {
  const s = _homeState();
  if (s.scope === scope) return;
  s.scope = scope;
  _saveHomeState(s);
  loadDiscoverFeed();
}

function discoverHomeRefresh() {
  const s = _homeState();
  s.seed = Math.floor(Math.random() * 1e9);
  _saveHomeState(s);
  loadDiscoverFeed({force: true});
}

function _renderHomeScopes(s, feed) {
  const el = document.getElementById('disc-scope');
  if (!el) return;
  const pls = feed?.playlists || _homeScopePlaylists || [];
  if (feed?.playlists) _homeScopePlaylists = feed.playlists;
  const chip = (scope, label, title = '') =>
    `<button class="disc-scope-chip${s.scope === scope ? ' active' : ''}" title="${escAttrR(title)}"
             onclick="discoverHomeScope(${escAttrR(JSON.stringify(scope))})">${escHtmlR(label)}</button>`;
  el.innerHTML =
    chip('me', tr('For you'), tr('Your likes, playlists, downloads and plays')) +
    chip('library', tr('Whole library'), tr('Everything in the library')) +
    pls.map(p => chip('pl:' + p.id, '♫ ' + p.name, `${tr('Playlist · {0} tracks', p.count)}`)).join('');
  const basis = document.getElementById('disc-home-basis');
  if (basis) {
    if (!feed) { basis.innerHTML = ''; return; }
    const src = feed.fallback
      ? tr('Nothing liked, saved or played yet — picks are based on the whole library')
      : s.scope === 'me' ? tr('Based on your likes, playlists, downloads and plays')
      : s.scope === 'library' ? tr('Based on the whole library')
      : tr('Based on this playlist');
    const seeds = (feed.seeds || []).map(a =>
      `<button class="disc-basis-artist" onclick="discoverShowArtist(${escAttrR(JSON.stringify(a.name))})">${escHtmlR(a.name)}</button>`).join('');
    basis.innerHTML = `<span>${src}${seeds ? ':' : ''}</span>${seeds}`;
  }
}
let _homeScopePlaylists = null;

function _homeSkeleton() {
  const shelf = (n, cls) => `<div class="disc-shelf">${Array(n).fill(`<div class="${cls} skel"><div class="skel-box"></div><div class="skel-line"></div><div class="skel-line short"></div></div>`).join('')}</div>`;
  return `<div class="disc-home-sec"><div class="disc-sec-head"><div class="skel-line" style="width:140px;height:16px"></div></div>${shelf(8, 'disc-tcard')}</div>
          <div class="disc-home-sec"><div class="disc-sec-head"><div class="skel-line" style="width:180px;height:16px"></div></div>${shelf(8, 'disc-acard')}</div>`;
}

function _relDate(iso) {
  if (!iso) return '';
  const d = new Date(iso + 'T00:00:00');
  const days = Math.round((Date.now() - d) / 86400000);
  if (days < 0) return 'upcoming';
  if (days === 0) return 'today';
  if (days < 7) return `${tr('{0}d ago', days)}`;
  if (days < 35) return `${tr('{0}w ago', Math.round(days / 7))}`;
  return d.toLocaleDateString(undefined, {month: 'short', day: 'numeric'});
}

function _homeTrackCard(t) {
  const a = JSON.stringify(t.artist), ti = JSON.stringify(t.title), al = JSON.stringify(t.album || '');
  return `
    <div class="disc-tcard">
      <div class="disc-tcard-cover" onclick="discoverShowTrack(${escAttrR(a)},${escAttrR(ti)})">
        ${t.cover_url ? `<img src="${escHtmlR(t.cover_url)}" alt="" loading="lazy">` : '<div class="disc-ph">♪</div>'}
        <button class="disc-tcard-play preview-btn" title="${tr('Preview')}"
                onclick="event.stopPropagation();previewTrack(${escAttrR(a)},${escAttrR(ti)},${escAttrR(al)},this)">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><polygon points="7 4 20 12 7 20 7 4"/></svg>
        </button>
        <button class="disc-tcard-dl" title="${tr('Download')}"
                onclick="event.stopPropagation();drawerSearch(${escAttrR(JSON.stringify({artist: t.artist, title: t.title}))})">↓</button>
      </div>
      <div class="disc-card-title" title="${escAttrR(t.title)}">${escHtmlR(t.title)}</div>
      <div class="disc-card-sub"><a onclick="discoverShowArtist(${escAttrR(a)})">${escHtmlR(t.artist)}</a></div>
      ${t.reason ? `<div class="disc-card-why">${escHtmlR(t.reason)}</div>` : ''}
    </div>`;
}

function _homeSectionHtml(sec, si) {
  const head = (extra = '') => `
    <div class="disc-sec-head">
      <div><h3>${escHtmlR(sec.title)}</h3>${sec.subtitle ? `<div class="disc-sec-sub">${escHtmlR(sec.subtitle)}</div>` : ''}</div>
      ${extra}
    </div>`;
  if (sec.kind === 'tracks' && sec.id === 'chart') {
    return `<div class="disc-home-sec">${head()}
      <div class="info-track-list disc-chart" id="home-chart">${sec.items.map((t, i) => trackCardHtml(
        {title: t.title, artist: t.artist, album: t.album, duration: t.duration, cover_url: t.cover_url},
        {rowId: `home-chart-${i}`, showPreview: true, badge: "",
         rowOnclick: `discoverShowTrack(${escAttrR(JSON.stringify(t.artist))},${escAttrR(JSON.stringify(t.title))})`,
         extraBtns: [{label: '↓', onclick: `drawerSearch(${escAttrR(JSON.stringify({artist: t.artist, title: t.title}))})`}]},
      )).join('')}</div>
      ${sec.items.length > 10 ? `<button class="btn btn-ghost btn-sm disc-more-btn" onclick="this.previousElementSibling.classList.add('open');this.remove()">${tr('Show all {0}', sec.items.length)}</button>` : ''}
    </div>`;
  }
  if (sec.kind === 'tracks') {
    return `<div class="disc-home-sec">${head()}<div class="disc-shelf">${sec.items.map(_homeTrackCard).join('')}</div></div>`;
  }
  if (sec.kind === 'artists') {
    return `<div class="disc-home-sec">${head()}<div class="disc-shelf">${sec.items.map(a => `
      <div class="disc-acard" onclick="discoverShowArtist(${escAttrR(JSON.stringify(a.name))})">
        ${a.image_url ? `<img src="${escHtmlR(a.image_url)}" alt="" loading="lazy">` : '<div class="disc-ph round">♪</div>'}
        <div class="disc-card-title">${escHtmlR(a.name)}</div>
        ${a.because?.length ? `<div class="disc-card-why">${tr('Like {0}', escHtmlR(a.because.slice(0, 2).join(', ')))}</div>` : ''}
      </div>`).join('')}</div></div>`;
  }
  if (sec.kind === 'albums') {
    return `<div class="disc-home-sec">${head()}<div class="disc-shelf">${sec.items.map(al => {
      const a = escAttrR(JSON.stringify(al.artist)), n = escAttrR(JSON.stringify(al.name));
      return `
      <div class="disc-tcard" onclick="discoverShowAlbum(${a},${n},${Number(al.deezer_id) || null})">
        <div class="disc-tcard-cover">
          ${al.image_url ? `<img src="${escHtmlR(al.image_url)}" alt="" loading="lazy">` : '<div class="disc-ph">♪</div>'}
          ${al.record_type && al.record_type !== 'album' ? `<span class="disc-type">${escHtmlR(al.record_type)}</span>` : ''}
          <button class="disc-tcard-dl" title="${tr('Download album')}"
                  onclick="event.stopPropagation();drawerAlbumSearch(${a},${n})">↓</button>
        </div>
        <div class="disc-card-title" title="${escAttrR(al.name)}">${escHtmlR(al.name)}</div>
        <div class="disc-card-sub">${al.liked ? '<span class="disc-liked">♥</span> ' : ''}${escHtmlR(al.artist)}</div>
        <div class="disc-card-why">${_relDate(al.release_date)}</div>
      </div>`;
    }).join('')}</div></div>`;
  }
  if (sec.kind === 'library') {
    return `<div class="disc-home-sec">${head(`<button class="btn btn-ghost btn-sm" onclick="discoverHomePlayLibrary(${si})">${tr('▶︎ Play all')}</button>`)}
      <div class="info-track-list">${sec.items.map(t => trackCardHtml(
        {title: t.title, artist: t.artist, album: t.album, cover_url: `/api/cover/${t.id}`},
        {menuId: t.id, rowOnclick: `playerPlayById(${t.id})`,
         extraBtns: [{label: '+', onclick: `playerEnqueueById(${t.id})`}]},
      )).join('')}</div></div>`;
  }
  return '';
}

let _homeRendered = null;
function _renderHome(feed, key) {
  const el = document.getElementById('discover-feed');
  if (!el) return;
  _homeRendered = feed;
  _homeShown = key + feed.built_at;
  if (!feed.sections?.length) {
    el.innerHTML = `<div class="disc-msg">${feed.profile?.artists
      ? tr('No recommendations found for these artists.')
      : tr('Nothing here yet — like some tracks, make a playlist or download music, and picks will show up.')}</div>`;
    return;
  }
  const parts = feed.sections.map(_homeSectionHtml);
  // New releases load on their own (a slower, background-scanned list) and
  // sit right after the mix.
  parts.splice(Math.min(1, parts.length), 0, '<div id="home-releases"></div><div id="home-moods"></div>');
  el.innerHTML = parts.join('');
  _loadHomeReleases();
  _loadHomeMoods();
  const chart = feed.sections.find(s => s.id === 'chart');
  if (chart) _checkTracksInLibrary('home-chart-', '', chart.items);
}

const _homeReleases = {};   // scope → {items, ...}
let _homeRelReq = 0;

function _renderHomeReleases(d) {
  const el = document.getElementById('home-releases');
  if (!el) return;
  if (!d) {
    el.innerHTML = `<div class="disc-home-sec"><div class="disc-sec-head"><div><h3>${tr('New releases')}</h3>
      <div class="disc-sec-sub">${tr('Checking every artist in your library…')}</div></div></div>
      <div class="disc-shelf">${Array(6).fill('<div class="disc-tcard skel"><div class="skel-box"></div><div class="skel-line"></div><div class="skel-line short"></div></div>').join('')}</div></div>`;
    return;
  }
  if (!d.items?.length) { el.innerHTML = ''; return; }
  const sec = {kind: 'albums', title: tr('New releases'),
               subtitle: tr('From artists in your library · last 6 months') + (d.items.some(r => r.liked) ? ' · ♥ = artists you liked' : ''),
               items: d.items};
  el.innerHTML = _homeSectionHtml(sec, -1);
}

async function _loadHomeReleases() {
  const scope = _homeState().scope;
  let cached = _homeReleases[scope];
  if (!cached) try { cached = JSON.parse(localStorage.getItem('discover_home_rel:' + scope) || 'null'); } catch {}
  _renderHomeReleases(cached);
  const req = ++_homeRelReq;
  try {
    const r = await fetch('/api/discover/releases?scope=' + encodeURIComponent(scope));
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    _homeReleases[scope] = d;
    try { localStorage.setItem('discover_home_rel:' + scope, JSON.stringify(d)); } catch {}
    if (req === _homeRelReq && _homeState().scope === scope) _renderHomeReleases(d);
  } catch {
    if (req === _homeRelReq && !cached) { const el = document.getElementById('home-releases'); if (el) el.innerHTML = ''; }
  }
}

// ── Moods: playlists from the library by how it sounds (moods.py) ──
let _homeMoods = null, _homeMood = null;
const _MOOD_COLORS = {yours: '#fdf6e3', calm: '#7fb8c9', happy: '#f6f276', sad: '#9aa9c4', energy: '#e46a87', party: '#f2a65a', dark: '#4a3428'};

async function _loadHomeMoods() {
  try {
    const d = await (await fetch('/api/moods')).json();
    _homeMoods = d.moods || [];
  } catch { _homeMoods = []; }
  _renderHomeMoods();
}

function _renderHomeMoods() {
  const el = document.getElementById('home-moods');
  if (!el) return;
  if (!_homeMoods?.length) { el.innerHTML = ''; return; }
  const cur = _homeMoods.find(m => m.id === _homeMood);
  el.innerHTML = `<div class="disc-home-sec">
    <div class="disc-sec-head"><div><h3>${tr('Moods')}</h3>
      <div class="disc-sec-sub">${tr('From your library, by how it sounds')}</div></div></div>
    <div class="mood-cards">${_homeMoods.map(m => `
      <button class="mood-card${m.id === _homeMood ? ' active' : ''}" style="--mood:${_MOOD_COLORS[m.id.split('-')[0]] || 'var(--pink)'}"
              onclick="discoverPickMood('${m.id}')">
        <span class="mood-card-title">${escHtmlR(m.title)}</span>
        <span class="mood-card-sub">${escHtmlR(m.subtitle)} · ${m.items.length}</span>
      </button>`).join('')}</div>
    ${cur ? `<div class="mood-actions">
        <button class="btn btn-primary btn-sm" onclick="discoverPlayMood()">${tr('▶︎ Play all')}</button>
        <button class="btn btn-ghost btn-sm" onclick="discoverSaveMood(this)">${tr('Save as playlist')}</button></div>
      <div class="info-track-list">${cur.items.map(t => trackCardHtml(
        {title: t.title, artist: t.artist, album: t.album, cover_url: `/api/cover/${t.id}`},
        {menuId: t.id, rowOnclick: `playerPlayById(${t.id})`,
         extraBtns: [{label: '+', onclick: `playerEnqueueById(${t.id})`}]},
      )).join('')}</div>` : ''}
  </div>`;
}

function discoverPickMood(id) {
  _homeMood = _homeMood === id ? null : id;
  _renderHomeMoods();
}

async function discoverPlayMood() {
  const m = _homeMoods?.find(x => x.id === _homeMood);
  if (!m) return;
  const songs = (await Promise.all(m.items.map(t => _fetchSong(t.id)))).filter(Boolean);
  if (songs.length) playerPlayTracks(songs);
}

async function discoverSaveMood(btn) {
  const m = _homeMoods?.find(x => x.id === _homeMood);
  if (!m) return;
  btn.disabled = true;
  try {
    const r = await fetch('/api/library/playlists', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                   body: JSON.stringify({name: `${m.title} mood`})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    await fetch(`/api/library/playlists/${d.id}/tracks`, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                         body: JSON.stringify({song_ids: m.items.map(t => t.id)})});
    btn.textContent = tr('Saved ✓');
  } catch { btn.disabled = false; btn.textContent = tr('Could not save'); }
}

async function discoverHomePlayLibrary(si) {
  const sec = _homeRendered?.sections?.[si];
  if (!sec) return;
  const songs = (await Promise.all(sec.items.map(t => _fetchSong(t.id)))).filter(Boolean);
  if (songs.length) playerPlayTracks(songs);
}

// Tapping Discover in the nav while already on Discover goes back to the
// home feed (the first tap, from another page, restores where you were).
// Capture phase, so it runs before the SPA link interceptor in app.js.
function discoverGoHome() {
  const inp = document.getElementById('discover-search-input');
  if (inp) { inp.value = ''; inp.blur(); }
  _discoverCloseSuggest();
  const onHome = !document.getElementById('view-home')?.classList.contains('hidden');
  if (!onHome) _showHome();
  document.querySelector('.discover-content')?.scrollTo({top: 0, behavior: onHome ? 'smooth' : 'auto'});
}

document.addEventListener('click', e => {
  const a = e.target.closest?.('a.nav-link[href="/recommendations"]');
  if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  if (location.pathname !== '/recommendations' || !document.getElementById('view-home')) return;
  e.preventDefault();
  e.stopPropagation();
  if (location.search) history.replaceState(history.state, '', '/recommendations');
  discoverGoHome();
}, true);

function _showInfo() {
  document.getElementById('view-home').classList.add('hidden');
  document.getElementById('view-info').classList.remove('hidden');
}

function _setLoading() {
  _showInfo();
  document.getElementById('view-info-body').innerHTML =
    '<div class="disc-spinner"><div class="spinner"></div></div>';
}

function _saveDiscoverView(entry) {
  try { localStorage.setItem('discover_view', JSON.stringify({
    type: entry.type, name: entry.name||'',
    artist: entry.artist||'', album: entry.album||'', title: entry.title||'',
    q: entry.q||'', tab: entry.tab||'', dz: entry.deezerId||null, id: entry.id||null,
  })); } catch {}
}

// Returns true when it navigated to a saved view, false when there was
// none — initDiscover() uses this to decide whether the home feed should
// load instead.
function _restoreDiscoverView() {
  try {
    const v = JSON.parse(localStorage.getItem('discover_view') || 'null');
    if (!v) return false;
    if (v.type === 'artist')  discoverShowArtist(v.name || v.artist);
    else if (v.type === 'album')   discoverShowAlbum(v.artist, v.album, v.dz || null);
    else if (v.type === 'track')   discoverShowTrack(v.artist, v.title);
    else if (v.type === 'similar') discoverShowSimilar(v.artist, v.title, v.id);
    else if (v.type === 'all_tracks') discoverShowAllTracks(v.artist);
    else if (v.type === 'all_albums') discoverShowAllAlbums(v.artist);
    else if (v.type === 'search' && v.q) discoverShowSearch(v.q, v.tab || null);
    else return false;
    return true;
  } catch { return false; }
}

// ── Artist view ───────────────────────────────────────────────────────────────

async function discoverShowArtist(name) {
  const entry = {type: 'artist', name};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  try {
    entry.data = await _fetchJson(`/api/artist/${encodeURIComponent(name)}`);
    _renderInfoView(entry);
    _artistBlockButtons(entry.data?.info?.name || name);
  } catch {
    document.getElementById('view-info-body').innerHTML = '<div class="disc-msg">' + tr('Failed to load artist') + '</div>';
  }
}

// At the foot of an artist's page: hide for me, and for the admin block for
// everyone (artist_blocks.py). Undone from Hidden artists in the account menu.
function _artistBlockButtons(name) {
  const body = document.getElementById('view-info-body');
  if (!body) return;
  const row = document.createElement('div');
  row.className = 'disc-block-row';
  row.style.cssText = 'display:flex;gap:8px;justify-content:center;margin:24px 0';
  const add = (label, url, key) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn btn-sm';
    b.textContent = label;
    b.onclick = async () => {
      if (!confirm(key === 'blocked' ? tr('Block {0} for everyone?', name) : tr('Hide {0}?', name))) return;
      await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({name, [key]: true})});
      history.back();
    };
    row.appendChild(b);
  };
  add(tr('Hide artist'), '/api/artists/hide', 'hidden');
  if (document.body.dataset.admin === '1') add(tr('Block for everyone'), '/api/artists/block', 'blocked');
  body.appendChild(row);
}

// ── Album view ────────────────────────────────────────────────────────────────

async function discoverShowAlbum(artist, album, deezerId = null) {
  const entry = {type: 'album', artist, album, deezerId};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  try {
    const idParam = deezerId ? `&dz=${encodeURIComponent(deezerId)}` : '';
    entry.data = await _fetchJson(`/api/album/tracks?artist=${encodeURIComponent(artist)}&album=${encodeURIComponent(album)}${idParam}`);
    _renderInfoView(entry);
  } catch {
    document.getElementById('view-info-body').innerHTML = '<div class="disc-msg">' + tr('Failed to load album') + '</div>';
  }
}

// ── Track view ────────────────────────────────────────────────────────────────

async function discoverShowTrack(artist, title) {
  const entry = {type: 'track', artist, title};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  try {
    entry.data = await fetch(`/api/track/info?artist=${encodeURIComponent(artist)}&title=${encodeURIComponent(title)}`).then(r => r.json());
    _renderInfoView(entry);
  } catch {
    document.getElementById('view-info-body').innerHTML = '<div class="disc-msg">' + tr('Failed to load track') + '</div>';
  }
}

// ── Similar tracks view ───────────────────────────────────────────────────────

let _similarMine = [];
let _similarName = '';

/** The library's similar tracks as a new playlist, named like the app does. */
async function _similarSavePlaylist(btn) {
  if (!_similarMine.length) return;
  const name = prompt(tr('Playlist name:'), _similarName);
  if (!name?.trim()) return;
  btn.disabled = true;
  try {
    const r = await fetch('/api/library/playlists', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name.trim()}),
    });
    if (!r.ok) throw new Error();
    const pl = await r.json();
    const a = await fetch(`/api/library/playlists/${encodeURIComponent(pl.id)}/tracks`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({song_ids: _similarMine.map(t => t.id)}),
    });
    if (!a.ok) throw new Error();
    showToast(`${tr('Saved “{0}”', name.trim())}`, 'success');
  } catch {
    showToast('Couldn\'t save the playlist', 'error');
  } finally {
    btn.disabled = false;
  }
}

async function discoverShowSimilar(artist, title, id) {
  const entry = {type: 'similar', artist, title, id: id || null};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  try {
    // From the library too when the track is in it (as in the app): a list to
    // play or keep as a playlist.
    const [tracks, mine] = await Promise.all([
      fetch(`/api/recommendations/track?artist=${encodeURIComponent(artist)}&title=${encodeURIComponent(title)}&limit=30`)
        .then(r => r.json()),
      id ? fetch(`/api/library/songs/${encodeURIComponent(id)}/similar?limit=40`)
             .then(r => r.ok ? r.json() : []).catch(() => []) : Promise.resolve([]),
    ]);
    entry.data = {tracks, mine: Array.isArray(mine) ? mine : []};
    _renderInfoView(entry);
  } catch {
    document.getElementById('view-info-body').innerHTML = '<div class="disc-msg">' + tr('Failed to load') + '</div>';
  }
}

// ── Full artist catalog (paginated) ──────────────────────────────────────────
// The artist page only previews the first few of each; these views page
// through the whole catalog. The server caches the full list per artist, so
// each extra page is a slice, not another upstream call.

const _CATALOG_PAGE = 30;

async function discoverShowAllTracks(artist) {
  const entry = {type: 'all_tracks', artist, items: [], total: 0};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  await _loadCatalogPage(entry);
  _renderInfoView(entry);
}

async function discoverShowAllAlbums(artist) {
  const entry = {type: 'all_albums', artist, items: [], total: 0};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  await _loadCatalogPage(entry);
  _renderInfoView(entry);
}

async function _loadCatalogPage(entry) {
  const kind = entry.type === 'all_tracks' ? 'tracks' : 'albums';
  entry.loading = true;
  try {
    const d = await _fetchJson(
      `/api/artist/${encodeURIComponent(entry.artist)}/${kind}` +
      `?offset=${entry.items.length}&limit=${_CATALOG_PAGE}`
    );
    entry.items = entry.items.concat(d.items || []);
    entry.total = d.total || entry.items.length;
    entry.error = false;
  } catch {
    entry.error = true;
  }
  entry.loading = false;
}

// Expand an album's tracks inline, underneath its row in the grid, so several
// albums can be skimmed without leaving the list and coming back each time.
// The panel is inserted after the LAST card sharing the clicked card's
// offsetTop — i.e. after the whole visual row — otherwise a full-width panel
// dropped straight after the card would split that row in half.
// Both album grids (the artist page preview and the full "Show all" list)
// expand in place; only the panel's "Open" button goes to the full-screen
// album view.
const _ALBUM_GRIDS = {
  all_albums: {gridId: 'all-albums-grid',    albums: e => e.items,                  artist: e => e.artist},
  artist:     {gridId: 'artist-albums-grid', albums: e => e.data?.top_albums || [], artist: e => e.data?.info?.name || e.name},
};

async function discoverToggleAlbumTracks(idx) {
  const entry = _viewHistory[_viewHistory.length - 1];
  const cfg = entry && _ALBUM_GRIDS[entry.type];
  if (!cfg) return;
  const grid = document.getElementById(cfg.gridId);
  const card = grid?.querySelector(`.artist-album-card[data-album-idx="${idx}"]`);
  if (!grid || !card) return;

  const wasOpen = grid.querySelector(`.album-tracks-panel[data-for="${idx}"]`);
  // Only one panel open at a time — the grid stays readable, and reopening
  // is instant anyway since the fetched tracks are cached on the entry.
  grid.querySelectorAll('.album-tracks-panel').forEach(el => el.remove());
  grid.querySelectorAll('.artist-album-card.expanded').forEach(c => c.classList.remove('expanded'));
  if (wasOpen) { entry._openAlbum = null; return; }   // clicking the open album closes it

  const albums = cfg.albums(entry);
  const album = albums[idx];
  if (!album) return;
  const artistName = cfg.artist(entry);
  const panel = document.createElement('div');
  panel.className = 'album-tracks-panel';
  panel.dataset.for = idx;
  panel.innerHTML = '<div class="disc-spinner"><div class="spinner"></div></div>';

  // Row detection has to happen after the removals above, since those change
  // the layout the offsets are read from.
  const cards = Array.from(grid.querySelectorAll('.artist-album-card'));
  const top = card.offsetTop;
  const rowEnd = cards.filter(c => c.offsetTop === top).pop() || card;
  rowEnd.insertAdjacentElement('afterend', panel);
  card.classList.add('expanded');
  entry._openAlbum = idx;

  entry._albumTracks = entry._albumTracks || {};
  let data = entry._albumTracks[idx];
  if (!data) {
    try {
      const idParam = album.deezer_id ? `&dz=${encodeURIComponent(album.deezer_id)}` : '';
      data = await _fetchJson(
        `/api/album/tracks?artist=${encodeURIComponent(artistName)}&album=${encodeURIComponent(album.name)}${idParam}`
      );
      entry._albumTracks[idx] = data;
    } catch {
      panel.innerHTML = '<div class="disc-msg">' + tr('Failed to load album') + '</div>';
      return;
    }
  }
  // The panel can be closed (or the view replaced) while the fetch is in
  // flight — don't write into a detached node.
  if (!panel.isConnected) return;

  const tracks = data.tracks || [];
  const artist = data.artist || artistName;
  const name   = data.name   || album.name;
  const aJ = escAttrR(JSON.stringify(artist));
  const nJ = escAttrR(JSON.stringify(name));
  panel.innerHTML = `
    <div class="album-panel-head">
      <div class="album-panel-title">
        <strong>${escHtmlR(name)}</strong>
        <span class="disc-count">${tracks.length} tracks</span>
      </div>
      <div class="album-panel-actions">
        <button class="btn btn-primary btn-sm" onclick="drawerAlbumSearch(${aJ},${nJ})">${tr('↓ Album')}</button>
        <button class="btn btn-ghost btn-sm" onclick="discoverShowAlbum(${aJ},${nJ},${Number(album.deezer_id)||null})">${tr('Open')}</button>
      </div>
    </div>
    ${tracks.length
      ? `<div class="info-track-list">${tracks.map((t, i) =>
          _catalogTrackCard(t, `exp-${idx}-${i}`, {artist, album: name, cover_url: data.image_url})).join('')}</div>`
      : '<div class="disc-msg">' + tr('No tracks listed for this album') + '</div>'}`;
  if (tracks.length) _checkTracksInLibrary(`exp-${idx}-`, artist, tracks);
}

async function discoverLoadMore() {
  const entry = _viewHistory[_viewHistory.length - 1];
  if (!entry || entry.loading || entry.items.length >= entry.total) return;
  const reopen = entry._openAlbum;
  await _loadCatalogPage(entry);
  _renderInfoView(entry);
  // _renderInfoView rebuilds the grid, dropping any expanded panel. Since
  // more pages load from scrolling — which is what you're doing while
  // reading an open album — restore it. Its tracks are already cached, so
  // this is instant and makes no new request.
  if (reopen != null && entry.type === 'all_albums') {
    entry._openAlbum = null;
    discoverToggleAlbumTracks(reopen);
  }
}

// Auto-load when the sentinel scrolls into view, so the list feels endless
// while still only ever holding what's been scrolled to. The button stays as
// a visible, tappable fallback.
function _observeLoadMore(onMore = discoverLoadMore) {
  const el = document.getElementById('disc-load-more');
  if (!el || !('IntersectionObserver' in window)) return;
  const io = new IntersectionObserver(entries => {
    if (entries.some(e => e.isIntersecting)) { io.disconnect(); onMore(); }
  }, {rootMargin: '200px'});
  io.observe(el);
}

// ── Search results (Enter / "all results") ───────────────────────────────────
// The dropdown under the search box only shows a handful of matches; this
// view shows them all, split into Tracks / Artists / Albums tabs so artists
// are never mixed in with tracks. Each tab loads and pages on its own.

const _SEARCH_KINDS = ['tracks', 'artists', 'albums'];
const _SEARCH_LABELS = {tracks: tr('Tracks'), artists: tr('Artists'), albums: tr('Albums')};
const _SEARCH_PAGE = 50;

const _normQ = s => (s || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();

async function discoverShowSearch(q, tab = null) {
  q = (q || '').trim();
  if (q.length < 2) return;
  const entry = {type: 'search', q, tab, kinds: {}};
  for (const k of _SEARCH_KINDS) entry.kinds[k] = {items: [], total: 0, loading: true};
  _viewHistory.push(entry);
  _saveDiscoverView(entry);
  _setLoading();
  const loads = _SEARCH_KINDS.map(k => _loadSearchKind(entry, k));
  // Pick the starting tab once artists + tracks are in: a query that names an
  // artist opens on Artists, anything else on Tracks. Albums render whenever
  // they arrive.
  await Promise.all(loads.slice(0, 2));
  if (!entry.tab) {
    const nq = _normQ(q);
    const artistHit = entry.kinds.artists.items.some(a => _normQ(a.name) === nq);
    // "supernatural ost" asks for an album.
    const ost = /(^|\s)(ost|o\.s\.t\.?|sound\s?tracks?|саундтрек\S*)(\s|$)/i.test(q);
    entry.tab = ost ? 'albums' : artistHit || !entry.kinds.tracks.items.length ? 'artists' : 'tracks';
  }
  if (_currentEntry() === entry) _renderInfoView(entry);
  loads[2].then(() => {
    if (_currentEntry() !== entry) return;
    _renderSearchTabs(entry);
    if (entry.tab === 'albums') _renderSearchBody(entry);
  });
}

function _currentEntry() { return _viewHistory[_viewHistory.length - 1]; }

async function _loadSearchKind(entry, kind) {
  const st = entry.kinds[kind];
  st.loading = true;
  try {
    const from = st.next || 0;
    const d = await _fetchJson(`/api/search/catalog?type=${kind}&offset=${from}` +
                               `&limit=${_SEARCH_PAGE}&q=${encodeURIComponent(entry.q)}`);
    const page = d.items || [];
    if (!from) st.blocked = !!d.blocked;
    st.items = st.items.concat(page);
    // Artists whose country is still being checked are left out: ask for
    // the first page again in a moment, they come in once known.
    if (!from && d.checking) setTimeout(() => _recheckSearch(entry, kind, 1), 3000);
    // The server leaves blocked artists out, so a page can be shorter than
    // asked: paging goes by next_offset, not by how many items are shown.
    st.next = d.next_offset ?? (from + page.length);
    st.total = Math.max(d.total || 0, st.next);
    // An empty page (before filtering) is the end, whatever `total` claims.
    st.more = st.next > from && st.next < st.total;
    st.error = false;
  } catch {
    st.error = true;
    st.more = false;
  }
  st.loading = false;
}

async function _recheckSearch(entry, kind, attempt) {
  const st = entry.kinds[kind];
  if (_currentEntry() !== entry || st.next > _SEARCH_PAGE) return;   // gone, or paged on meanwhile
  const final = attempt >= 2;   // the last ask shows unchecked Latin artists rather than nothing
  let d;
  try {
    d = await _fetchJson(`/api/search/catalog?type=${kind}&offset=0&limit=${_SEARCH_PAGE}` +
                         `&q=${encodeURIComponent(entry.q)}${final ? '&final=1' : ''}`);
  } catch { return; }
  if (_currentEntry() !== entry || st.next > _SEARCH_PAGE) return;
  st.items = d.items || [];
  st.blocked = !!d.blocked;
  st.next = d.next_offset ?? st.items.length;
  st.total = Math.max(d.total || 0, st.next);
  st.more = st.next > 0 && st.next < st.total;
  _renderSearchTabs(entry);
  if (entry.tab === kind) _renderSearchBody(entry);
  if (d.checking && !final) setTimeout(() => _recheckSearch(entry, kind, attempt + 1), 3000);
}

function discoverSearchTab(kind) {
  const entry = _currentEntry();
  if (entry?.type !== 'search' || entry.tab === kind) return;
  entry.tab = kind;
  _saveDiscoverView(entry);
  _renderInfoView(entry);
  document.querySelector('.discover-content')?.scrollTo({top: 0});
}

async function discoverSearchMore() {
  const entry = _currentEntry();
  if (entry?.type !== 'search') return;
  const st = entry.kinds[entry.tab];
  if (!st || st.loading || !st.more) return;
  const kind = entry.tab;
  st.loading = true;
  _renderSearchMore(entry);
  await _loadSearchKind(entry, kind);
  if (_currentEntry() !== entry) return;
  _renderSearchTabs(entry);
  if (entry.tab === kind) _renderSearchBody(entry);
}

function _renderSearchTabs(entry) {
  const el = document.getElementById('disc-search-tabs');
  if (!el) return;
  el.innerHTML = _SEARCH_KINDS.map(k => {
    const st = entry.kinds[k];
    const n = st.loading && !st.items.length ? '…' : _fmtCount(st.total || st.items.length);
    return `<button class="disc-tab${entry.tab === k ? ' active' : ''}" role="tab"
              aria-selected="${entry.tab === k}" onclick="discoverSearchTab('${k}')">
              ${_SEARCH_LABELS[k]} <span class="disc-tab-count">${n}</span></button>`;
  }).join('');
}

function _fmtCount(n) {
  return n >= 1000 ? (n >= 10000 ? Math.round(n / 1000) : (n / 1000).toFixed(1).replace(/\.0$/, '')) + 'k' : String(n);
}

function _renderSearchMore(entry) {
  const el = document.getElementById('disc-load-more');
  if (el) el.innerHTML = '<div class="spinner spinner-sm"></div>';
}

function _renderSearchBody(entry) {
  const el = document.getElementById('disc-search-body');
  if (!el) return;
  const kind = entry.tab;
  const st = entry.kinds[kind];
  if (st.loading && !st.items.length) {
    el.innerHTML = '<div class="disc-spinner"><div class="spinner"></div></div>';
    return;
  }
  if (st.error && !st.items.length) {
    el.innerHTML = '<div class="disc-msg">' + tr('Search failed') + '</div>';
    return;
  }
  // What was searched for is from a blocked country (the server says so).
  const notice = st.blocked ? `<div class="disc-blocked-banner"><b>${tr('Looks like what you\'re looking for is blocked here.')}</b>
    ${document.body.dataset.admin ? '<a href="/settings#st-discover">' + tr('Blocked countries are in Settings →') + '</a>' : ''}</div>` : '';
  if (!st.items.length) {
    el.innerHTML = notice || `<div class="disc-msg">${tr('No {0} found', _SEARCH_LABELS[kind].toLowerCase())}</div>`;
    return;
  }
  let list = '';
  if (kind === 'tracks') {
    list = `<div class="info-track-list">${st.items.map((t, i) => _catalogTrackCard(t, `srch-track-${i}`)).join('')}</div>`;
  } else if (kind === 'artists') {
    list = `<div class="disc-artist-list">${st.items.map(a => `
      <div class="disc-artist-row" onclick="discoverShowArtist(${escAttrR(JSON.stringify(a.name))})">
        ${a.image_url
          ? `<img class="disc-artist-avatar" src="${escHtmlR(a.image_url)}" alt="" loading="lazy">`
          : `<div class="disc-artist-avatar">${escHtmlR((a.name.match(/[\p{L}\p{N}]/u) || ['♪'])[0].toUpperCase())}</div>`}
        <div class="disc-artist-body">
          <div class="disc-artist-name">${escHtmlR(a.name)}</div>
          ${(() => {
            const meta = [a.genre, a.fans ? tr('{0} fans', _fmtCount(a.fans)) : '', a.albums ? tr('{0} albums', a.albums) : ''].filter(Boolean);
            return meta.length ? `<div class="disc-artist-meta">${escHtmlR(meta.join(' · '))}</div>` : '';
          })()}
        </div>
        <span class="disc-artist-go">›</span>
      </div>`).join('')}</div>`;
  } else {
    list = `<div class="artist-albums-grid">${st.items.map(a => `
      <div class="artist-album-card"
           onclick="discoverShowAlbum(${escAttrR(JSON.stringify(a.artist))},${escAttrR(JSON.stringify(a.name))},${Number(a.deezer_id) || null})">
        <div class="artist-album-cover-wrap">
          ${a.image_url ? `<img src="${escHtmlR(a.image_url)}" class="artist-album-cover" alt="" loading="lazy">` : '<div class="artist-album-cover artist-album-ph">♪</div>'}
        </div>
        <div class="artist-album-name">${escHtmlR(a.name)}</div>
        <div class="artist-album-year">${escHtmlR([a.artist, a.year, a.record_type && a.record_type !== 'album' ? a.record_type : ''].filter(Boolean).join(' · '))}</div>
      </div>`).join('')}</div>`;
  }
  const more = st.more
    ? `<div id="disc-load-more" class="disc-load-more">
         ${st.loading ? '<div class="spinner spinner-sm"></div>'
                      : '<button class="btn btn-ghost btn-sm" onclick="discoverSearchMore()">' + tr('Load more') + '</button>'}
       </div>` : '';
  el.innerHTML = notice + list + more;
  if (st.more) _observeLoadMore(discoverSearchMore);
  if (kind === 'tracks') _checkTracksInLibrary('srch-track-', '', st.items);
}

// A catalog (Deezer) track: preview, ↓ to search the download sources, and
// the album link. `fallback` fills what a listing leaves out (an album's
// tracks carry no cover or album name of their own).
function _catalogTrackCard(t, rowId, fallback = {}) {
  const track = {...fallback, ...Object.fromEntries(Object.entries(t).filter(([, v]) => v))};
  return trackCardHtml(
    {title: track.title, artist: track.artist, album: track.album, duration: track.duration, cover_url: track.cover_url},
    {rowId, showPreview: true, extraBtns: [
      {label: '↓', onclick: `drawerSearch(${escAttrR(JSON.stringify({artist: track.artist, title: track.title}))})`},
    ]},
  );
}

// Long bios are clamped to a few lines; the toggle under them shows the rest.
function _bioHtml(text) {
  if (!text) return '';
  return `<div class="info-bio-wrap">
    <p class="info-bio">${escHtmlR(text)}</p>
    <button class="info-bio-toggle" onclick="_toggleBio(this)">${tr('Read more')}</button>
  </div>`;
}

function _toggleBio(btn) {
  const open = btn.parentElement.classList.toggle('open');
  btn.textContent = open ? tr('Show less') : tr('Read more');
}

// Hide the toggle when the bio fits without clamping.
function _fitBios(root) {
  root.querySelectorAll('.info-bio-wrap').forEach(w => {
    const p = w.querySelector('.info-bio');
    if (p.scrollHeight <= p.clientHeight + 2) w.classList.add('fits');
  });
}

// ── Render ────────────────────────────────────────────────────────────────────

function _renderInfoView(entry) {
  _showInfo();
  const body = document.getElementById('view-info-body');
  if (!body) return;

  // ── Search results ──────────────────────────────────────────────────────────
  if (entry.type === 'search') {
    body.innerHTML = `
      <div class="info-section-title" style="margin-top:0">${tr('Results for “{0}”', escHtmlR(entry.q))}</div>
      <div id="disc-search-tabs" class="disc-tabs" role="tablist"></div>
      <div id="disc-search-body"></div>`;
    _renderSearchTabs(entry);
    _renderSearchBody(entry);
    return;
  }

  // ── Full catalog (all tracks / all albums) ─────────────────────────────────
  if (entry.type === 'all_tracks' || entry.type === 'all_albums') {
    const isTracks = entry.type === 'all_tracks';
    const shown = entry.items.length;
    const more = shown < entry.total;
    const body_ = isTracks
      ? `<div class="info-track-list">${entry.items.map((t, i) =>
            _catalogTrackCard(t, `all-track-${i}`, {artist: entry.artist})).join('')}</div>`
      : `<div class="artist-albums-grid" id="all-albums-grid">${entry.items.map((a, i) => `
            <div class="artist-album-card" data-album-idx="${i}"
                 onclick="discoverToggleAlbumTracks(${i})">
              <div class="artist-album-cover-wrap">
                ${a.image_url ? `<img src="${escHtmlR(a.image_url)}" class="artist-album-cover" alt="" loading="lazy">` : '<div class="artist-album-cover artist-album-ph">♪</div>'}
              </div>
              <div class="artist-album-name">${escHtmlR(a.name)}</div>
              ${a.year || a.track_count ? `<div class="artist-album-year">${[a.year, a.track_count ? a.track_count + ' trk' : ''].filter(Boolean).join(' · ')}</div>` : ''}
            </div>`).join('')}</div>`;
    body.innerHTML = `
      <div class="info-section-title info-section-title-row">
        <span>${escHtmlR(entry.artist)} — ${isTracks ? tr('all tracks') : tr('all albums')}</span>
        <span class="disc-count">${shown} / ${entry.total}</span>
      </div>
      ${entry.items.length ? body_ : `<div class="disc-msg">${entry.error ? tr('Failed to load') : tr('Nothing found for this artist')}</div>`}
      ${more ? `<div id="disc-load-more" class="disc-load-more">
                  <button class="btn btn-ghost btn-sm" onclick="discoverLoadMore()">${tr('Load more')}</button>
                </div>` : ''}`;
    if (more) _observeLoadMore();
    if (isTracks) _checkTracksInLibrary('all-track-', entry.artist, entry.items);
    return;
  }

  // ── Artist ──────────────────────────────────────────────────────────────────
  // ── Artist ──────────────────────────────────────────────────────────────────
  if (entry.type === 'artist') {
    const d    = entry.data || {};
    const info = d.info || {};
    if (d.blocked) {
      body.innerHTML = `
        <div class="disc-msg" style="text-align:center;padding:48px 16px">
          <div style="font-size:64px;line-height:1">🚫</div>
          <h2 style="margin:16px 0 4px">${escHtmlR(d.message || tr('This artist is hidden on this server'))}</h2>
          <div style="opacity:.6">${escHtmlR(info.name || entry.name || '')}</div>
        </div>`;
      return;
    }
    body.innerHTML = `
      <div class="info-hero">
        ${info.image_url ? `<img src="${escHtmlR(info.image_url)}" class="info-hero-img" alt="">` : ''}
        <div class="info-hero-text">
          <h2>${escHtmlR(info.name || entry.name)}</h2>
          <div class="info-meta-row">
            ${info.fans ? `<span>${tr('{0} fans', _fmtCount(info.fans))}</span>` : ''}
            ${(info.tags||[]).slice(0,5).map(t=>`<span class="chip">${escHtmlR(t)}</span>`).join('')}
          </div>
          <div id="artist-lib-actions" class="artist-lib-actions"></div>
          ${_bioHtml(info.bio)}
        </div>
      </div>
      <div id="artist-lib-panel" class="artist-lib-panel hidden"></div>
      ${d.top_tracks?.length ? `
        <div class="info-section-title info-section-title-row">
          <span>${tr('Top Tracks')}</span>
          <button class="btn btn-ghost btn-sm" onclick="discoverShowAllTracks(${escAttrR(JSON.stringify(info.name||entry.name))})">${tr('Show all')}</button>
        </div>
        <div class="info-track-list">
          ${d.top_tracks.map((t, i) => _catalogTrackCard(t, `top-track-${i}`, {artist: info.name || ''})).join('')}
        </div>` : ''}
      ${d.top_albums?.length ? `
        <div class="info-section-title info-section-title-row">
          <span>${tr('Albums')}</span>
          <button class="btn btn-ghost btn-sm" onclick="discoverShowAllAlbums(${escAttrR(JSON.stringify(info.name||entry.name))})">${tr('Show all')}</button>
        </div>
        <div class="artist-albums-grid" id="artist-albums-grid">
          ${d.top_albums.map((a, i) => `
            <div class="artist-album-card" data-album-idx="${i}"
                 onclick="discoverToggleAlbumTracks(${i})">
              <div class="artist-album-cover-wrap">
                ${a.image_url ? `<img src="${escHtmlR(a.image_url)}" class="artist-album-cover" alt="" loading="lazy">` : '<div class="artist-album-cover artist-album-ph">♪</div>'}
              </div>
              <div class="artist-album-name">${escHtmlR(a.name)}</div>
              ${a.year ? `<div class="artist-album-year">${escHtmlR(a.year)}</div>` : ''}
            </div>`).join('')}
        </div>` : ''}
      ${info.similar?.length ? `
        <div class="info-section-title">${tr('Similar Artists')}</div>
        <div class="disc-shelf disc-shelf-artists">
          ${info.similar.map(s => `
            <div class="disc-acard" onclick="discoverShowArtist(${escAttrR(JSON.stringify(s.name))})">
              <div class="disc-acard-img">
                ${s.image_url ? `<img src="${escHtmlR(s.image_url)}" alt="" loading="lazy">` : '<div class="disc-ph round">♪</div>'}
                ${s.in_library ? '<span class="disc-acard-have" title="' + tr('In your library') + '">✓</span>' : ''}
              </div>
              <div class="disc-card-title">${escHtmlR(s.name)}</div>
              ${s.fans ? `<div class="disc-card-why">${tr('{0} fans', _fmtCount(s.fans))}</div>` : ''}
            </div>`).join('')}
        </div>` : ''}
      ${(!d.top_tracks?.length && !d.top_albums?.length) ? `
        <div class="disc-msg">${tr('This artist wasn\'t found on Deezer.')}</div>` : ''}`;

    _fitBios(body);
    _loadArtistLibActions(info.name || entry.name || '');
    // Non-blocking library check for album covers
    if (d.top_albums?.length) {
      _checkAlbumCoversInLibrary(info.name || entry.name || '', d.top_albums);
    }
    // Non-blocking: mark Top Tracks already in library + wire up play/queue
    if (d.top_tracks?.length) {
      _checkTracksInLibrary('top-track-', info.name || entry.name || '', d.top_tracks);
    }
    return;
  }

  // ── Album ───────────────────────────────────────────────────────────────────
  if (entry.type === 'album') {
    const d      = entry.data || {};
    const tracks = d.tracks || [];
    const artist = d.artist || entry.artist;
    const name   = d.name   || entry.album;
    const aJ = escAttrR(JSON.stringify(artist));
    const nJ = escAttrR(JSON.stringify(name));
    body.innerHTML = `
      <div class="info-hero">
        ${d.image_url ? `<img src="${escHtmlR(d.image_url)}" class="info-album-cover-big" alt="">` : '<div class="info-album-cover-big info-album-ph-big">♪</div>'}
        <div class="info-hero-text">
          <h2>${escHtmlR(name)}</h2>
          <div class="info-meta-row">
            ${renderArtistLinks(artist, 'discoverShowArtist')}
            <span>${tracks.length} tracks</span>
          </div>
          <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-primary btn-sm" onclick="drawerAlbumSearch(${aJ},${nJ})">${tr('↓ Album (Soulseek)')}</button>
            <button class="btn btn-ghost btn-sm" onclick="drawerSearch({artist:${aJ},album:${nJ}})">${tr('Track by Track')}</button>
          </div>
        </div>
      </div>
      <div class="info-track-list">
        ${tracks.length
          ? tracks.map((t, i) => _catalogTrackCard(t, `alb-track-${i}`, {artist, album: name, cover_url: d.image_url})).join('')
          : '<div class="disc-msg">' + tr('No track listing for this album') + '</div>'}
      </div>`;

    // Non-blocking: mark tracks already in library + wire up play/queue
    if (tracks.length) _checkTracksInLibrary('alb-track-', artist, tracks);
    return;
  }

  // ── Track ───────────────────────────────────────────────────────────────────
  if (entry.type === 'track') {
    const d      = entry.data || {};
    const artist = d.artist || entry.artist;
    const title  = d.name   || entry.title;
    body.innerHTML = `
      <div class="info-hero">
        ${d.image_url ? `<img src="${escHtmlR(d.image_url)}" class="info-album-cover-big" alt="">` : ''}
        <div class="info-hero-text">
          <h2>${escHtmlR(title)}</h2>
          <div class="info-meta-row">
            ${renderArtistLinks(artist, 'discoverShowArtist')}
            ${d.album ? `<span>·</span><span class="artist-link" onclick="discoverShowAlbum(${escAttrR(JSON.stringify(artist))},${escAttrR(JSON.stringify(d.album))})">${escHtmlR(d.album)}</span>` : ''}
          </div>
          ${d.duration ? `<div class="info-meta-row"><span>${formatDuration(d.duration)}</span></div>` : ''}
          <div style="display:flex;gap:8px;margin-top:10px">
            <button class="btn btn-primary btn-sm" onclick="showSourceMenu(event,{artist:${escAttrR(JSON.stringify(artist))},title:${escAttrR(JSON.stringify(title))}})">${tr('↓ Download')}</button>
          </div>
        </div>
      </div>`;
    return;
  }

  // ── Similar ─────────────────────────────────────────────────────────────────
  if (entry.type === 'similar') {
    const tracks = entry.data?.tracks || [];
    const mine = entry.data?.mine || [];
    _similarMine = mine;
    _similarName = `${tr('Like {0}', entry.title)}`;
    const mineHtml = mine.length ? `
      <div class="info-section-title" style="margin-top:0">
        ${tr('In your library · like')} <strong>${escHtmlR(entry.title)}</strong>
      </div>
      <div class="sim-mine-actions" style="display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 10px">
        <button class="btn btn-primary btn-sm" onclick="playerPlayTracks(_similarMine)">${tr('Play')}</button>
        <button class="btn btn-sm" onclick="playerPlayTracks(_similarMine, true)">${tr('Shuffle')}</button>
        <button class="btn btn-sm" onclick="_similarSavePlaylist(this)">${tr('Save as playlist')}</button>
      </div>
      <div class="sim-mine-list">
        ${mine.map((t, i) => `
          <div class="sim-mine-row" style="display:flex;align-items:center;gap:10px;padding:7px 2px;cursor:pointer;border-bottom:1px solid var(--border)"
               onclick="playerPlayTracks(_similarMine.slice(${i}).concat(_similarMine.slice(0, ${i})))">
            ${t.cover_url ? `<img src="${escHtmlR(t.cover_url)}" alt="" loading="lazy" style="width:44px;height:44px;border-radius:6px;object-fit:cover;flex-shrink:0">`
                          : `<div class="track-card-ph" style="width:44px;height:44px;border-radius:6px;flex-shrink:0;display:flex;align-items:center;justify-content:center">♪</div>`}
            <div style="flex:1;min-width:0">
              <div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${escHtmlR(t.title)}</div>
              <div style="font-size:12px;color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${escHtmlR(t.artist)}${t.album ? ' · ' + escHtmlR(t.album) : ''}</div>
            </div>
          </div>`).join('')}
      </div>` : '';
    body.innerHTML = `${mineHtml}
      <div class="info-section-title" style="${mine.length ? '' : 'margin-top:0'}">
        ${mine.length ? tr('Elsewhere') : `${tr('Similar to')} <strong>${escHtmlR(entry.title)}</strong> · ${escHtmlR(entry.artist)}`}
      </div>
      <div class="info-track-list">
        ${tracks.length
          ? tracks.map((t, i) => _catalogTrackCard(t, `sim-track-${i}`)).join('')
          : '<div class="disc-msg">' + tr('No recommendations found') + '</div>'}
      </div>`;
    _checkTracksInLibrary('sim-track-', '', tracks);
    return;
  }
}

// ── Search (Last.fm autocomplete) ─────────────────────────────────────────────

let _discoverSuggestTimer = null;

function _discoverInput(e) {
  clearTimeout(_discoverSuggestTimer);
  _discoverCloseSuggest();
  const q = e.target.value.trim();
  if (q.length < 2) return;
  _discoverSuggestTimer = setTimeout(() => _discoverFetch(q), 280);
}

async function _discoverFetch(q) {
  try {
    const data = await fetch(`/api/suggest?q=${encodeURIComponent(q)}&type=all`).then(r => r.json());
    // Drop a stale answer when the box has moved on to another query.
    if (document.getElementById('discover-search-input')?.value.trim() !== q) return;
    data.q = q;
    _discoverShowSuggest(data);
  } catch {}
}

function _discoverShowSuggest(data) {
  const box = document.getElementById('discover-suggest');
  if (!box) return;
  const artists = data.artists || [];
  const tracks  = data.tracks  || [];
  box.innerHTML = _discoverAllRowHtml(data.q);
  if (!artists.length && !tracks.length && !data.q) return;
  if (artists.length) {
    box.innerHTML += `<div class="ds-group">${tr('Artists')}</div>` +
      artists.slice(0, 5).map(a => `
        <div class="ds-item" onclick="_discoverPickArtist(${escAttrR(JSON.stringify(a.name))})">
          <span class="ds-icon">🎤</span>${escHtmlR(a.name)}
          ${a.fans ? `<span class="ds-meta">${tr('{0} fans', _fmtCount(a.fans))}</span>` : ''}
        </div>`).join('');
  }
  if (tracks.length) {
    box.innerHTML += `<div class="ds-group">${tr('Tracks')}</div>` +
      tracks.slice(0, 5).map(t => `
        <div class="ds-item" onclick="_discoverPickTrack(${escAttrR(JSON.stringify({artist:t.artist,title:t.title}))})">
          <span class="ds-icon">♪</span>${escHtmlR(t.title)}
          <span class="ds-meta">${escHtmlR(t.artist||'')}</span>
        </div>`).join('');
  }

  box.classList.remove('hidden');
  setTimeout(() => document.addEventListener('click', _discoverCloseSuggest, {once: true}), 50);
}

function _discoverCloseSuggest() {
  document.getElementById('discover-suggest')?.classList.add('hidden');
}

function _discoverPickArtist(name) {
  _discoverCloseSuggest();
  document.getElementById('discover-search-input').value = '';
  discoverShowArtist(name);
}

function _discoverPickTrack(params) {
  _discoverCloseSuggest();
  document.getElementById('discover-search-input').value = '';
  discoverShowTrack(params.artist, params.title);
}

// First row of the dropdown: open the full, tabbed results for what's typed.
function _discoverAllRowHtml(q) {
  if (!q) return '';
  return `<div class="ds-item ds-all" onclick="_discoverEnter()">
    <span class="ds-icon">⌕</span>${tr('All results for “{0}”', escHtmlR(q))}<span class="ds-meta">${tr('Enter')}</span></div>`;
}

function _discoverEnter() {
  const inp = document.getElementById('discover-search-input');
  const raw = inp?.value.trim();
  if (!raw || raw.length < 2) return;
  clearTimeout(_discoverSuggestTimer);
  _discoverCloseSuggest();
  inp.blur();
  // "Artist — Title" still works: it searches tracks for both words.
  const sep = raw.includes(' — ') ? ' — ' : (raw.includes(' - ') ? ' - ' : null);
  discoverShowSearch(sep ? raw.split(sep).map(s => s.trim()).join(' ') : raw, sep ? 'tracks' : null);
}

// ── Library presence indicators ──────────────────────────────────────────────

// Marks catalog rows `${rowIdPrefix}${index}` that are already in the library
// (✓ on the cover) and adds play/queue buttons to them. The server takes up
// to 100 per request, so long lists go in chunks.
// Downloaded tracks found in a catalog list, by row prefix and place.
const _ownedRows = {};

function _playOwnedRow(prefix, place) {
  const rows = _ownedRows[prefix] || {};
  const list = Object.keys(rows).map(Number).sort((a, b) => a - b)
    .filter(k => k >= place).map(k => rows[k]);
  if (list.length) playerPlayTracks(list);
}

async function _checkTracksInLibrary(rowIdPrefix, artist, tracks) {
  delete _ownedRows[rowIdPrefix];
  for (let start = 0; start < tracks.length; start += 100) {
    await _checkTracksChunk(rowIdPrefix, artist, tracks.slice(start, start + 100), start);
  }
}

async function _checkTracksChunk(rowIdPrefix, artist, tracks, offset) {
  const payload = tracks.map(t => ({artist: t.artist || artist, title: t.title || t.name || ''}));
  try {
    const found = await _postJson('/api/library/lookup_bulk', payload);
    if (!Array.isArray(found)) return;
    found.forEach((song, i) => {
      if (!song) return;
      let card = document.getElementById(`${rowIdPrefix}${offset + i}`);
      if (!card) return;

      // Already downloaded: the row becomes the library's own (click plays,
      // with the others you have from this list after it; ⋯ is the library menu).
      if (song.id) {
        (_ownedRows[rowIdPrefix] ||= {})[offset + i] = song;
        const html = trackCardHtml(song, {rowId: card.id, menuId: song.id,
          rowOnclick: `_playOwnedRow('${rowIdPrefix}', ${offset + i})`});
        card.insertAdjacentHTML('afterend', html);
        card.remove();
        card = document.getElementById(`${rowIdPrefix}${offset + i}`);
        if (!card) return;
      }

      const cover = card.querySelector('.track-card-cover');
      if (cover) {
        cover.style.position = 'relative';
        if (!cover.querySelector('.lib-check-badge')) {
          const badge = document.createElement('div');
          badge.className = 'lib-check-badge';
          badge.title = tr('In library');
          badge.textContent = '✓';
          cover.appendChild(badge);
        }
      }

      // Wire up play/queue now that we know the local beets id — not possible
      // at initial render time since these rows start out download-only.
      const actions = card.querySelector('.track-card-actions');
      if (actions && !actions.querySelector('.lib-play-btn')) {
        actions.insertAdjacentHTML('afterbegin',
          `<button class="btn btn-ghost btn-sm lib-play-btn" onclick="event.stopPropagation();playerPlayById(${song.id})" title="${tr('Play now')}">▶︎</button>` +
          `<button class="btn btn-ghost btn-sm lib-queue-btn" onclick="event.stopPropagation();playerEnqueueById(${song.id})" title="${tr('Add to queue')}">+</button>`
        );
      }
    });
  } catch {}
}

// "Play everything of theirs that's in the library" — the buttons only appear
// when the library actually has tracks by this artist.
let _artistLibTracks = [];

async function _loadArtistLibActions(name) {
  const el = document.getElementById('artist-lib-actions');
  if (!el || !name) return;
  try {
    const tracks = await fetch(`/api/library/artist_tracks?name=${encodeURIComponent(name)}`).then(r => r.json());
    if (!Array.isArray(tracks) || !tracks.length || !el.isConnected) return;
    _artistLibTracks = tracks;
    el.innerHTML = `
      <button class="btn btn-ghost btn-sm" id="artist-lib-toggle" onclick="toggleArtistLibTracks()">${tr('{0} in library ▾', tracks.length)}</button>
      <button class="btn btn-primary btn-sm" onclick="playerPlayTracks(_artistLibTracks)">${tr('▶︎ Play')}</button>
      <button class="btn btn-ghost btn-sm" onclick="playerPlayTracks(_artistLibTracks, true)">${tr('⇄ Shuffle')}</button>
      <button class="btn btn-ghost btn-sm" onclick="saveTracksOffline(_artistLibTracks.map(t => t.id), this)">${tr('⤓ Save offline')}</button>`;
  } catch {}
}

// Expand/collapse the full list of this artist's tracks that are in the
// library, right under the header. Rows are the same ones the Library page
// uses, so play / queue / like / menu all work here too.
function toggleArtistLibTracks() {
  const panel  = document.getElementById('artist-lib-panel');
  const toggle = document.getElementById('artist-lib-toggle');
  if (!panel || !_artistLibTracks.length) return;
  const open = panel.classList.toggle('hidden') === false;
  if (toggle) toggle.textContent = `${tr('{0} in library {1}', _artistLibTracks.length, open ? '▴' : '▾')}`;
  if (!open) return;
  panel.innerHTML = `<div class="info-section-title">${tr('In your library')}</div>
    <div class="lib-track-list artist-lib-list">${_artistLibTracks.map(t => trackRowHtml(t)).join('')}</div>`;
  syncLikedHearts(panel);
}

async function _checkAlbumCoversInLibrary(artistName, albums) {
  const grid = document.getElementById('artist-albums-grid');
  if (!grid) return;
  // Check each album individually (typically 5-20, so sequential is fine)
  await Promise.allSettled(albums.map(async (a, i) => {
    try {
      const resp = await fetch(
        `/api/library/exists?artist=${encodeURIComponent(artistName)}&album=${encodeURIComponent(a.name)}`
      ).then(r => r.json());
      if (!resp.exists) return;
      const card = grid.querySelector(`[data-album-idx="${i}"]`);
      if (!card) return;
      const wrap = card.querySelector('.artist-album-cover-wrap');
      if (!wrap) return;
      if (!wrap.querySelector('.lib-check-badge')) {
        const badge = document.createElement('div');
        badge.className = 'lib-check-badge';
        badge.title = tr('In library');
        badge.textContent = '✓';
        wrap.appendChild(badge);
      }
    } catch {}
  }));
}

// Album-peer (Soulseek full-album) search now lives in the Search drawer as
// a tab — see drawerAlbumSearch()/_renderAlbumPeers() in app.js.

// ── Init ──────────────────────────────────────────────────────────────────────

// Shows the view a URL asks for (?artist=, ?album=, ?q=, …). Returns false when
// the URL names none. Also used by app.js when Discover is already open in a kept
// page and something elsewhere opens an artist/album on it.
function discoverApplyParams(p) {
  // album/track carry an `artist` param too, so they must be checked first.
  if (p.get('album')) discoverShowAlbum(p.get('artist') || '', p.get('album'));
  else if (p.get('track')) discoverShowTrack(p.get('artist') || '', p.get('track'));
  else if (p.get('artist')) discoverShowArtist(p.get('artist'));
  else if (p.get('q')) discoverShowSearch(p.get('q'), p.get('tab') || null);
  else if (p.get('similar_artist')) discoverShowSimilar(p.get('similar_artist'), p.get('similar_title') || '', p.get('similar_id') || null);
  else return false;
  return true;
}

function initDiscover() {
  _viewHistory = [{type: 'home'}];
  if (!discoverApplyParams(new URLSearchParams(window.location.search)) && !_restoreDiscoverView()) {
    loadDiscoverFeed();
  }
}

document.addEventListener('DOMContentLoaded', initDiscover);
