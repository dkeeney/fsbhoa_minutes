#!/usr/bin/python3
"""committee_profile.py - build or refresh a committee's CLAUDE.md (background for drafting minutes)
from its past minutes in Hoa_Data (read-only) and the current committee charters.

Runs on testbed (as pi, with pi's Claude login). Claude runs with no tools: everything goes in on
stdin, the file comes back on stdout. Output goes to OUT_DIR for review, never straight to the share.

  committee_profile.py corpus <key>     extract the text only (shows what would be used)
  committee_profile.py build <key>      corpus + Claude -> OUT_DIR/<slug>/CLAUDE.md
  committee_profile.py list             committees and their minutes counts
"""
import datetime as dt, hashlib, os, re, subprocess, sys, tempfile

SHARE = os.environ.get("SHARE", "/mnt/shared")
HOA = f"{SHARE}/Hoa_Data/Committees"
CHARTERS = f"{HOA}/1.ADMIN/Charters/FSB Committee Charters Updated 4.22.2026.pdf"
OUT_DIR = os.environ.get("OUT_DIR", "/tmp/committee-profiles")
CLAUDE = os.path.expanduser("~/.local/bin/claude")
HERE = os.path.dirname(os.path.abspath(__file__))
RECENT_FROM = dt.date(2023, 1, 1)      # every set of minutes from here on
OLD_FROM = 2016                        # before RECENT_FROM: one sample per year from here
MAX_CHARS = 380_000                    # newest first until this much text

# key: (Hoa_Data folder, roster name, folder slug under Automation/claude/committees)
COMMITTEES = {
    "arc":        ("ARC Committee", "ARC", "arc"),
    "landscape":  ("Landscape Committee", "Landscape", "landscape"),
    "social":     ("Social Committee", "Social", "social"),
    "facilities": ("Facilities Committee", "Facilities", "facilities"),
    "rules":      ("Rules and Regulations", "Rules & Regulations", "rules-regulations"),
    "it":         ("I.T. Committee", "IT/Website", "it-website"),
    "newsletter": ("Newsletter Committee", "Newsletter", "newsletter"),
    "financial":  ("Financial Committee", "Financial", "financial"),
    "turf":       ("Ad Hoc Nonfunctional Turf Compliance Com", "Ad Hoc Non-functional Turf Compliance Committee",
                   "ad-hoc-non-functional-turf-compliance-committee"),
}
EXT = (".docx", ".pdf", ".doc", ".txt")
# extra instructions for a committee's "Standing sections" (dkeen 2026-11-21: all use the staff format)
FORMAT_NOTES = {
    "it": ("NOTE: until November 2026 the IT/Website Committee's chair wrote its minutes in his own style "
           "(attendance by role with '(present)', a 'Monthly work' backup list, and 'Active Projects' as running "
           "logs of dated lines). From now on it follows the standard staff format like every other committee. "
           "So do NOT describe the old style. Instead propose its standing sections in the standard format: "
           "III. Monthly Work (one short paragraph or lettered lines: which backups and the 911 test were done, "
           "with dates and who), IV. Old Business (each open project a lettered item with its current status), "
           "V. New Business, VI. Adjournment. Say that its earlier minutes use a different layout and are useful "
           "for content only."),
    "newsletter": ("NOTE: recent Newsletter minutes were written by a member acting as scribe, in a short style; "
                   "its 2023-2024 minutes were staff-recorded. Follow the standard staff format; use the recent "
                   "minutes for content and recurring wording (e.g. the standard 'Continuing Business' review paragraph)."),
}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                       "oct", "nov", "dec"], 1)}


def text_of(path):
    low = path.lower()
    try:
        if low.endswith(".docx"):
            import docx
            d = docx.Document(path)
            parts = [p.text for p in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
            return "\n".join(parts)
        if low.endswith(".pdf"):
            return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                                  timeout=120).stdout.decode("utf-8", "replace")
        if low.endswith(".doc"):
            return subprocess.run(["catdoc", "-w", path], capture_output=True,
                                  timeout=120).stdout.decode("utf-8", "replace")
        return open(path, errors="replace").read()
    except Exception as e:
        return ""


def date_of(path):
    """Meeting date from the file name if it has one, else the file's modified date."""
    name = os.path.basename(path)
    m = re.search(r"(20\d\d)[-_. ](\d{1,2})[-_. ](\d{1,2})", name)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"\b(\d{1,2})[-_.](\d{1,2})[-_.](\d{2,4})\b", name)
        if m:
            mo, d, y = map(int, m.groups())
            y += 2000 if y < 100 else 0
        else:
            m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)", name, re.I)
            if m:
                mo, d, y = MONTHS[m.group(1).lower()[:3]], int(m.group(2)), int(m.group(3))
            else:
                return dt.date.fromtimestamp(os.path.getmtime(path)), "file date"
    try:
        return dt.date(y, mo, d), "name"
    except ValueError:
        return dt.date.fromtimestamp(os.path.getmtime(path)), "file date"


