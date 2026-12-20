"""Set slskd's Soulseek login from Grail's settings.

slskd (the Soulseek client Grail drives) keeps its own config file. With
remote configuration on (SLSKD_REMOTE_CONFIGURATION=true, as in the bundled
docker-compose.yml) that file can be rewritten through slskd's API, and
slskd applies it at once. So a person types the Soulseek login once, in
Grail's setup or Settings, and never touches slskd.

The login is also kept in Grail's settings.yml, and pushed again on start
when slskd lost it (a fresh slskd volume), so settings.yml stays the one
place it lives.

Plain urllib on purpose: called from Flask request threads and at start.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
import urllib.error
import urllib.request

import yaml

import settings
from config import config

logger = logging.getLogger(__name__)


class SlskdError(RuntimeError):
    pass


def _call(method: str, path: str, body=None, timeout: float = 8) -> tuple[int, str]:
    url = config.slskd.url.rstrip("/") + config.slskd.endpoint(path)
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    key = config.slskd.api_key
    if key:
        req.add_header("X-API-Key", key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        raise SlskdError(f"slskd is not reachable at {config.slskd.url}: {e}") from e


def status() -> dict:
    """{reachable, logged_in, connecting, state, username, error}"""
    try:
        code, text = _call("GET", "/server", timeout=4)
    except SlskdError as e:
        return {"reachable": False, "logged_in": False, "connecting": False,
                "state": "", "username": "", "error": str(e)}
    if code in (401, 403):
        return {"reachable": True, "logged_in": False, "connecting": False, "state": "",
                "username": "", "error": "slskd refused Grail's API key (SLSKD_API_KEY)"}
    server = json.loads(text) if code == 200 else {}
    username = ""
    try:
        c, t = _call("GET", "/options", timeout=4)
        if c == 200:
            username = (json.loads(t).get("soulseek") or {}).get("username") or ""
    except SlskdError:
        pass
    return {
        "reachable": True,
        "logged_in": bool(server.get("isLoggedIn")),
        "connecting": bool(server.get("isConnecting") or server.get("isLoggingIn")),
        "state": server.get("state") or "",
        "username": username,
        "error": "",
    }


def apply_login(username: str, password: str, wait: float = 15) -> dict:
    """Write the login into slskd's config, (re)connect, and wait for the
    outcome. Returns status() plus `error` when the login failed."""
    code, text = _call("GET", "/options/yaml")
    if code in (403, 404, 405):
        raise SlskdError(_REMOTE_OFF)
    if code != 200:
        raise SlskdError(f"slskd answered {code} reading its config")
    current = json.loads(text) if text.startswith('"') else text
    doc = yaml.safe_load(current) or {}
    if not isinstance(doc, dict):
        doc = {}
    soulseek = doc.setdefault("soulseek", {}) or {}
    doc["soulseek"] = soulseek
    soulseek["username"] = username
    soulseek["password"] = password
    new_yaml = yaml.safe_dump(doc, allow_unicode=True, default_flow_style=False, sort_keys=False)
    code, text = _call("PUT", "/options/yaml", new_yaml)
    if code in (403, 405):
        raise SlskdError(_REMOTE_OFF)
    if code != 200:
        raise SlskdError(f"slskd did not take the new config ({code}): {text[:200]}")

    # A new login needs a fresh connection.
    try:
        _call("DELETE", "/server", "Reconnecting with a new login")
    except SlskdError:
        pass
    time.sleep(1)
    _call("PUT", "/server", timeout=20)
    started = time.time()
    st = status()
    while time.time() - started < wait and not st["logged_in"]:
        time.sleep(1)
        st = status()
        # Gave up on its own (wrong password): no point waiting longer.
        if time.time() - started > 4 and not st["connecting"] and "Disconnected" in st["state"]:
            break
    if not st["logged_in"]:
        st["error"] = _login_error() or "Could not log in to Soulseek (check the username and password)"
    return st


_TAKEN = "Wrong password for this Soulseek account"
_NAME_CHARS = "abcdefghijkmnpqrstuvwxyz23456789"


def new_account(tries: int = 4) -> dict:
    """Make up a Soulseek account and log slskd in with it.

    Soulseek has no sign-up: logging in with a name nobody has creates the
    account with that password. A name someone already has answers "invalid
    password", and then another name is tried. Returns status() with the
    `password` added on success, or with `error`."""
    st: dict = {}
    for _ in range(tries):
        user = "grail_" + "".join(secrets.choice(_NAME_CHARS) for _ in range(7))
        password = secrets.token_urlsafe(12)
        st = apply_login(user, password)
        if st.get("logged_in"):
            st["username"] = user
            st["password"] = password
            return st
        if not (st.get("error") or "").startswith(_TAKEN):
            break
    return st


def _login_error() -> str:
    """slskd's last words about the login, if it logged a reason."""
    try:
        code, text = _call("GET", "/logs", timeout=4)
        if code != 200:
            return ""
        for entry in reversed(json.loads(text)[-40:]):
            msg = entry.get("message") or ""
            if "INVALIDPASS" in msg or "Invalid password" in msg:
                return "Wrong password for this Soulseek account (the name is taken by someone else, or the password differs)"
            if "INVALIDUSERNAME" in msg:
                return "Soulseek did not accept this username"
    except Exception:
        pass
    return ""


def sync_on_start() -> None:
    """If settings.yml has a Soulseek login and slskd is not logged in with
    it, push it. Quiet when there is nothing to do or slskd is not ours to
    configure."""
    user, pw = settings.get("soulseek_username"), settings.get("soulseek_password")
    if not (user and pw):
        return
    for _ in range(30):                 # slskd may still be starting
        st = status()
        if st["reachable"]:
            break
        time.sleep(2)
    else:
        logger.warning("slskd not reachable; the Soulseek login was not applied")
        return
    if st["logged_in"] and st["username"] == user:
        return
    try:
        st = apply_login(user, pw)
        if st["logged_in"]:
            logger.info("Soulseek: logged in as %s", user)
        else:
            logger.warning("Soulseek login as %s failed: %s", user, st["error"])
    except SlskdError as e:
        logger.warning("Soulseek login not applied: %s", e)


_REMOTE_OFF = ("slskd does not allow changing its config from Grail. Start it with "
               "SLSKD_REMOTE_CONFIGURATION=true (the bundled docker-compose.yml does), "
               "or put the login in slskd's own slskd.yml.")
