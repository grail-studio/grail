"""Which texts are still missing from a language file.

    python i18n_keys.py            # count missing per language
    python i18n_keys.py uk         # list what uk.json lacks, as JSON to fill in
    python i18n_keys.py uk --unused  # keys in uk.json no code uses any more

Reads the wrapped texts from the server, the web, the iPhone app and the
Android app (see i18n.py for how texts are wrapped).
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# (folder, file endings, pattern of a wrapped text)
SOURCES = [
    (os.path.join(HERE), (".py",), r"""\b(?:tr|tr_any)\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""),
    (os.path.join(HERE, "web"), (".html",), r"""\b_\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""),
    (os.path.join(HERE, "web"), (".js", ".html"), r"""(?<![\w.$])tr\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""),
    (os.path.join(ROOT, "ios"), (".swift",), r"""\bL\(\s*("(?:[^"\\]|\\.)*")"""),
    (os.path.join(ROOT, "android"), (".kt",), r"""\btr\(\s*("(?:[^"\\$]|\\.)*")"""),
]
SHOWN_FIELDS = {"title", "subtitle", "reason", "message", "error", "label", "help", "note"}


def _text(node) -> str | None:
    """A str constant, or an f-string as a key with {0}, {1}…"""
    import ast
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out, n = "", 0
        for v in node.values:
            if isinstance(v, ast.Constant):
                out += str(v.value)
            else:
                out += "{%d}" % n
                n += 1
        return out
    return None


def server_texts() -> set[str]:
    """Texts the server sends without tr(): error replies, Discover and mood
    titles, the settings' names and help (web/app.py translates them on the
    way out, see _err, _localized_section, api_moods, _settings_payload)."""
    import ast
    keys: set[str] = set()
    for name in ("web/app.py", "discover_home.py", "moods.py", "settings.py", "updates.py"):
        tree = ast.parse(open(os.path.join(HERE, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if fn == "_err" and node.args:
                    keys.add(_text(node.args[0]) or "")
                if fn == "Setting":
                    for a in node.args[2:4]:
                        keys.add(_text(a) or "")
                    for kw in node.keywords:
                        if kw.arg in ("label", "help"):
                            keys.add(_text(kw.value) or "")
            if isinstance(node, ast.Dict) and name != "web/app.py":
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and k.value in SHOWN_FIELDS:
                        keys.add(_text(v) or "")
                    if name == "settings.py" and isinstance(v, ast.Constant) and isinstance(v.value, str):
                        keys.add(v.value)          # GROUPS
            if name == "moods.py" and isinstance(node, ast.Tuple) and len(node.elts) == 4:
                for e in node.elts[1:3]:
                    keys.add(_text(e) or "")
    return {k for k in keys if re.search(r"[A-Za-z]{2}", k)}


def unquote(lit: str) -> str:
    body = lit[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), body)


def used() -> set[str]:
    keys: set[str] = set()
    for folder, ends, pat in SOURCES:
        rx = re.compile(pat)
        for dirpath, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d not in ("tests", "build", ".gradle", "__pycache__", "node_modules")]
            for name in files:
                if name.endswith(ends) and name != "i18n_keys.py":
                    with open(os.path.join(dirpath, name), encoding="utf-8") as f:
                        for m in rx.finditer(f.read()):
                            keys.add(unquote(m.group(1)))
    # Names kept as raw values in the apps (enum cases, constants) and put on
    # screen through L(…) / tr(…) later: their line ends with "// shown".
    for app, ends in ((os.path.join(ROOT, "ios"), ".swift"), (os.path.join(ROOT, "android"), ".kt")):
        for dirpath, dirs, files in os.walk(app):
            dirs[:] = [d for d in dirs if d not in ("build", ".gradle")]
            for name in files:
                if name.endswith(ends):
                    with open(os.path.join(dirpath, name), encoding="utf-8") as f:
                        for line in f:
                            if line.rstrip().endswith("// shown"):
                                code = line.split("//")[0]
                                keys.update(unquote(m) for m in re.findall(r'"(?:[^"\\]|\\.)*"', code))
    keys |= server_texts()
    keys.discard("")
    return keys


def main() -> None:
    sys.path.insert(0, HERE)
    import i18n
    keys = used()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    langs = args or [c for c in i18n.codes() if c != i18n.DEFAULT]
    for lang in langs:
        have = i18n.catalog(lang)
        if "--unused" in sys.argv:
            print(json.dumps(sorted(k for k in have if k not in keys), ensure_ascii=False, indent=1))
        elif args:
            print(json.dumps({k: "" for k in sorted(keys) if k not in have}, ensure_ascii=False, indent=1))
        else:
            print(f"{lang}: {len([k for k in keys if k in have])}/{len(keys)} translated")


if __name__ == "__main__":
    main()
