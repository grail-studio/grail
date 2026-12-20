// ── Multi-artist clickable links ────────────────────────────────────────────
//
// A combined credit like "Bones & Eddy Baker" or "XXXTENTACION feat. PnB
// Rock" used to render as ONE link to a blended string Last.fm usually can't
// resolve to either real artist. Two data sources feed this:
//  - Already-downloaded tracks may carry a real per-collaborator artist
//    credit (name + MBID each, from metadata/postprocess.py's fingerprint
//    resolution) in track.artists — exact, no guessing, no network call.
//  - Everything else (Discover/Last.fm, not yet downloaded) only has a flat
//    string — split on well-known separators, but deliberately NOT on bare
//    commas (a real single-artist name can contain one, e.g. "Earth, Wind
//    & Fire"). Splitting the wrong single artist is the failure mode this
//    guards against, so an ambiguous split is verified against MusicBrainz
//    (already-integrated /api/mb/artist, 7-day cached) and reconciled back
//    to one link if the whole string is itself a real canonical artist
//    (e.g. "Above & Beyond") — asynchronously, without blocking the render.
//
// Depends on escHtml/escAttr and navigateToDiscover from app.js — loaded
// after this file, but only ever invoked from onclick handlers / async
// callbacks that fire well after all scripts have parsed.

const _ARTIST_SEPARATOR_RE = /\s+(?:&|feat\.?|ft\.?|featuring)\s+/i;
const _artistCreditCache = new Map(); // lowercased raw string -> Promise<boolean>

function _navigateArtist(name) {
  navigateToDiscover('artist', name);
}

function _artistLinkSpan(name, onClickFn) {
  return `<span class="artist-link" onclick="event.stopPropagation();${onClickFn}(${escAttr(JSON.stringify(name))})">${escHtml(name)}</span>`;
}

// Distinct color/class from .artist-link so it reads as a different kind of
// link at a glance in the track meta row. Named track-album-link (not just
// "album-link") — that name was already taken by the artist page's "Top
// Albums" card-name style (search.js), a same-name-different-rule collision
// that silently overrode every color tried here until this rename.
function _albumLinkSpan(artist, album) {
  const args = `${escAttr(JSON.stringify(artist))},${escAttr(JSON.stringify(album))}`;
  return `<span class="track-album-link" onclick="event.stopPropagation();navigateToDiscover('album',${args})">${escHtml(album)}</span>`;
}

// Regex-only split (no MB verification) — shared by renderArtistLinks (which
// adds the async MB reconciliation on top) and anywhere a synchronous list
// of candidate names is enough, like a context menu opened on click, where
// waiting on a network round-trip before showing anything would make the
// menu feel unresponsive. Falls back to [raw] when there's no separator.
function _splitArtistNames(raw) {
  const trimmed = (raw || '').trim();
  if (!trimmed) return [];
  if (!_ARTIST_SEPARATOR_RE.test(trimmed)) return [trimmed];
  const parts = trimmed.split(_ARTIST_SEPARATOR_RE).map(p => p.trim()).filter(Boolean);
  return parts.length >= 2 ? parts : [trimmed];
}

function renderArtistLinks(name, onClickArtistFn = '_navigateArtist') {
  const raw = (name || '').trim();
  if (!raw) return '';
  const parts = _splitArtistNames(raw);
  if (parts.length < 2) return _artistLinkSpan(raw, onClickArtistFn);

  const html = `<span class="artist-link-group" data-artist-raw="${escAttr(raw)}">` +
    parts.map(p => _artistLinkSpan(p, onClickArtistFn)).join('<span class="artist-link-sep"> & </span>') +
    `</span>`;
  _reconcileArtistCredit(raw, onClickArtistFn);
  return html;
}

// Prefer the real per-collaborator credit (track.artists) when a downloaded
// track has one — zero ambiguity, no MB round-trip needed at all.
function renderTrackArtistLinks(track, onClickArtistFn = '_navigateArtist') {
  if (track && Array.isArray(track.artists) && track.artists.length) {
    return track.artists.map(a => _artistLinkSpan(a.name, onClickArtistFn))
      .join('<span class="artist-link-sep"> & </span>');
  }
  return renderArtistLinks((track && track.artist) || '', onClickArtistFn);
}

async function _reconcileArtistCredit(raw, onClickArtistFn) {
  const key = raw.toLowerCase();
  if (!_artistCreditCache.has(key)) _artistCreditCache.set(key, _checkSingleArtist(raw));
  const isSingle = await _artistCreditCache.get(key);
  if (!isSingle) return;
  document.querySelectorAll(`.artist-link-group[data-artist-raw="${CSS.escape(raw)}"]`)
    .forEach(el => { el.outerHTML = _artistLinkSpan(raw, onClickArtistFn); });
}

async function _checkSingleArtist(raw) {
  try {
    const r = await fetch(`/api/mb/artist?q=${encodeURIComponent(raw)}&limit=1`);
    if (!r.ok) return false;
    const top = (await r.json())[0];
    const norm = s => (s || '').toLowerCase().replace(/\s+/g, ' ').trim();
    return !!top && norm(top.name) === norm(raw) && (top.score || 0) >= 90;
  } catch { return false; }
}
