"""Accounts: users, who-downloaded-what tags, and shared speakers.

The library is one shared pool; accounts only decide *who* did something
(downloaded a track, owns a playlist/like list) and *who may drive* a shared
speaker. Everything here is plain SQLite through database.get_conn — no
sessions or Flask objects, so the web layer owns login state.
"""
from __future__ import annotations

import logging
import re
import secrets

from werkzeug.security import check_password_hash, generate_password_hash

from database import get_conn, kv_get, kv_set

logger = logging.getLogger(__name__)

MIN_PASSWORD_LEN = 6


class AccountError(ValueError):
    """User-facing validation problem (bad name, short password, duplicate…)."""


# ── Secret key ────────────────────────────────────────────────────────────────

def stable_secret_key() -> str:
    """Session cookies are signed with this, so it must survive restarts —
    config's default is random per process and would log everyone out on
    every deploy."""
    key = kv_get("flask_secret_key")
    if not key:
        key = secrets.token_hex(32)
        kv_set("flask_secret_key", key)
    return key


def current_user_id() -> int | None:
    """The signed-in user of the current web request; None in background
    threads (downloads, startup) where there is no request."""
    from flask import g, has_request_context
    if not has_request_context():
        return None
    user = getattr(g, "user", None)
    return user["id"] if user else None


# ── Users ─────────────────────────────────────────────────────────────────────

def _public(row: dict | None) -> dict | None:
    if not row:
        return None
    return {"id": row["id"], "username": row["username"],
            "is_admin": bool(row["is_admin"]), "created_at": row.get("created_at")}


def user_count() -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]


def get_user(user_id: int) -> dict | None:
    with get_conn() as conn:
        return _public(conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def list_users() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY username COLLATE NOCASE").fetchall()
        return [_public(r) for r in rows]


def _check_credentials(username: str, password: str) -> str:
    username = (username or "").strip()
    if not re.fullmatch(r"[\w.\-]{2,32}", username):
        raise AccountError("Username: 2–32 letters, digits, '.', '_' or '-'")
    if len(password or "") < MIN_PASSWORD_LEN:
        raise AccountError(f"Password must be at least {MIN_PASSWORD_LEN} characters")
    return username


def create_user(username: str, password: str, is_admin: bool = False) -> dict:
    username = _check_credentials(username, password)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AccountError("That username is taken")
        first = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, ?)",
            (username, generate_password_hash(password), 1 if (is_admin or first) else 0),
        )
        user_id = cur.lastrowid
        if first:
            _adopt_legacy_data(conn, user_id)
    return get_user(user_id)


def _adopt_legacy_data(conn, admin_id: int) -> None:
    """Everything created before accounts existed (playlists, likes, the
    Shared playlist) belongs to the first account — whoever set the app up."""
    conn.execute("UPDATE playlists SET user_id=? WHERE user_id IS NULL", (admin_id,))
    conn.execute(
        "INSERT OR IGNORE INTO user_likes (user_id, beets_id, liked_at) "
        "SELECT ?, beets_id, liked_at FROM liked_tracks", (admin_id,))
    logger.info("Adopted pre-accounts playlists/likes into user %d", admin_id)


def authenticate(username: str, password: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone()
    if row and check_password_hash(row["password_hash"], password or ""):
        return _public(row)
    return None


def set_password(user_id: int, password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LEN:
        raise AccountError(f"Password must be at least {MIN_PASSWORD_LEN} characters")
    with get_conn() as conn:
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                     (generate_password_hash(password), user_id))


def set_admin(user_id: int, is_admin: bool) -> None:
    with get_conn() as conn:
        if not is_admin:
            admins = conn.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin=1 AND id!=?",
                                  (user_id,)).fetchone()["n"]
            if admins == 0:
                raise AccountError("There must be at least one admin")
        conn.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if is_admin else 0, user_id))


def delete_user(user_id: int) -> None:
    """Removes the account and its private data. Downloaded tracks stay in the
    shared library — they just lose their tag."""
    with get_conn() as conn:
        row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return
        if row["is_admin"]:
            others = conn.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin=1 AND id!=?",
                                  (user_id,)).fetchone()["n"]
            if others == 0:
                raise AccountError("Can't delete the only admin")
        pl_ids = [r["id"] for r in conn.execute("SELECT id FROM playlists WHERE user_id=?", (user_id,))]
        for pid in pl_ids:
            conn.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
        conn.execute("DELETE FROM playlists WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM user_likes WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM user_kv WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM track_owner WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM shared_device_members WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM jam_members WHERE user_id=? OR host_id=?", (user_id, user_id))
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        conn.execute("DELETE FROM kv_store WHERE key=?", (f"player_state:u:{user_id}",))


# ── Per-user key/value (search-drawer tabs, …) ────────────────────────────────

def user_kv_get(user_id: int, key: str) -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM user_kv WHERE user_id=? AND key=?", (user_id, key)).fetchone()
        return row["value"] if row else None


