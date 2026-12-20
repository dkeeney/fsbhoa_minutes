#!/usr/bin/python3
"""fsbhoa_minutes: committee meeting transcript -> draft minutes -> the committee chair.

Plan and rules: Automation/claude/jobs/2026-11-13-meeting-minutes-automation/task.md
Runs on nas as the `minutes` user (no sudo), every 15 min from fsbhoa-minutes.timer.

Safety, in short:
  * The script, never Claude, decides who gets mail: the roster's Chairperson (or a chair in
    minutes-overrides.txt), plus the trial copy and notices to the admin from config.ini.
  * Claude gets NO tools, no MCP servers and no session history. It only receives text on stdin
    (instructions + reference + transcript) and returns the draft on stdout.
  * Email is untrusted. The sender check is a noise filter, not security (From can be faked).

Usage:
  minutes.py run                       check the mailbox, process new transcripts (timer)
  minutes.py eml FILE [--send]         process one saved email; without --send the outgoing
                                       mail is written to ./outbox/ instead of sent (testing)
  minutes.py roster                    show committees found in the roster (no personal data)
  minutes.py cleanup                   only the 60-day clean-up
"""
import configparser, datetime as dt, email, email.policy, email.utils, fcntl, glob, html.parser
import imaplib, io, json, os, re, shutil, smtplib, subprocess, sys, tempfile, traceback
from email.message import EmailMessage

HOME = os.path.expanduser("~")
CONF_DIR = os.environ.get("MINUTES_CONF", f"{HOME}/.config/fsbhoa/minutes")
STATE_DIR = os.environ.get("MINUTES_STATE", f"{HOME}/.local/state/fsbhoa-minutes")
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_TRIES = 3
RETENTION_DAYS = 60
MIN_TRANSCRIPT_CHARS = 100
MAX_TRANSCRIPT_CHARS = 400_000
SUBJECT_KEY = "meeting transcript"   # the documented form; is_transcript_subject() accepts more (2026-12-20)
SUBJECT_WORDS = ("meeting", "minutes", "transcript")


def is_transcript_subject(subject):
    """dkeen 2026-12-20: any combination of Meeting / minutes / transcript:
    "transcript" anywhere, or "meeting" together with "minutes". Never our own drafts or
    replies to them ("DRAFT minutes, ..."), and not "minutes" or "meeting" alone."""
    s = re.sub(r"(?i)^(\s*(re|fwd?|fw)\s*:\s*)+", "", subject or "").lower()
    if "draft minutes" in s:
        return False
    w = set(re.findall(r"[a-z]+", s))
    return "transcript" in w or {"meeting", "minutes"} <= w


MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
MAX_PREVIOUS_CHARS = 40_000
MAX_AGENDA_CHARS = 30_000
# roster committee (normalized) -> its folder under Hoa_Data/Committees, where the office files
# the approved minutes. More can be added in minutes-overrides.txt ("hoafolder").
HOA_FOLDERS = {
    "arc": "ARC Committee", "landscape": "Landscape Committee", "social": "Social Committee",
    "facilities": "Facilities Committee", "rules and regulations": "Rules and Regulations",
    "it website": "I.T. Committee", "newsletter": "Newsletter Committee",
    "financial": "Financial Committee",
    "ad hoc non functional turf compliance": "Ad Hoc Nonfunctional Turf Compliance Com",
}


# ---------------------------------------------------------------- config, state, log
def load_config():
    cp = configparser.ConfigParser()
    if not cp.read(f"{CONF_DIR}/config.ini"):
        sys.exit(f"missing {CONF_DIR}/config.ini (copy config.ini.example)")
    c = {
        "account": cp.get("mail", "account"),
        "imap_host": cp.get("mail", "imap_host", fallback="imap.gmail.com"),
        "smtp_host": cp.get("mail", "smtp_host", fallback="smtp.gmail.com"),
        "from_name": cp.get("mail", "from_name", fallback="FSBHOA Minutes"),
        # address committees see (e.g. a forwarder to the mailbox); default = the mailbox itself (2026-12-20)
        "from_address": cp.get("mail", "from_address", fallback="").strip(),
        "admin": cp.get("mail", "admin"),
        "trial_copy": cp.get("mail", "trial_copy", fallback="").strip(),
        "share": cp.get("paths", "share"),
        "claude": cp.get("claude", "bin", fallback=f"{HOME}/.local/bin/claude"),
        "claude_timeout": cp.getint("claude", "timeout", fallback=900),
        "claude_model": cp.get("claude", "model", fallback="").strip(),
    }
    s = c["share"]
    c["roster_dir"] = f"{s}/Hoa_Data/Committees/1.ADMIN/Committee Rosters and Seminars/Rosters"
    c["committees"] = cp.get("paths", "committees", fallback=f"{s}/Automation/claude/committees")
    c["overrides"] = f"{c['committees']}/minutes-overrides.txt"
    c["glossary"] = f"{c['committees']}/minutes-glossary.md"
    c["log"] = f"{c['committees']}/minutes-log.txt"
    return c


def password():
    # Gmail app passwords are shown with spaces (dropped); other mailboxes (Bluehost, since
    # 2026-12-20) use the password exactly as stored.
    with open(f"{CONF_DIR}/password") as fh:
        pw = fh.read().rstrip("\n")
    return pw.replace(" ", "") if load_config()["account"].lower().endswith("@gmail.com") else pw


def load_state():
    try:
        with open(f"{STATE_DIR}/state.json") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"tries": {}, "notified": {}, "done": {}}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = f"{STATE_DIR}/state.json.tmp"
    with open(tmp, "w") as fh:
        json.dump(st, fh, indent=1)
    os.replace(tmp, f"{STATE_DIR}/state.json")


def log(c, text):
    """One line per event. No resident data: dates, committee names and status only."""
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M} {text}"
    print(line)
    try:
        with open(c["log"], "a") as fh:
            fh.write(line + "\n")
    except OSError as e:
        print(f"(log not written: {e})", file=sys.stderr)


# ---------------------------------------------------------------- roster + overrides
def norm(s):
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\bcommittee\b|\bcomm\b", " ", s)
    return " ".join(re.findall(r"[a-z0-9]+", s))


def slug(name):
    return "-".join(re.findall(r"[a-z0-9]+", name.lower())) or "committee"