def minutes_files(folder):
    out = []
    for root, dirs, files in os.walk(f"{HOA}/{folder}"):
        for f in files:
            if "minute" in f.lower() and f.lower().endswith(EXT) and not f.startswith("~$"):
                out.append(os.path.join(root, f))
    return out


def corpus(key):
    folder = COMMITTEES[key][0]
    docs, seen = [], set()
    for p in minutes_files(folder):
        day, how = date_of(p)
        if day.year < OLD_FROM:
            continue
        t = re.sub(r"[ \t]+", " ", text_of(p))
        t = re.sub(r"\n\s*\n+", "\n", t).strip()
        if len(t) < 200:
            continue
        h = hashlib.sha1(re.sub(r"\W+", "", t.lower())[:3000].encode()).hexdigest()
        if h in seen:                       # same minutes filed twice (e.g. board packet copies)
            continue
        seen.add(h)
        docs.append((day, os.path.relpath(p, HOA), t))
    recent = [d for d in docs if d[0] >= RECENT_FROM]
    old = {}
    for d in docs:
        if d[0] < RECENT_FROM and (d[0].year not in old or len(d[2]) > len(old[d[0].year][2])):
            old[d[0].year] = d
    chosen = sorted(recent + list(old.values()), key=lambda d: d[0], reverse=True)
    out, total, used = [], 0, []
    for day, rel, t in chosen:
        if total + len(t) > MAX_CHARS:
            continue
        out.append(f"=== Minutes dated {day} (file: {rel}) ===\n{t}\n")
        total += len(t)
        used.append(day)
    info = {"files_found": len(docs), "used": len(used), "chars": total,
            "from": min(used) if used else None, "to": max(used) if used else None,
            "recent_used": sum(1 for d in used if d >= RECENT_FROM)}
    return "\n".join(out), info


def build(key):
    folder, roster_name, sl = COMMITTEES[key]
    text, info = corpus(key)
    charters = subprocess.run(["pdftotext", "-layout", CHARTERS, "-"], capture_output=True).stdout.decode()
    prompt = open(f"{HERE}/profile-prompt.md").read()
    filled = (prompt.replace("{{COMMITTEE}}", roster_name).replace("{{FOLDER}}", folder)
              .replace("{{INFO}}", f"{info['used']} sets of minutes, {info['from']} to {info['to']} "
                                   f"({info['recent_used']} since {RECENT_FROM.year}, the rest one sample per earlier year)")
              .replace("{{FORMAT_NOTE}}", FORMAT_NOTES.get(key, ""))
              .replace("{{CHARTERS}}", charters).replace("{{MINUTES}}", text))
    with tempfile.TemporaryDirectory() as empty:
        r = subprocess.run([CLAUDE, "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence",
                            "--output-format", "text"], input=filled, capture_output=True, text=True,
                           cwd=empty, timeout=1800, env=dict(os.environ, ENABLE_CLAUDEAI_MCP_SERVERS="false"))
    out = re.sub(r"^```(?:markdown|md)?\s*\n|\n```\s*$", "", (r.stdout or "").strip()).strip()
    if r.returncode != 0 or not out.startswith("# "):
        sys.exit(f"{key}: Claude failed rc={r.returncode}: {(r.stderr or out)[-400:]}")
    header = (f"<!-- Background for drafting {roster_name} minutes (fsbhoa_minutes gives this file to Claude).\n"
              f"     Generated {dt.date.today()} by committee_profile.py from {info['used']} sets of minutes in\n"
              f"     Hoa_Data/Committees/{folder} ({info['from']} to {info['to']}) and the committee charters (4.22.2026).\n"
              f"     Edit freely: the chair's corrections are worth more than the generated text. Keep it under\n"
              f"     about 15,000 characters (only the first 20,000 are used). No residents' names or addresses. -->\n\n")
    os.makedirs(f"{OUT_DIR}/{sl}", exist_ok=True)
    with open(f"{OUT_DIR}/{sl}/CLAUDE.md", "w") as fh:
        fh.write(header + out + "\n")
    print(f"{key}: {info} -> {OUT_DIR}/{sl}/CLAUDE.md ({len(out)} chars)")


def main():
    a = sys.argv[1:]
    if not a or a[0] not in ("corpus", "build", "list"):
        sys.exit(__doc__)
    if a[0] == "list":
        for k, (f, n, s) in COMMITTEES.items():
            print(f"{k:11} {len(minutes_files(f)):4} minutes files  {f}")
        return
    keys = list(COMMITTEES) if len(a) < 2 or a[1] == "all" else a[1:]
    for k in keys:
        if a[0] == "corpus":
            text, info = corpus(k)
            print(k, info)
        else:
            build(k)


main()