def user_kv_set(user_id: int, key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO user_kv (user_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
            (user_id, key, value))


# ── Who downloaded a track ────────────────────────────────────────────────────

def set_track_owner(beets_id: int, user_id: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO track_owner (beets_id, user_id) VALUES (?, ?) "
            "ON CONFLICT(beets_id) DO UPDATE SET user_id=excluded.user_id",
            (beets_id, user_id))


def attach_owners(tracks: list[dict]) -> list[dict]:
    """Adds added_by / added_by_id to library track dicts (in place)."""
    if not tracks:
        return tracks
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT t.beets_id, t.user_id, u.username FROM track_owner t "
            "JOIN users u ON u.id = t.user_id").fetchall()
    owners = {r["beets_id"]: r for r in rows}
    for t in tracks:
        o = owners.get(t.get("id"))
        t["added_by"] = o["username"] if o else None
        t["added_by_id"] = o["user_id"] if o else None
    return tracks


# ── Shared speakers ───────────────────────────────────────────────────────────

def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s or "speaker"


def create_shared_device(name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise AccountError("Name required")
    base = _slug(name)
    with get_conn() as conn:
        dev_id, n = base, 2
        while conn.execute("SELECT 1 FROM shared_devices WHERE id=?", (dev_id,)).fetchone():
            dev_id, n = f"{base}-{n}", n + 1
        token = secrets.token_urlsafe(24)
        conn.execute("INSERT INTO shared_devices (id, name, token) VALUES (?, ?, ?)", (dev_id, name, token))
    return get_shared_device(dev_id, with_token=True)


def get_shared_device(dev_id: str, with_token: bool = False) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM shared_devices WHERE id=?", (dev_id,)).fetchone()
        if not row:
            return None
        members = [r["user_id"] for r in conn.execute(
            "SELECT user_id FROM shared_device_members WHERE device_id=?", (dev_id,))]
    out = {"id": row["id"], "name": row["name"], "members": members}
    if with_token:
        out["token"] = row["token"]
    return out


def list_shared_devices(with_token: bool = False) -> list[dict]:
    with get_conn() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM shared_devices ORDER BY name COLLATE NOCASE")]
    return [get_shared_device(i, with_token) for i in ids]


def shared_devices_for(user: dict) -> list[dict]:
    """Speakers this user may drive: admins see all, others only their own."""
    devs = list_shared_devices()
    if user.get("is_admin"):
        return devs
    return [d for d in devs if user["id"] in d["members"]]


def can_use_shared_device(user: dict, dev_id: str) -> bool:
    dev = get_shared_device(dev_id)
    return bool(dev) and (user.get("is_admin") or user["id"] in dev["members"])


def device_by_token(token: str) -> dict | None:
    if not token:
        return None
    with get_conn() as conn:
        rows = conn.execute("SELECT id, token FROM shared_devices").fetchall()
    for r in rows:
        if secrets.compare_digest(r["token"], token):
            return get_shared_device(r["id"])
    return None


def set_shared_device_members(dev_id: str, user_ids: list[int]) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM shared_device_members WHERE device_id=?", (dev_id,))
        for uid in set(user_ids):
            conn.execute("INSERT OR IGNORE INTO shared_device_members (device_id, user_id) VALUES (?, ?)",
                         (dev_id, uid))


def rotate_shared_device_token(dev_id: str) -> str:
    token = secrets.token_urlsafe(24)
    with get_conn() as conn:
        conn.execute("UPDATE shared_devices SET token=? WHERE id=?", (token, dev_id))
    return token


def delete_shared_device(dev_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM shared_device_members WHERE device_id=?", (dev_id,))
        conn.execute("DELETE FROM shared_devices WHERE id=?", (dev_id,))
        conn.execute("DELETE FROM kv_store WHERE key=?", (f"player_state:d:{dev_id}",))


# ── Jam on a person's own player ─────────────────────────────────────────────
# The host is whoever owns the player ("u:<host>"); they invite someone, who
# gets a Join / Decline prompt. A joined guest drives the host's queue exactly
# like the host does (player/routes.py room_for_request lets them in). A guest
# is in at most one jam at a time.

def _enter_jam(conn, user_id: int, host_id: int) -> None:
    """One person, one jam. Going into someone's jam leaves any other and ends
    the person's own (its guests and open invitations go): otherwise two people
    can be guests of each other, each steering a player the other isn't hearing."""
    conn.execute("DELETE FROM jam_members WHERE host_id=?", (user_id,))
    conn.execute("DELETE FROM jam_members WHERE user_id=? AND host_id!=? AND status='joined'",
                 (user_id, host_id))
    # The host may have gone into somebody else's jam since. (If that was this
    # person's own jam, it has just ended above.)
    other = conn.execute("SELECT u.username FROM jam_members j JOIN users u ON u.id = j.host_id "
                         "WHERE j.user_id=? AND j.status='joined'", (host_id,)).fetchone()
    if other:
        raise AccountError(f"They are in {other['username']}'s jam now")   # rolls the rest back
    conn.execute("INSERT INTO jam_members (host_id, user_id, status) VALUES (?, ?, 'joined') "
                 "ON CONFLICT(host_id, user_id) DO UPDATE SET status='joined'", (host_id, user_id))


def jam_invite(host_id: int, user_id: int) -> None:
    if host_id == user_id:
        raise AccountError("You can't invite yourself")
    if not get_user(user_id):
        raise AccountError("No such user")
    with get_conn() as conn:
        host = conn.execute("SELECT u.username FROM jam_members j JOIN users u ON u.id = j.host_id "
                            "WHERE j.user_id=? AND j.status='joined'", (host_id,)).fetchone()
        if host:
            raise AccountError(f"You're in {host['username']}'s jam. Leave it to start your own")
        # Re-inviting someone already in keeps them in.
        conn.execute(
            "INSERT OR IGNORE INTO jam_members (host_id, user_id, status) VALUES (?, ?, 'invited')",
            (host_id, user_id),
        )


def jam_respond(user_id: int, host_id: int, accept: bool) -> bool:
    """Answer an invitation. Returns False when there was none to answer."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM jam_members WHERE host_id=? AND user_id=?", (host_id, user_id)
        ).fetchone()
        if not row:
            return False
        if not accept:
            conn.execute("DELETE FROM jam_members WHERE host_id=? AND user_id=?", (host_id, user_id))
            return True
        _enter_jam(conn, user_id, host_id)
        return True


def jam_join(user_id: int, host_id: int) -> None:
    """Into a jam without an invitation — for a speaker both may use, while it
    plays the host's music (player/devices.py checks that)."""
    if user_id == host_id or not get_user(host_id):
        raise AccountError("No such jam")
    with get_conn() as conn:
        _enter_jam(conn, user_id, host_id)


def jam_remove(host_id: int, user_id: int) -> None:
    """A guest leaving, the host removing a guest, or withdrawing an invite."""
    with get_conn() as conn:
        conn.execute("DELETE FROM jam_members WHERE host_id=? AND user_id=?", (host_id, user_id))


def jam_end(host_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM jam_members WHERE host_id=?", (host_id,))


def jam_hand_over(host_id: int, to_id: int) -> None:
    """The host leaves and a guest becomes the host; the other guests stay.
    Unanswered invitations go: they were to the old host's jam."""
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM jam_members WHERE host_id=? AND user_id=? AND status='joined'",
                            (host_id, to_id)).fetchone():
            raise AccountError("They are no longer in your jam")
        conn.execute("DELETE FROM jam_members WHERE host_id=?", (to_id,))
        conn.execute("DELETE FROM jam_members WHERE host_id=? AND (user_id=? OR status!='joined')",
                     (host_id, to_id))
        conn.execute("UPDATE jam_members SET host_id=? WHERE host_id=?", (to_id, host_id))


def jam_is_guest(user_id: int, host_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM jam_members WHERE host_id=? AND user_id=? AND status='joined'",
            (host_id, user_id),
        ).fetchone() is not None


def jam_guests_can_pick(host_id: int) -> bool:
    """May guests choose the speaker the jam plays on? Yes, unless the host
    turned it off."""
    return kv_get(f"jam_guests_pick:{host_id}") != "0"


def jam_set_guests_can_pick(host_id: int, allowed: bool) -> None:
    kv_set(f"jam_guests_pick:{host_id}", "1" if allowed else "0")


def jam_guest_ids(host_id: int) -> list[int]:
    with get_conn() as conn:
        return [r["user_id"] for r in conn.execute(
            "SELECT user_id FROM jam_members WHERE host_id=? AND status='joined'", (host_id,))]


def jam_joined_host(user_id: int) -> int | None:
    """Whose jam this person is in, if any."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT host_id FROM jam_members WHERE user_id=? AND status='joined'", (user_id,)).fetchone()
    return row["host_id"] if row else None


def jam_state(user_id: int) -> dict:
    """Everything the UI needs about jams for one person:
    guests — people in (or invited to) this person's jam
    invites — jams this person has been invited to and not answered
    joined — the jam this person is in, if any (can_pick: may choose its speaker)
    guests_can_pick — the same permission, as this person gives it to their guests
    """
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT j.host_id, j.user_id, j.status,
                      h.username AS host_name, u.username AS user_name
               FROM jam_members j
               JOIN users h ON h.id = j.host_id
               JOIN users u ON u.id = j.user_id
               WHERE j.host_id = ? OR j.user_id = ?
               ORDER BY j.created_at""",
            (user_id, user_id),
        ).fetchall()
    guests, invites, joined = [], [], None
    for r in rows:
        if r["host_id"] == user_id:
            guests.append({"id": r["user_id"], "username": r["user_name"], "status": r["status"]})
        elif r["status"] == "invited":
            invites.append({"host_id": r["host_id"], "host_name": r["host_name"]})
        else:
            joined = {"host_id": r["host_id"], "host_name": r["host_name"], "room": f"u:{r['host_id']}",
                      "can_pick": jam_guests_can_pick(r["host_id"])}
    return {"guests": guests, "invites": invites, "joined": joined,
            "guests_can_pick": jam_guests_can_pick(user_id)}