def roster_file(c):
    files = [f for f in glob.glob(f"{c['roster_dir']}/*Committee Member Contact*.xlsx")
             if not os.path.basename(f).startswith("~$")]
    if not files:
        raise RuntimeError("no roster spreadsheet found")
    def key(f):
        years = re.findall(r"(\d{4})-(\d{4})", os.path.basename(f))
        return (max((int(b) for _, b in years), default=0), os.path.getmtime(f))
    return max(files, key=key)


def roster_role(a):
    """Column A label -> role for the minutes (the office spells liaison two ways)."""
    low = a.lower()
    if "chair" in low:
        return "Committee Chair"
    if "liai" in low or "liasion" in low:
        return "Board Liaison"
    if "web" in low:
        return "Website Assistant"
    return "Committee Member"


def load_roster(c):
    """{committee name: {"chair": email or None, "members": [(first last, email)]}} from the
    newest year sheet. Opened read-only (Hoa_Data is read-only for us)."""
    import openpyxl
    path = roster_file(c)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    years = [n for n in wb.sheetnames if re.fullmatch(r"\s*\d{4}\s*-\s*\d{4}\s*", n)]
    ws = wb[max(years, key=lambda n: int(n.strip()[-4:]))] if years else wb[wb.sheetnames[-1]]
    out, cur = {}, None
    for row in ws.iter_rows(values_only=True):
        cells = [("" if v is None else str(v).strip()) for v in (list(row) + [None] * 5)[:5]]
        a, last, first, mail = cells[0], cells[1], cells[2], cells[3]
        if a.lower() == "committee" and last.lower().startswith("last"):
            continue                                            # header row
        if a and a.lower() != "chairperson" and "chair" not in a.lower() and not (last or first or mail):
            name = re.split(r"\s*-(?=\s|\d)", a, maxsplit=1)[0].strip()  # "IT/Website- 2nd Mon" -> "IT/Website"
            cur = out.setdefault(name, {"chair": None, "members": [], "roles": {}})
            continue
        if cur is None or not (last or first):
            continue
        m = re.search(r"[\w.+'-]+@[\w-]+(\.[\w-]+)+", mail)
        addr = m.group(0).lower() if m else None
        cur["members"].append((f"{first} {last}".strip(), addr))
        cur["roles"][f"{first} {last}".strip()] = roster_role(a)
        if "chair" in a.lower() and addr and not cur["chair"]:
            cur["chair"] = addr
    wb.close()
    return out, os.path.basename(path), ws.title


def load_overrides(c):
    """minutes-overrides.txt (dkeen maintains it, on the share):
         alias  <what people type> = <roster committee name>
         sender <committee or *>   = <email>        extra allowed sender (or *@domain for a whole domain)
         chair  <committee>        = <email>        chair override (also creates a committee
                                                    that isn't in the roster, e.g. Test)
         hoafolder <committee>     = <folder>       its folder under Hoa_Data/Committees (where
                                                    the office files its minutes), if not built in
    """
    ov = {"alias": {}, "sender": {}, "chair": {}, "hoafolder": dict(HOA_FOLDERS)}
    try:
        with open(c["overrides"]) as fh:
            for ln in fh:
                ln = ln.split("#", 1)[0].strip()
                m = re.match(r"(alias|sender|chair|hoafolder)\s+(.+?)\s*=\s*(\S.*)$", ln, re.I)
                if not m:
                    continue
                kind, left, right = m.group(1).lower(), m.group(2).strip(), m.group(3).strip()
                if kind == "alias":
                    ov["alias"][norm(left)] = right
                elif kind == "sender":
                    ov["sender"].setdefault(left if left == "*" else norm(left), []).append(right.lower())
                elif kind == "hoafolder":
                    ov["hoafolder"][norm(left)] = right
                else:
                    ov["chair"][norm(left)] = (left, right.lower())
    except FileNotFoundError:
        pass
    return ov


def committees(c):
    roster, rfile, sheet = load_roster(c)
    ov = load_overrides(c)
    for key, (name, addr) in ov["chair"].items():
        match = next((n for n in roster if norm(n) == key), None)
        if match:
            roster[match]["chair"] = addr
        else:
            roster[name] = {"chair": addr, "members": []}
    return roster, ov, f"{rfile} / {sheet}"


def find_committee(text, roster, ov):
    t = norm(text)
    if not t:
        return None
    if t in ov["alias"]:
        t = norm(ov["alias"][t])
    for name in roster:
        cands = {norm(name)} | {norm(p) for p in re.split(r"[/&,]| and ", name) if norm(p)}
        if t in cands:
            return name
    return None


def sender_in(sender, addrs):
    """Exact address, or a whole domain written as *@domain (e.g. *@pmpmanage.com, 2026-12-20)."""
    sender = (sender or "").lower()
    return sender in addrs or any(a.startswith("*@") and sender.endswith(a[1:]) for a in addrs)


def allowed_senders(name, info, ov):
    s = {a for _, a in info["members"] if a}
    if info["chair"]:
        s.add(info["chair"])
    s.update(ov["sender"].get("*", []))
    s.update(ov["sender"].get(norm(name), []))
    return s


def guess_committee(sender, transcript, roster, ov):
    """No committee in the subject (dkeen 2026-12-20): work it out from the sender, then the transcript.
    1. The sender is on exactly one committee roster: that committee.
    2. On several (or a "sender *" address): the one whose roster names appear in the transcript (roll
       call), only if clearly ahead (2+ names and at least twice the next). Otherwise (None, why-not).
    Committees with no roster (e.g. "Test", made by a chair override) are only used when named."""
    def own(name, info):          # sender is on this committee (not just a "sender *" address)
        return (sender in {a for _, a in info["members"] if a} or sender == info.get("chair")
                or sender_in(sender, ov["sender"].get(norm(name), [])))
    cands = [n for n, i in roster.items() if i["members"] and own(n, i)]
    if len(cands) == 1:
        return cands[0], f"the sender's committee roster (the sender is on {cands[0]} only)"
    if not cands and sender_in(sender, ov["sender"].get("*", [])):
        cands = [n for n, i in roster.items() if i["members"]]
    if not cands:
        return None, "the sender is not on any committee roster"
    low = transcript.lower()

    def named(person):
        parts = [w for w in re.findall(r"[a-z][a-z'-]+", person.lower())]
        if not parts:
            return False
        full = r"\b" + r"\s+".join(map(re.escape, parts)) + r"\b"
        last = parts[-1]
        return bool(re.search(full, low)) or (len(last) >= 4 and re.search(r"\b" + re.escape(last) + r"\b", low))

    score = {n: sum(1 for person, _ in roster[n]["members"] if named(person)) for n in cands}
    ranked = sorted(cands, key=lambda n: -score[n])
    best = ranked[0]
    second = score[ranked[1]] if len(ranked) > 1 else 0
    summary = ", ".join(f"{n} {score[n]}/{len(roster[n]['members'])}" for n in ranked)
    if score[best] >= 2 and second * 2 <= score[best]:
        return best, f"the sender's committees and the names in the transcript ({summary} roster names found)"
    return None, f"could not tell which committee (sender's committees, roster names found: {summary})"


