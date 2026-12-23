"""Grail's words in other languages.

Every text a person reads is written in English in the code and wrapped:
tr("…") in the server, _("…") in the web pages, tr("…") in the web's scripts, L("…")
on iPhone and tr("…") on Android. locales/<code>.json holds one language:
the English text as the key, the translation as the value. A text with a
number in it names its parts {0}, {1}…; when a translation changes with the
number (1 трек, 2 треки, 5 треків) its value is a set of forms, picked by the
first number: {"one": …, "few": …, "many": …, "other": …}.

All three apps and the server read the same files, so a new language is one
file in locales/ and one line in locales/languages.json. What is missing from
a file stays in English.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
DEFAULT = "en"
COOKIE = "grail_lang"
# The apps send the language picked in their Settings with every call.
HEADER = "X-Grail-Lang"


@lru_cache(maxsize=1)
def languages() -> list[dict]:
    """[{"code": "en", "name": "English"}, {"code": "uk", "name": "Українська"}]"""
    with open(os.path.join(DIR, "languages.json"), encoding="utf-8") as f:
        return json.load(f)


def codes() -> list[str]:
    return [l["code"] for l in languages()]


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict:
    # English is the code's own text: en.json only holds forms that change
    # with a number ("1 track" / "2 tracks").
    if lang not in codes():
        return {}
    try:
        with open(os.path.join(DIR, f"{lang}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def catalog_version() -> int:
    """Changes when a language file does: the web keeps the words until then."""
    try:
        return max(int(os.path.getmtime(os.path.join(DIR, n)))
                   for n in os.listdir(DIR) if n.endswith(".json"))
    except (OSError, ValueError):
        return 0


def plural_form(lang: str, n) -> str:
    try:
        n = abs(int(n))
    except (TypeError, ValueError):
        return "other"
    if lang in ("uk", "ru", "be"):
        if n % 10 == 1 and n % 100 != 11:
            return "one"
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return "few"
        return "many"
    return "one" if n == 1 else "other"


_ARG = re.compile(r"\{(\d+)\}")


def translate(text: str, *args, lang: str = DEFAULT) -> str:
    value = catalog(lang).get(text, text) if text else text
    if isinstance(value, dict):
        first = next((a for a in args if isinstance(a, (int, float))
                      or (isinstance(a, str) and a.isdigit())), None)
        form = plural_form(lang, first)
        value = (value.get(form) or value.get("other") or value.get("many")
                 or text)
    if args:
        value = _ARG.sub(lambda m: str(args[int(m.group(1))])
                         if int(m.group(1)) < len(args) else m.group(0), value)
    return value


def pick(accept: str | None = None, chosen: str | None = None) -> str:
    """The language to answer in: the one picked in Settings, else the
    first one the browser or phone asks for that Grail has, else English."""
    have = codes()
    if chosen and chosen in have:
        return chosen
    for part in (accept or "").split(","):
        code = part.split(";")[0].strip().lower().split("-")[0]
        if code in have:
            return code
    return DEFAULT


def request_lang() -> str:
    """The language of the request being answered (English outside one)."""
    try:
        from flask import g, has_request_context, request
    except ImportError:
        return DEFAULT
    if not has_request_context():
        return DEFAULT
    lang = getattr(g, "lang", None)
    if lang is None:
        lang = pick(request.headers.get("Accept-Language"),
                    request.headers.get(HEADER) or request.cookies.get(COOKIE))
        g.lang = lang
    return lang


def tr(text: str, *args) -> str:
    """The text in the language of the request being answered."""
    return translate(text, *args, lang=request_lang())


@lru_cache(maxsize=None)
def _patterns(lang: str) -> list:
    """Keys with {0}… as patterns, longest first, for texts made elsewhere."""
    out = []
    for key in catalog(lang):
        if "{" in key:
            parts = re.split(r"(\{\d+\})", key)
            rx = "".join("(.+?)" if _ARG.fullmatch(p) else re.escape(p) for p in parts)
            order = [int(p[1:-1]) for p in parts if _ARG.fullmatch(p)]
            out.append((re.compile("^" + rx + "$", re.S), key, order))
    out.sort(key=lambda x: -len(x[1]))
    return out


def tr_any(text, lang: str | None = None):
    """Like tr, for a text already put together (a section title with a
    name in it): matched against the keys with {0}… The parts are translated
    too when they are words Grail knows ("dark")."""
    if not isinstance(text, str) or not text:
        return text
    lang = lang or request_lang()
    words = catalog(lang)
    if not words:
        return text
    if text in words:
        return translate(text, lang=lang)
    for rx, key, order in _patterns(lang):
        m = rx.match(text)
        if m:
            args = [None] * len(order)
            for pos, n in enumerate(order):
                part = m.group(pos + 1)
                args[n] = translate(part, lang=lang) if part in words else part
            return translate(key, *args, lang=lang)
    return text
