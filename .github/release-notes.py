"""Release notes from the commits since the previous release, grouped by what
they touch: the subject's "iOS:" / "Web:" / "Android:" in front says where;
the rest is the server. Commits about the build itself (Mirror:, Image:,
CI:, Build:, or "Android: build fix …") are left out. Usage: python3 .github/release-notes.py v1.2.3 > notes.md
"""
import re
import subprocess
import sys

tag = sys.argv[1]
repo = sys.argv[2] if len(sys.argv) > 2 else ""


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()


prev = git("describe", "--tags", "--abbrev=0", "--match", "v*", f"{tag}^")
span = f"{prev}..{tag}" if prev else tag
subjects = [s for s in git("log", "--no-merges", "--format=%s", span).splitlines()
            if s.strip() and not s.startswith("Release ")       # the commit a tag sits on
            and "[skip ci]" not in s and "readme" not in s.casefold()]   # build and docs only

GROUPS = [("iPhone", ("ios",)), ("Android", ("android",)), ("Web", ("web",)), ("Server", ())]
SKIP = ("mirror", "image", "ci", "readme", "release", "build")
# A fix that only makes the build pass says nothing to people using Grail.
BUILD_ONLY = re.compile(r"^(build fix|fix the build|import |so it compiles)|\bso it compiles$|\bcompiles? again$", re.I)
out: dict[str, list[str]] = {g: [] for g, _ in GROUPS}
# "iOS: …; Server: …; CI: …" is several notes: split where an area starts.
AREA_AT = re.compile(r";\s+(?=(?:iOS|Android|Web|Server|CI|Image|Mirror)(?:, ?\w+)*:\s)")
parts = [p.strip() for s in reversed(subjects) for p in AREA_AT.split(s)]   # oldest first
for s in parts:
    s = re.sub(r"^Server:\s+", "", s)     # Server is where a note goes by default
    m = re.match(r"^([A-Za-z][\w ,/+-]{0,24}):\s+(.*)$", s)
    area, text = (m.group(1).lower(), m.group(2)) if m else ("", s)
    if area in SKIP or BUILD_ONLY.search(text):
        continue
    areas = [x.strip() for x in area.split(",")]       # "iOS, Android: …" goes in both
    groups = [g for g, keys in GROUPS if any(x in keys for x in areas)] or ["Server"]
    for group in groups:
        line = s if group == "Server" else text            # "YouTube: …" keeps saying what it is about
        out[group].append(line[:1].upper() + line[1:])

lines = []
for g, _ in GROUPS:
    if out[g]:
        lines += [f"### {g}", ""] + [f"- {t}" for t in out[g]] + [""]
if not lines:
    lines = ["Fixes and improvements.", ""]
lines.append("**Updating:** the server in Settings → Updates; the Android app offers it "
             "in its Settings; on iPhone, SideStore updates Grail from its source.")
if prev and repo:
    lines += ["", f"All changes: https://github.com/{repo}/compare/{prev}...{tag}"]
print("\n".join(lines))