# ---------------------------------------------------------------- subject -> committee, date
DATE_RES = [
    (r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", "ymd"),
    (r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", "mdy"),
    (r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", "Mdy"),
]


def parse_subject(subject, sent):
    """'Meeting transcript, IT Committee, November 9' -> ('IT Committee', date, guessed?)"""
    rest = re.sub(r"(?i)^\s*(re|fwd?|fw)\s*:\s*", "", subject or "").strip()
    # drop the key words (any order/combination), keep the committee and date part
    rest = re.sub(r"(?i)\b(meeting|minutes|transcript)\b", " ", rest)
    rest = re.sub(r"(?i)^[\s,:;.\-]*(\b(?:of|for)\b)?[\s,:;.\-]*", "", rest).strip()
    day, span = None, None
    for rx, kind in DATE_RES:
        m = re.search(rx, rest, re.I)
        if not m:
            continue
        try:
            if kind == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            elif kind == "mdy":
                mo, d = int(m.group(1)), int(m.group(2))
                y = int(m.group(3)) if m.group(3) else None
                if y is not None and y < 100:
                    y += 2000
            else:
                mo, d = MONTHS[m.group(1).lower()], int(m.group(2))
                y = int(m.group(3)) if m.group(3) else None
            if y is None:
                y = sent.year
                if dt.date(y, mo, d) > sent + dt.timedelta(days=1):
                    y -= 1
            day, span = dt.date(y, mo, d), m.span()
            break
        except ValueError:
            continue
    name = rest if span is None else rest[:span[0]] + rest[span[1]:]
    name = re.sub(r"\s+", " ", re.sub(r"[,;:()\-–—]+", " ", name)).strip()
    if day is None:
        return name, sent, True
    return name, day, False


# ---------------------------------------------------------------- transcript extraction
class _Strip(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0
    def handle_starttag(self, tag, a):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("br", "p", "div", "li", "tr"):
            self.out.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
    def handle_data(self, d):
        if not self.skip:
            self.out.append(d)


def html_to_text(h):
    p = _Strip()
    p.feed(h)
    return re.sub(r"\n{3,}", "\n\n", "".join(p.out)).strip()


AUDIO_EXT = (".m4a", ".mp3", ".wav", ".aac", ".ogg", ".amr", ".3gp", ".flac", ".caf")


FWD_MARK = re.compile(r"(?im)^\s*(?:-{2,}\s*(?:forwarded message|original message)\s*-{2,}|_{10,}|begin forwarded message:)\s*$")


def forwarded_info(msg):
    """A forwarded transcript (dkeen 2026-12-20: staff may forward one from fsbhoa@gmail.com).
    Returns {"from": addr or "", "name": display name, "subject": ..., "date": date or None} of the
    ORIGINAL email, from an attached email (Outlook "forward as attachment") or the forwarded-message
    header in the body (Gmail "---------- Forwarded message ---------", Outlook "-----Original
    Message-----" / "_____", Apple "Begin forwarded message:"). None if not forwarded."""
    for part in msg.iter_attachments():
        if part.get_content_type() == "message/rfc822":
            inner = part.get_content()
            name, addr = email.utils.parseaddr(str(inner.get("From", "")))
            try:
                d = email.utils.parsedate_to_datetime(str(inner.get("Date"))).astimezone().date()
            except Exception:
                d = None
            return {"from": addr.lower(), "name": name, "subject": str(inner.get("Subject", "")), "date": d}
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is None:
        return None
    text = body.get_content()
    if body.get_content_type() == "text/html":
        text = html_to_text(text)
    mk = FWD_MARK.search(text)
    if not mk:
        return None
    head = {}
    for ln in text[mk.end():].lstrip("\n").splitlines()[:14]:
        mt = re.match(r"\s*\**\s*(from|date|sent|subject)\s*:\**\s*(.*)$", ln, re.I)
        if mt and mt.group(1).lower() not in head:
            head[mt.group(1).lower()] = mt.group(2).strip()
    if "from" not in head:
        return None
    name, addr = email.utils.parseaddr(head["from"])
    if "@" not in addr:
        mt = re.search(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", head["from"])
        addr = mt.group(0) if mt else ""
    d = None
    when = head.get("date") or head.get("sent") or ""
    for fmt in ("%a, %b %d, %Y at %I:%M %p", "%A, %B %d, %Y %I:%M %p", "%B %d, %Y at %I:%M:%S %p %Z",
                "%a, %d %b %Y %H:%M:%S %z", "%m/%d/%Y %I:%M %p", "%A, %B %d, %Y at %I:%M %p"):
        try:
            d = dt.datetime.strptime(re.sub(r"\s+", " ", when.replace(" ", " ")), fmt).date()
            break
        except ValueError:
            pass
    if d is None and when:
        try:
            d = email.utils.parsedate_to_datetime(when).astimezone().date()
        except Exception:
            mt = re.search(r"([A-Z][a-z]+)\.? (\d{1,2}),? (\d{4})", when)
            if mt and mt.group(1).lower()[:3] in MONTHS:
                d = dt.date(int(mt.group(3)), MONTHS[mt.group(1).lower()[:3]], int(mt.group(2)))
    return {"from": addr.lower(), "name": name or head["from"], "subject": head.get("subject", ""), "date": d}


def extract_transcript(msg):
    """Returns (text, how, problem). Attachments first (.txt .docx .pdf .vtt .srt .md),
    otherwise the message body."""
    texts, how, audio, unsupported = [], [], False, []
    for part in msg.iter_attachments():
        fn = (part.get_filename() or "").strip()
        low = fn.lower()
        ctype = part.get_content_type()
        try:
            if ctype == "message/rfc822":                  # a forwarded email attached (Outlook)
                t, h, _ = extract_transcript(part.get_content())
                if t:
                    texts.append(t)
                    how.append("forwarded email (attached)" + (f": {', '.join(h)}" if h else ""))
                continue
            if low.endswith((".txt", ".text", ".vtt", ".srt", ".md")) or ctype == "text/plain":
                texts.append(part.get_content() if isinstance(part.get_content(), str)
                             else part.get_payload(decode=True).decode("utf-8", "replace"))
            elif low.endswith(".docx"):
                import docx
                d = docx.Document(io.BytesIO(part.get_payload(decode=True)))
                texts.append("\n".join(p.text for p in d.paragraphs))
            elif low.endswith(".pdf") or ctype == "application/pdf":
                r = subprocess.run(["pdftotext", "-layout", "-", "-"], input=part.get_payload(decode=True),
                                   capture_output=True, timeout=120)
                texts.append(r.stdout.decode("utf-8", "replace"))
            elif low.endswith(AUDIO_EXT) or ctype.startswith("audio/"):
                audio = True
                continue
            else:
                unsupported.append(fn or ctype)
                continue
            how.append(f"attachment {os.path.splitext(fn)[1] or ctype}")
        except Exception as e:                                   # a bad attachment
            unsupported.append(f"{fn or ctype} ({type(e).__name__})")
    text = "\n\n".join(t.strip() for t in texts if t and t.strip())
    if not text:                      # the body: plain part, or the HTML part if plain is empty
        for kind in ("plain", "html"):
            body = msg.get_body(preferencelist=(kind,))
            if body is None:
                continue
            content = body.get_content()
            t = html_to_text(content) if kind == "html" else content.strip()
            if len(t) >= MIN_TRANSCRIPT_CHARS or not text:
                text, how = t, [f"email body ({kind})"]
            if len(text) >= MIN_TRANSCRIPT_CHARS:
                break
    if len(text) < MIN_TRANSCRIPT_CHARS:
        if audio:
            return "", how, "only an audio file was attached (we need the written transcript)"
        extra = f"; attachments not readable: {', '.join(unsupported)}" if unsupported else ""
        return "", how, f"no transcript text found ({len(text)} characters){extra}"
    if len(text) > MAX_TRANSCRIPT_CHARS:
        return "", how, f"transcript too long ({len(text)} characters, limit {MAX_TRANSCRIPT_CHARS})"
    return text, how, None


# ---------------------------------------------------------------- Claude
def claude_draft(c, committee, day, guessed, members, transcript, refs, previous="", agenda=""):
    with open(f"{HERE}/prompt.md") as fh:
        prompt = fh.read()
    people = "\n".join(f"- {n}" for n in members) or "- (not listed)"
    filled = (prompt.replace("{{COMMITTEE}}", committee)
                    .replace("{{DATE}}", day.strftime("%A, %B %-d, %Y"))
                    .replace("{{DATE_NOTE}}", "The date was not in the email subject; it is the "
                             "date the email was sent. Add it to the Please check list." if guessed else "")
                    .replace("{{MEMBERS}}", people)
                    .replace("{{REFERENCE}}", refs or "(none)")
                    .replace("{{PREVIOUS}}", (previous or "(no earlier minutes found)")
                             .replace("</previous_minutes>", "</ previous_minutes>"))
                    .replace("{{AGENDA}}", (agenda or "(no agenda found for this meeting)")
                             .replace("</agenda>", "</ agenda>"))
                    .replace("{{TRANSCRIPT}}", transcript.replace("</transcript>", "</ transcript>")))
    if os.environ.get("MINUTES_FAKE_CLAUDE"):                    # tests of routing only
        return f"# DRAFT minutes: {committee}\n\n(test stand-in, Claude not called)\n\n" + "x" * 200
    cmd = [c["claude"], "-p", "--tools", "","--strict-mcp-config", "--no-session-persistence",
           "--output-format", "text"]
    if c["claude_model"]:
        cmd += ["--model", c["claude_model"]]
    env = dict(os.environ, ENABLE_CLAUDEAI_MCP_SERVERS="false")   # no claude.ai connectors
    with tempfile.TemporaryDirectory(prefix="minutes-") as empty:   # no CLAUDE.md, no files
        r = subprocess.run(cmd, input=filled, capture_output=True, text=True, cwd=empty,
                           timeout=c["claude_timeout"], env=env)
    out = (r.stdout or "").strip()
    out = re.sub(r"^```(?:markdown|md)?\s*\n|\n```\s*$", "", out).strip()
    if r.returncode != 0 or not out.startswith("# ") or len(out) < 200:
        raise RuntimeError(f"Claude failed (rc {r.returncode}, {len(out)} chars): "
                           f"{(r.stderr or out)[-300:].strip()}")
    return out


def references(c, slug_name):
    parts = []
    for label, path in (("Standard minutes format (all committees)", f"{c['committees']}/minutes-format.md"),
                        ("Lodge glossary", c["glossary"]),
                        ("About this committee", f"{c['committees']}/{slug_name}/CLAUDE.md")):
        try:
            with open(path) as fh:
                parts.append(f"## {label}\n{fh.read()[:20000]}")
        except OSError:
            pass
    return "\n\n".join(parts)


def file_text(path):
    """Text of a filed minutes document (.docx .pdf .doc .txt .md); '' if unreadable."""
    low = path.lower()
    try:
        if low.endswith(".docx"):
            import docx
            d = docx.Document(path)
            parts = [p.text for p in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    parts.append(" | ".join(cell.text.strip() for cell in row.cells))
            return "\n".join(parts)
        if low.endswith(".pdf"):
            return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                                  timeout=120).stdout.decode("utf-8", "replace")
        if low.endswith(".doc"):
            return subprocess.run(["catdoc", "-w", path], capture_output=True,
                                  timeout=120).stdout.decode("utf-8", "replace")
        if low.endswith((".txt", ".md")):
            return open(path, errors="replace").read()
    except Exception:
        pass
    return ""


def file_date(path):
    """Meeting date from a minutes file name (2026-10-12, 10-12-26, Oct 12 2026...), else mtime."""
    name = os.path.basename(path)
    for rx, order in ((r"(20\d\d)[-_. ](\d{1,2})[-_. ](\d{1,2})", "ymd"),
                      (r"\b(\d{1,2})[-_.](\d{1,2})[-_.](\d{2,4})\b", "mdy")):
        m = re.search(rx, name)
        if m:
            a, b, cc = map(int, m.groups())
            y, mo, d = (a, b, cc) if order == "ymd" else (cc + (2000 if cc < 100 else 0), a, b)
            try:
                return dt.date(y, mo, d)
            except ValueError:
                pass
    m = re.search(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)", name, re.I)
    if m:
        try:
            return dt.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        except (ValueError, KeyError):
            pass
    return dt.date.fromtimestamp(os.path.getmtime(path))


def previous_minutes(c, name, slug_name, day, ov):
    """The committee's most recent minutes before this meeting: the office's filed copy in
    Hoa_Data (read-only), or our own earlier draft if it is newer than anything filed.
    Returns a text block for the prompt, or ''."""
    cands = []
    folder = ov["hoafolder"].get(norm(name))
    if folder:
        base = f"{c['share']}/Hoa_Data/Committees/{folder}"
        for root, dirs, files in os.walk(base):
            for f in files:
                if ("minute" in f.lower() and not f.startswith("~$")
                        and f.lower().endswith((".docx", ".pdf", ".doc", ".txt"))):
                    p = os.path.join(root, f)
                    try:
                        cands.append((file_date(p), "filed", p))
                    except OSError:
                        pass
    for p in glob.glob(f"{c['committees']}/{slug_name}/minutes/*/minutes-draft.md"):
        m = re.search(r"/(\d{4}-\d{2}-\d{2})(?:-\d+)?/minutes-draft\.md$", p)
        if m:
            cands.append((dt.date.fromisoformat(m.group(1)), "draft", p))
    cands = [x for x in cands if x[0] < day]
    for when, kind, p in sorted(cands, key=lambda x: (x[0], x[1] == "filed"), reverse=True)[:5]:
        t = re.sub(r"[ \t]+", " ", file_text(p))
        t = re.sub(r"\n\s*\n+", "\n", t).strip()
        if len(t) < 200:
            continue
        label = ("the office's filed copy (approved or final)" if kind == "filed"
                 else "OUR EARLIER DRAFT, which the chair may have corrected since; trust it less")
        return f"Previous minutes, meeting of {when:%B %-d, %Y} ({label}):\n\n{t[:MAX_PREVIOUS_CHARS]}"
    return ""


AGENDA_DATE_RX = re.compile(r"(20\d\d)[-_. ](\d{1,2})[-_. ](\d{1,2})|\b(\d{1,2})[-_.](\d{1,2})[-_.](\d{2,4})\b")


def meeting_agenda(c, name, day, ov):
    """This meeting's agenda, filed by the office in Hoa_Data/Committees/<folder>/<year...>/Agendas
    as e.g. "2026-12-14 IT Committee Agenda.docx" (or .pdf). Only a file whose NAME carries the
    meeting date counts. Returns (text block for the prompt, path relative to the share) or ("", "")."""
    folder = ov["hoafolder"].get(norm(name))
    if not folder:
        return "", ""
    base = f"{c['share']}/Hoa_Data/Committees/{folder}"
    rank = {".docx": 0, ".pdf": 1, ".doc": 2, ".txt": 3}
    cands = []
    for root, dirs, files in os.walk(base):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if "agenda" not in f.lower() or f.startswith("~$") or ext not in rank:
                continue
            if not AGENDA_DATE_RX.search(f):
                continue
            p = os.path.join(root, f)
            try:
                if file_date(p) == day:
                    cands.append((rank[ext], "copy" in f.lower(), p))
            except OSError:
                pass
    for _, _, p in sorted(cands):
        t = re.sub(r"[ \t]+", " ", file_text(p))
        t = re.sub(r"\n\s*\n+", "\n", t).strip()
        if len(t) < 50:
            continue
        rel = os.path.relpath(p, c["share"])
        return f"Agenda for the meeting of {day:%B %-d, %Y} (file: {rel}):\n\n{t[:MAX_AGENDA_CHARS]}", rel
    return "", ""


# ---------------------------------------------------------------- Word file
def md_to_docx(md, path):
    """Markdown draft -> Word. DRAFT note in red at the top, the recording line just before
    the first section (Call to Order), the 3-line heading
    (association / committee / date) as a centered title, attendance single-spaced,
    pipe tables as Word tables, **bold** and *italic*."""
    import docx
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    d = docx.Document()
    d.styles["Normal"].font.name = "Calibri"
    d.styles["Normal"].font.size = Pt(11)
    def runs(par, text, size=None, bold=False):
        for i, seg in enumerate(re.split(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)", text)):
            if not seg:
                continue
            r = par.add_run(seg.strip("*") if seg.startswith("*") and seg.endswith("*") and len(seg) > 2 else seg)
            if seg.startswith("**") and len(seg) > 4:
                r.bold = True
            elif seg.startswith("*") and seg.endswith("*") and len(seg) > 2:
                r.italic = True
            if bold:
                r.bold = True
            if size:
                r.font.size = Pt(size)
        return par
    def tight(par, after=0):
        pf = par.paragraph_format
        pf.space_before, pf.space_after, pf.line_spacing = Pt(0), Pt(after), 1.0
        return par
    lines = [ln.rstrip() for ln in md.splitlines()]
    in_head, title_left, table, recording = True, 0, [], ""
    def flush_table():
        rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in table]
        rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c) for c in r if c)]
        if rows:
            t = d.add_table(rows=len(rows), cols=max(len(r) for r in rows))
            try:
                t.style = d.styles["Table Grid"]
            except KeyError:
                pass
            for ri, row in enumerate(rows):
                for ci, val in enumerate(row):
                    runs(t.cell(ri, ci).paragraphs[0], val, size=10, bold=(ri == 0))
        table.clear()
    for k, s in enumerate(lines):
        if s.strip().startswith("|"):
            table.append(s)
            continue
        if table:
            flush_table()
        if not s.strip():
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", s)
        if in_head and m and len(m.group(1)) >= 2:
            in_head = False
            if recording:                       # the chair: keep it, just before Call to Order
                tight(runs(d.add_paragraph(), recording), 12)
        if in_head:
            # before the first section heading: review notes, title, attendance
            if m and m.group(1) == "#" and "draft" in m.group(2).lower():
                txt = "DRAFT for review: " + m.group(2).split(":", 1)[-1].strip()
            else:
                txt = s
            if re.match(r"(?i)k\.?\s*hovnanian", s):
                title_left = 3
            if title_left:
                title_left -= 1
                par = tight(runs(d.add_paragraph(), s, size=14 if title_left else 12, bold=True),
                            0 if title_left else 12)
                par.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif txt.lower().startswith("recording announced"):
                recording = txt
            elif m or txt.lower().startswith("draft"):
                par = tight(d.add_paragraph(), 0)
                r = par.add_run(txt)
                r.italic, r.font.size, r.font.color.rgb = True, Pt(9), RGBColor(0xC0, 0, 0)
            else:
                nxt = next((x for x in lines[k + 1:] if x.strip()), "")
                tight(runs(d.add_paragraph(), s), 12 if nxt.startswith("#") else 0)
            continue
        if m:
            d.add_heading(m.group(2).replace("**", ""), level=min(len(m.group(1)), 3))
        elif re.match(r"^\s*[-*]\s+", s):
            runs(d.add_paragraph(style="List Bullet"), re.sub(r"^\s*[-*]\s+", "", s))
        elif re.match(r"^\s*\d+[.)]\s+", s):
            runs(d.add_paragraph(style="List Number"), re.sub(r"^\s*\d+[.)]\s+", "", s))
        else:
            runs(d.add_paragraph(), s)
    if table:
        flush_table()
    d.save(path)


# ---------------------------------------------------------------- mail out
class Mailer:
    def __init__(self, c, outbox=None):
        self.c, self.outbox = c, outbox

    def send(self, to, subject, body, cc=(), attach=None):
        m = EmailMessage()
        frm = self.c.get("from_address") or self.c["account"]
        m["From"] = email.utils.formataddr((self.c["from_name"], frm))
        if frm != self.c["account"]:
            m["Reply-To"] = frm
        m["To"] = ", ".join(to)
        cc = [a for a in cc if a and a not in to]
        if cc:
            m["Cc"] = ", ".join(cc)
        m["Subject"] = subject
        m["Date"] = email.utils.formatdate(localtime=True)
        m["Message-ID"] = email.utils.make_msgid(domain="fsbhoa-minutes.local")
        m.set_content(body)
        if attach:
            with open(attach, "rb") as fh:
                m.add_attachment(fh.read(), maintype="application",
                                 subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                                 filename=os.path.basename(attach))
        if self.outbox:
            os.makedirs(self.outbox, exist_ok=True)
            fn = f"{self.outbox}/{dt.datetime.now():%Y%m%d-%H%M%S}-{slug(subject)[:50]}.eml"
            with open(fn, "wb") as fh:
                fh.write(bytes(m))
            print(f"  (test mode: mail written to {fn})")
            return
        with smtplib.SMTP_SSL(self.c["smtp_host"], 465, timeout=60) as s:
            s.login(self.c["account"], password())
            s.send_message(m)

    def notice(self, text):
        """One-line notice to the admin. Never includes transcript text."""
        try:
            self.send([self.c["admin"]], f"Minutes automation: {text[:90]}",
                      f"{text}\n\n(automatic notice from fsbhoa_minutes on nas; log: "
                      f"Automation/claude/committees/minutes-log.txt)")
        except Exception as e:
            print(f"notice not sent: {e}", file=sys.stderr)


# ---------------------------------------------------------------- one message
def meeting_dir(c, slug_name, day):
    base = f"{c['committees']}/{slug_name}/minutes/{day:%Y-%m-%d}"
    d, n = base, 1
    while os.path.exists(f"{d}/minutes-draft.md"):
        n += 1
        d = f"{base}-{n}"
    os.makedirs(d, exist_ok=True)
    return d


def process(c, raw, mailer, st, msgkey):
    """Returns 'done', 'skip' (not processed, admin told; don't retry) or raises (retry)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject", "")).strip()
    sender = email.utils.parseaddr(str(msg.get("From", "")))[1].lower()
    try:
        sent = email.utils.parsedate_to_datetime(str(msg.get("Date"))).astimezone().date()
    except Exception:
        sent = dt.date.today()

    def skip(why):
        if msgkey not in st["notified"]:
            mailer.notice(f"not processed: {why}. From {sender}, subject \"{subject[:80]}\".")
            st["notified"][msgkey] = dt.date.today().isoformat()
        log(c, f"SKIP {why} (subject \"{subject[:60]}\")")
        return "skip"

    fwd = forwarded_info(msg)
    if not (is_transcript_subject(subject) or (fwd and is_transcript_subject(fwd["subject"]))):
        return skip("subject doesn't look like a transcript (needs \"transcript\", or \"meeting\" + \"minutes\")")
    roster, ov, rsrc = committees(c)
    typed, day, guessed = parse_subject(subject, sent)
    name = find_committee(typed, roster, ov)
    if fwd:                                   # forwarded: the original email's subject and date count
        ftyped, fday, fguessed = parse_subject(fwd["subject"], fwd["date"] or sent)
        if not name:
            name = find_committee(ftyped, roster, ov)
            typed = typed if norm(typed) else ftyped
        if guessed:
            day, guessed = fday, fguessed and not fwd["date"]
    committee_how, transcript = None, None
    if not name:
        if norm(typed):
            return skip(f"unknown committee \"{typed}\" (add an alias in minutes-overrides.txt)")
        transcript, how, problem = extract_transcript(msg)
        if problem:
            return skip(problem)
        name, committee_how = None, None
        for who in ([fwd["from"]] if fwd and fwd["from"] else []) + [sender]:   # original sender first
            name, committee_how = guess_committee(who, transcript, roster, ov)
            if name:
                break
        if not name:
            return skip(f"no committee in the subject and {committee_how}; resend with the committee in the "
                        "subject, e.g. \"Meeting minutes, Landscape, Dec 9\"")
    info = roster[name]
    if not info["chair"]:
        return skip(f"no Chairperson for {name} in the roster ({rsrc}); add 'chair {name} = <email>' to minutes-overrides.txt")
    if not sender_in(sender, allowed_senders(name, info, ov)):
        return skip(f"sender not on the {name} roster or in minutes-overrides.txt")
    if transcript is None:
        transcript, how, problem = extract_transcript(msg)
        if problem:
            return skip(problem)

    sl = slug(name)
    d = meeting_dir(c, sl, day)
    with open(f"{d}/transcript.txt", "w") as fh:
        fh.write(transcript)
    with open(f"{d}/meta.txt", "w") as fh:
        fh.write(f"committee: {name}\nmeeting date: {day}{' (guessed: email date)' if guessed else ''}\n"
                 f"received: {sent}\nfrom: {sender}\nsubject: {subject}\n"
                 + (f"forwarded: originally from {fwd['name']} <{fwd['from']}>, {fwd['date']}, subject \"{fwd['subject']}\"\n" if fwd else "")
                 + f"transcript from: {', '.join(how)}\n"
                 f"chair: {info['chair']}\nroster: {rsrc}\n"
                 + (f"committee: not in the subject; worked out from {committee_how}\n" if committee_how else ""))
    roles = info.get("roles", {})
    members = [f"{n} ({roles[n]})" if roles.get(n) else n for n, _ in info["members"]]
    previous = previous_minutes(c, name, sl, day, ov)
    with open(f"{d}/meta.txt", "a") as fh:
        fh.write(f"previous minutes given to Claude: {previous.split(chr(10), 1)[0][:120] if previous else 'none found'}\n")
    agenda, agenda_file = meeting_agenda(c, name, day, ov)
    with open(f"{d}/meta.txt", "a") as fh:
        fh.write(f"agenda given to Claude: {agenda_file or 'none found'}\n")
    draft = claude_draft(c, name, day, guessed, members, transcript, references(c, sl), previous, agenda)
    with open(f"{d}/minutes-draft.md", "w") as fh:
        fh.write(draft + "\n")
    file_name = re.sub(r"\s+committee$", "", name.replace("/", "-"), flags=re.I)   # IT/Website -> IT-Website
    docx_path = f"{d}/{day:%Y-%m-%d} {file_name} Committee Minutes DRAFT.docx"     # minutes-format.md naming
    md_to_docx(draft, docx_path)
    body = (f"Here are the DRAFT minutes for the {name} meeting on {day:%B %-d, %Y}, written by Claude "
            f"(an AI assistant) from the transcript sent by "
            + (f"{fwd['name'] or fwd['from']} (forwarded by {sender})" if fwd else sender) + ".\n\n"
            + (f"The subject did not name the committee, so it was worked out from {committee_how}. "
               "If that is the wrong committee, please tell the office and ignore this draft.\n\n"
               if committee_how else "")
            + "Please read them carefully and correct names, numbers, misheard words and decisions. "
            "The \"Please check\" list at the end shows what Claude was unsure of, but check everything: "
            "you were there.\n\nWhen they are right, send the corrected minutes to gm@fsbhoa.com and to "
            "all committee members. The same draft is attached as a Word file you can edit; "
            "please remove the first two lines (DRAFT and Recording) and the \"Please check\" list, "
            f"and remove \" DRAFT\" from the file name (\"{day:%Y-%m-%d} {file_name} Committee Minutes\").\n\n"
            "Do not reply to this address with the minutes; nobody reads replies here.\n\n"
            + "-" * 60 + "\n\n" + draft + "\n")
    mailer.send([info["chair"]], f"DRAFT minutes, {name}, {day:%B %-d, %Y} - please review", body,
                cc=[c["trial_copy"]] if c["trial_copy"] else [], attach=docx_path)
    with open(f"{d}/meta.txt", "a") as fh:
        fh.write(f"draft sent: {dt.date.today()}\n")
    # Tell whoever sent the transcript that it was done (dkeen 2026-12-20), unless that's the chair.
    # Forwarded: the original sender if they are on a roster (never an arbitrary address from a
    # forwarded header), otherwise the staff member who forwarded it. No minutes content in it.
    to_confirm = sender
    if fwd and fwd["from"] and any(fwd["from"] == a for i in roster.values() for _, a in i["members"]):
        to_confirm = fwd["from"]
    if to_confirm and to_confirm != info["chair"]:
        chair_name = next((n for n, a in info["members"] if a == info["chair"]), "")
        chair_name = f"{chair_name}, the committee chair," if chair_name else "the committee chair"
        mailer.send([to_confirm], f"Transcript received: {name}, {day:%B %-d, %Y}",
                    f"Thank you for sending the transcript of the {name} meeting on {day:%B %-d, %Y}.\n\n"
                    f"It was processed on {dt.date.today():%B %-d, %Y}, and the draft minutes were sent to "
                    f"{chair_name} for review.\n\n"
                    "You can now delete the transcript and the recording.\n\n"
                    "This is an automatic message from the FSBHOA minutes system; replies are not read.\n")
        with open(f"{d}/meta.txt", "a") as fh:
            fh.write(f"confirmation sent to: {to_confirm}\n")
    log(c, f"OK {name} {day} -> draft sent to the chair ({len(transcript)} chars, {', '.join(how)}){' [date guessed]' if guessed else ''}{' [committee guessed]' if committee_how else ''}")
    return "done"


# ---------------------------------------------------------------- mailbox
def imap_connect(c):
    m = imaplib.IMAP4_SSL(c["imap_host"], 993, timeout=60)
    m.login(c["account"], password())
    return m


def special_folder(m, flag):
    # LIST lines look like: (\HasNoChildren \Trash) "/" "[Gmail]/Trash"   (Gmail)
    #                   or: (\HasNoChildren \Trash) "." INBOX.Trash        (Bluehost, 2026-12-20)
    typ, data = m.list()
    for ln in data or []:
        s = ln.decode(errors="replace")
        mt = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', s)
        if mt and flag in mt.group("flags").split():
            name = mt.group("name").strip()
            return name if name.startswith('"') else f'"{name}"'
    return None


def run(c):
    st = load_state()
    mailer = Mailer(c)
    m = imap_connect(c)
    try:
        m.select("INBOX")
        typ, data = m.uid("search", None, "UNSEEN")
        for uid in (data[0].split() if data and data[0] else []):
            typ, got = m.uid("fetch", uid, "(BODY.PEEK[])")
            raw = got[0][1] if got and got[0] else None
            if not raw:
                continue
            mid = email.message_from_bytes(raw, policy=email.policy.default).get("Message-ID", "") or ""
            key = str(mid).strip() or f"uid-{uid.decode()}"
            if key in st["done"]:
                m.uid("store", uid, "+FLAGS", "(\\Seen)")
                continue
            tries = st["tries"].get(key, 0)
            if tries >= MAX_TRIES:
                continue                                         # gave up; admin already told
            try:
                result = process(c, raw, mailer, st, key)
                if result == "done":
                    st["done"][key] = dt.date.today().isoformat()
                    st["tries"].pop(key, None)
                    m.uid("store", uid, "+FLAGS", "(\\Seen)")
                # 'skip': left unread for the admin, and not retried (notified once)
                if result == "skip":
                    st["tries"][key] = MAX_TRIES
            except Exception as e:
                tries += 1
                st["tries"][key] = tries
                what = f"{type(e).__name__}: {str(e)[:200]}"
                log(c, f"FAIL try {tries}/{MAX_TRIES}: {what}")
                last = tries >= MAX_TRIES
                mailer.notice(f"failed (try {tries} of {MAX_TRIES}{', giving up' if last else ', will retry'}): {what}")
                traceback.print_exc()
            finally:
                save_state(st)
    finally:
        try:
            m.logout()
        except Exception:
            pass
    cleanup(c)


# ---------------------------------------------------------------- 60-day clean-up
def cleanup(c):
    """Transcripts can mention residents: 60 days after the draft was sent, delete the
    transcript on the NAS, and old mail (inbox, sent, then trash) in the minutes account.
    minutes-draft.md and the Word file stay until the chair files the final minutes."""
    cutoff = dt.date.today() - dt.timedelta(days=RETENTION_DAYS)
    for meta in glob.glob(f"{c['committees']}/*/minutes/*/meta.txt"):
        try:
            text = open(meta).read()
        except OSError:
            continue
        m = re.search(r"^draft sent: (\d{4}-\d{2}-\d{2})", text, re.M)
        t = os.path.join(os.path.dirname(meta), "transcript.txt")
        if m and dt.date.fromisoformat(m.group(1)) < cutoff and os.path.exists(t):
            os.remove(t)
            with open(meta, "a") as fh:
                fh.write(f"transcript deleted: {dt.date.today()} (60-day rule)\n")
            log(c, f"CLEANUP transcript deleted ({os.path.basename(os.path.dirname(os.path.dirname(meta)))}"
                   f" {os.path.basename(os.path.dirname(meta))})")
    if not os.path.exists(f"{CONF_DIR}/password"):
        return
    before = (dt.date.today() - dt.timedelta(days=RETENTION_DAYS)).strftime("%d-%b-%Y")
    try:
        m = imap_connect(c)
    except Exception as e:
        print(f"cleanup: IMAP login failed: {e}", file=sys.stderr)
        return
    try:
        trash = special_folder(m, "\\Trash")
        n = 0
        for box in ("INBOX", special_folder(m, "\\Sent")):
            if not box or not trash:
                continue
            m.select(box)
            typ, data = m.uid("search", None, f"BEFORE {before}")
            uids = data[0].split() if data and data[0] else []
            if uids:
                m.uid("copy", b",".join(uids), trash)
                m.uid("store", b",".join(uids), "+FLAGS", "(\\Deleted)")
                m.expunge()
                n += len(uids)
        if trash and n:
            m.select(trash)
            typ, data = m.uid("search", None, "ALL")
            uids = data[0].split() if data and data[0] else []
            if uids:
                m.uid("store", b",".join(uids), "+FLAGS", "(\\Deleted)")
                m.expunge()
            log(c, f"CLEANUP {n} mail(s) older than {RETENTION_DAYS} days deleted from the minutes account")
    finally:
        try:
            m.logout()
        except Exception:
            pass


# ---------------------------------------------------------------- main
IDLE_RENEW = 25 * 60        # Gmail ends an IDLE after ~29 min; renew before that


def idle(c):
    """'minutes.py idle' (fsbhoa-minutes-idle.service, 2026-12-20): IMAP IDLE (RFC 2177). Waits on
    the inbox and processes new mail within seconds; the 15-minute timer stays as the backup (and
    restarts this service). Takes the run lock only while processing, never while waiting.
    MINUTES_IDLE_DRY=1: only print when new mail is seen (testing)."""
    import select, time
    dry = os.environ.get("MINUTES_IDLE_DRY") == "1"

    def say(text):
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} idle: {text}", flush=True)

    def process_now(why):
        if dry:
            say(f"{why} (dry run: not processing)")
            return
        lock = open(f"{STATE_DIR}/lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say(f"{why}: a run is already in progress")
            lock.close()
            return
        try:
            say(f"{why}: processing")
            run(c)
        except Exception as e:
            say(f"run failed: {type(e).__name__}: {e}")
            traceback.print_exc()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def wait_line(m, timeout):
        """One server line, or None after timeout. select() on the socket (plus the SSL buffer),
        so a timeout never breaks imaplib's buffered reader."""
        if m.sock.pending() == 0 and not select.select([m.sock], [], [], timeout)[0]:
            return None
        line = m.readline()
        if not line:
            raise ConnectionError("server closed the connection")
        return line

    backoff = 30
    process_now("started")
    while True:
        m = None
        try:
            m = imap_connect(c)
            if "IDLE" not in m.capabilities:
                raise RuntimeError("server has no IDLE; the timer still works")
            m.select("INBOX", readonly=True)
            say(f"connected, waiting for mail ({c['account']})")
            backoff = 30
            while True:
                tag = m._new_tag()
                m.send(tag + b" IDLE\r\n")
                first = wait_line(m, 60)
                if not first or not first.startswith(b"+"):
                    raise RuntimeError(f"IDLE not accepted: {first!r}")
                new, deadline = False, time.monotonic() + IDLE_RENEW
                while time.monotonic() < deadline:
                    line = wait_line(m, max(1, deadline - time.monotonic()))
                    if line is None:
                        break
                    if re.search(rb"\d+ (EXISTS|RECENT)", line):
                        new = True
                        break
                m.send(b"DONE\r\n")
                while True:                                   # finish the IDLE command
                    line = wait_line(m, 60)
                    if line is None:
                        raise TimeoutError("no answer to DONE")
                    if line.startswith(tag):
                        break
                if new:
                    process_now("new mail")
        except Exception as e:
            say(f"{type(e).__name__}: {e}; reconnecting in {backoff} s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 600)
        finally:
            if m is not None:
                try:
                    m.logout()
                except Exception:
                    pass


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    os.umask(0o002)                  # drafts stay editable by the minutes-w group (pi via Samba)
    c = load_config()
    os.makedirs(STATE_DIR, exist_ok=True)
    if a[0] == "idle":
        return idle(c)
    lock = open(f"{STATE_DIR}/lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another run is in progress (nothing to do)")   # not an error: the timer and idle overlap
        sys.exit(0)
    if a[0] == "run":
        run(c)
    elif a[0] == "eml" and len(a) >= 2:
        st = {"tries": {}, "notified": {}, "done": {}}
        mailer = Mailer(c, outbox=None if "--send" in a else os.path.abspath("outbox"))
        with open(a[1], "rb") as fh:
            print(process(c, fh.read(), mailer, st, f"file:{a[1]}"))
    elif a[0] == "roster":
        roster, ov, rsrc = committees(c)
        print(f"roster: {rsrc}")
        for n, i in roster.items():
            print(f"  {n:45} chair: {'yes' if i['chair'] else 'NO'}  members: {len(i['members'])}  "
                  f"allowed senders: {len(allowed_senders(n, i, ov))}  folder: committees/{slug(n)}/")
    elif a[0] == "cleanup":
        cleanup(c)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
