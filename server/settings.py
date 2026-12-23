"""Server settings that people change: logins for sources, optional API
keys, a few preferences.

They live in one YAML file, `<data dir>/settings.yml`, which the web UI
(Settings, and the first-run setup) writes and which can be edited by hand
just as well. Precedence for each setting:

    environment variable  >  settings.yml  >  built-in default

An environment variable wins so that a value pinned in docker-compose is
never silently overridden; the UI shows such a setting as "set by the
environment" and does not let it be edited there.

Everything else in config.py (paths, timeouts, URLs of public APIs) is not a
setting: it is the same for every install.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    label: str
    help: str = ""
    env: str | None = None          # environment variable that overrides it
    default: str = ""
    secret: bool = False            # never sent back to the browser in full
    kind: str = "text"              # text | password | bool | choice | textarea
    choices: tuple[str, ...] = ()
    choice_labels: tuple[str, ...] = ()     # shown instead of the values, same order


# The order here is the order on the Settings page.
SETTINGS: tuple[Setting, ...] = (
    # ── Soulseek ──
    Setting("soulseek_username", "soulseek", "Soulseek username",
            "Your Soulseek account. A name nobody has yet creates a new account on first login.",
            env="SLSKD_SLSK_USERNAME"),
    Setting("soulseek_password", "soulseek", "Soulseek password",
            env="SLSKD_SLSK_PASSWORD", secret=True, kind="password"),
    # ── YouTube ──
    Setting("youtube_enabled", "youtube", "Offer YouTube as a source",
            "When Soulseek has nothing, a track can be taken from YouTube "
            "(lower quality: AAC ~128 kbps). It is only used when you pick it.",
            env="GRAIL_YOUTUBE", default="true", kind="bool"),
    Setting("youtube_audio", "youtube", "YouTube audio format",
            "m4a (AAC) plays everywhere including iPhone; opus is slightly better but not every Safari plays it.",
            env="YTDLP_AUDIO", default="m4a", kind="choice", choices=("m4a", "opus")),
    # ── Metadata ──
    Setting("acoustid_api_key", "metadata", "AcoustID API key",
            "Optional: Grail has its own. Identifies untagged files by their sound; a key of your own (free at https://acoustid.org) is used instead when given.",
            env="ACOUSTID_API_KEY", secret=True),
    Setting("theaudiodb_api_key", "metadata", "TheAudioDB API key",
            "Artist biographies. The shared free key works; a personal one is faster.",
            env="THEAUDIODB_API_KEY", default="123"),
    Setting("musicbrainz_contact", "metadata", "Contact for MusicBrainz",
            "Optional: Grail's project page is sent when empty. MusicBrainz asks every client for a contact (an email or a URL).",
            env="MUSICBRAINZ_CONTACT"),
    # ── Recommendations ──
    Setting("blocked_countries", "discover", "Also hide artists from these countries",
            "Russia is always hidden. Add more as two-letter country codes, comma separated "
            "(e.g. \"XX, YY\"): their artists are left out of recommendations and search, and their "
            "pages show only the message below.",
            env="GRAIL_BLOCKED_COUNTRIES"),
    Setting("blocked_message", "discover", "Message on a hidden artist's page",
            env="GRAIL_BLOCKED_MESSAGE", default="Тут не слухають ру лайно"),
    # ── Server ──
    Setting("performance", "server", "How hard Grail works",
            "Gentle: one download at a time, and new tracks' mood is heard at night, so other "
            "things on this machine keep their room. Normal: up to three downloads at once. "
            "Fast: up to five, and two tracks analysed at once; needs GRAIL_MEMORY of 3 GB or more in .env.",
            env="GRAIL_PERFORMANCE", default="normal", kind="choice",
            choices=("light", "normal", "fast"), choice_labels=("Gentle", "Normal", "Fast")),
    # ── Updates ──
    Setting("auto_update", "updates", "Update by itself",
            "Install a new release by itself, at night (between 4 and 5). Off: Settings shows it, "
            "and you update with one tap.",
            env="GRAIL_AUTO_UPDATE", default="false", kind="bool"),
)

GROUPS = {
    "soulseek": "Soulseek",
    "youtube": "YouTube",
    "metadata": "Metadata",
    "discover": "Discover",
    "server": "Server",
    "updates": "Updates",
}

_BY_KEY = {s.key: s for s in SETTINGS}
_lock = threading.Lock()
_cache: dict | None = None
_cache_mtime: float | None = None


def path() -> Path:
    from config import DATA_DIR
    return Path(DATA_DIR) / "settings.yml"


def _load() -> dict:
    """settings.yml as a dict; re-read when the file changes (hand edits)."""
    global _cache, _cache_mtime
    p = path()
    try:
        mtime = p.stat().st_mtime
    except FileNotFoundError:
        return {}
    if _cache is not None and _cache_mtime == mtime:
        return _cache
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError("the file must hold `key: value` lines")
    except Exception as exc:
        logger.error("Ignoring %s: %s", p, exc)
        data = {}
    _cache, _cache_mtime = data, mtime
    return data


def _str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def from_env(key: str) -> bool:
    s = _BY_KEY[key]
    return bool(s.env and os.environ.get(s.env))


def get(key: str) -> str:
    s = _BY_KEY[key]
    if s.env and os.environ.get(s.env):
        return os.environ[s.env]
    v = _load().get(key)
    return _str(v) if v not in (None, "") else s.default


def get_bool(key: str) -> bool:
    return get(key).strip().lower() in ("1", "true", "yes", "on")


def update(values: dict) -> None:
    """Write the given keys to settings.yml (unknown keys refused, values
    set by the environment left alone, "" removes a key)."""
    unknown = [k for k in values if k not in _BY_KEY]
    if unknown:
        raise ValueError("Unknown setting: " + ", ".join(unknown))
    with _lock:
        # keys of settings that no longer exist are dropped on the next save
        data = {k: v for k, v in _load().items() if k in _BY_KEY}
        for k, v in values.items():
            if from_env(k):
                continue
            v = _str(v).strip()
            if v:
                data[k] = v
            else:
                data.pop(k, None)
        _write(data)


def _write(data: dict) -> None:
    global _cache, _cache_mtime
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Grail settings. Edit here or in the web UI (Settings).",
             "# An environment variable of the same setting wins over this file.", ""]
    for s in SETTINGS:
        if s.key in data:
            v = data[s.key]
            if s.kind == "bool":
                v = _str(v).lower() in ("1", "true", "yes", "on")
            lines.append(yaml.safe_dump({s.key: v}, allow_unicode=True,
                                        default_flow_style=False).rstrip())
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)        # holds passwords
    tmp.replace(p)
    _cache, _cache_mtime = None, None


def raw_text() -> str:
    try:
        return path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def set_raw_text(text: str) -> None:
    """Replace settings.yml with hand-edited YAML, after checking it."""
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError("The file must hold `key: value` lines")
    unknown = [k for k in data if k not in _BY_KEY]
    if unknown:
        raise ValueError("Unknown setting: " + ", ".join(map(str, unknown)))
    with _lock:
        _write({k: _str(v) for k, v in data.items() if v not in (None, "")})


def public_view() -> list[dict]:
    """Every setting for the Settings page: value (secrets masked), where it
    comes from, and its description."""
    out = []
    for s in SETTINGS:
        value = get(s.key)
        out.append({
            "key": s.key, "group": s.group, "group_label": GROUPS[s.group],
            "label": s.label, "help": s.help, "kind": s.kind, "choices": list(s.choices),
            "choice_labels": list(s.choice_labels or s.choices),
            "secret": s.secret, "is_set": bool(value),
            "value": ("" if s.secret else value),
            "from_env": from_env(s.key), "env": s.env,
        })
    return out


def blocked_countries() -> set[str]:
    return {c.strip().upper() for c in get("blocked_countries").replace(";", ",").split(",") if c.strip()}
