# fsbhoa_minutes

Committee members email a phone transcript of their meeting straight to fsbhoa.minutes@gmail.com
(the separate minutes Gmail account) with a subject starting "Meeting transcript". (Until 2026-11-22
the plan was frontdesk@fsbhoa.com plus a filter in fsbhoa@gmail.com; dropped because frontdesk@ also
goes to PMP.) Every 15 minutes this script (on nas, user `minutes`) reads new mail, writes draft
minutes with Claude, and emails the draft only to that committee's chair from the office roster.

Plan, decisions and history: `Automation/claude/jobs/2026-11-13-meeting-minutes-automation/task.md`.
Member handout: https://claude.ai/artifact/N2oakNqxW3ZodbW61ei6xG

## Where things are (nas)
| What | Where |
|---|---|
| Code (root-owned, read-only for `minutes`) | `/opt/fsbhoa_minutes/` (source repo: testbed `~/fsbhoa_minutes`) |
| Config, app password | `/home/minutes/.config/fsbhoa/minutes/` (`config.ini`, `password`; mode 600) |
| Claude Code + its login | `/home/minutes/.local/bin/claude`, `/home/minutes/.claude/` (signed in by dkeen) |
| Retry/notice state | `/home/minutes/.local/state/fsbhoa-minutes/state.json` |
| Units | `fsbhoa-minutes.service` (one run), `fsbhoa-minutes.timer` (every 15 min, the backup), `fsbhoa-minutes-idle.service` (IMAP IDLE: new mail processed within seconds; each timer run restarts it while the timer is on) |
| Meeting folders | share `Automation/claude/committees/<committee>/minutes/<date>/` (`transcript.txt`, `meta.txt`, `minutes-draft.md`, Word file) |
| Overrides (dkeen) | share `Automation/claude/committees/minutes-overrides.txt` |
| Optional glossary | share `Automation/claude/committees/minutes-glossary.md` (Lodge names and terms, given to Claude) |
| Log (no resident data) | share `Automation/claude/committees/minutes-log.txt` |

The IT Committee's meeting folders are `committees/it-website/` (not `it/`, which holds IT files the
minutes user may not see).

## Safety
- **Recipients come only from the script:** the roster's Chairperson (or `chair` in the overrides), the
  `trial_copy`, and notices to `admin`. Claude never sends mail and never sees the password.
- **Claude has no tools:** `claude -p --tools "" --strict-mcp-config --no-session-persistence`, run in an
  empty temp folder, `ENABLE_CLAUDEAI_MCP_SERVERS=false`. Checked 2026-11-21: tools `[]`, MCP servers `[]`
  (without these options the same account has 23 tools plus Gmail, Calendar and Docs connectors).
  It gets the instructions, the committee's member names, the glossary and the transcript on stdin, and
  returns the draft on stdout.
- **The `minutes` user:** no sudo, no login shell, no SSH keys. The systemd unit lets it write only
  `/home/minutes` and `committees/`, and hides `IT_Docs/`, `Automation/claude/it/` and pi's keys and
  logins (parts of the share are world-writable, so this is needed on top of file permissions).
- **Sender check is a noise filter only** (From can be faked; harmless because the draft goes only to the chair).
- **Retention:** 60 days after a draft is sent, `transcript.txt` is deleted; mail older than 60 days is
  deleted from the minutes account's inbox, sent folder and trash.

## Overrides file format
```
alias  IT Committee = IT/Website        # what people type = roster committee name
alias  IT = IT/Website
sender *  = someone@example.com         # extra allowed sender, all committees
sender Landscape = helper@example.com   # extra allowed sender, one committee
chair  Newsletter = editor@example.com  # chair override (or a committee not in the roster, e.g. Test)
hoafolder Bingo = Bingo Committee       # where the office files its minutes (Hoa_Data/Committees/...), if not built in
```

## What Claude is given for each draft
1. `prompt.md` (instructions; the committee's own layout wins over the default; always ends with "Please check").
2. The committee's member names from the roster (names only).
3. `committees/<committee>/CLAUDE.md`: background on the committee (purpose, usual minutes layout,
   people and roles, ongoing topics, glossary). First versions generated 2026-11-21 from past minutes
   by `tools/committee_profile.py` (testbed); the chair may edit them.
4. `committees/minutes-glossary.md` if it exists (Lodge-wide terms).
5. **The previous minutes:** the newest filed minutes in `Hoa_Data/Committees/<folder>` (read-only) dated
   before this meeting, or our own earlier draft if that is newer (marked as possibly uncorrected), so
   carried-forward items (e.g. the IT Committee's project log) continue. `meta.txt` records which.
6. **The agenda** (since 2026-12-14): the office's filed agenda for that exact meeting date, found under
   `Hoa_Data/Committees/<folder>` (any subfolder, usually `<year...>/Agendas/`) by a file name containing
   "agenda" and the meeting date, e.g. `2026-12-14 IT Committee Agenda.docx` (.docx preferred over .pdf;
   "- Copy" files last). Claude uses it for item names and order only, never as what was said.
   `meta.txt` records which file (or "none found").
7. The transcript.

## Commands (on nas)
```bash
sudo -u minutes -H python3 /opt/fsbhoa_minutes/minutes.py roster    # committees, chair yes/no (no personal data)
sudo systemctl start fsbhoa-minutes.service                          # one run now, in the sandbox
sudo journalctl -u fsbhoa-minutes -n 50                              # what it did
sudo systemctl enable --now fsbhoa-minutes.timer                     # ON (only after the board approves)
sudo systemctl enable --now fsbhoa-minutes-idle.service              # + instant pickup (IMAP IDLE); the timer restarts it if it stops
sudo systemctl disable --now fsbhoa-minutes-idle.service fsbhoa-minutes.timer   # OFF (both)
```
Offline test (no mail sent; testbed): `bash tests/run_tests.sh` (`--no-real` skips the 3 real Claude runs).

## Install / update
From home: copy the repo to nas and run the setup (as pi; keeps config, password and Claude login):
```bash
ssh testbed 'tar czf - --exclude=.git -C ~ fsbhoa_minutes' | ssh nas 'rm -rf /tmp/fsbhoa_minutes && tar xzf - -C /tmp && bash /tmp/fsbhoa_minutes/setup-nas.sh /tmp/fsbhoa_minutes'
```
One-time steps by dkeen after the first install:
1. Claude login for the minutes user: `ssh nas`, then `sudo -u minutes -H /home/minutes/.local/bin/claude`, type `/login`, follow the link, then `/exit`.
2. Gmail setup (`gmail-setup.md` in the job folder), then the app password:
   `sudo -u minutes -H /opt/fsbhoa_minutes/set-password.sh` (it also tests the login).
3. Check `config.ini` (admin, trial_copy).

## Turning it on (after the board approves)
1. Send a test: subject "Meeting transcript, test" from an allowed address; `sudo systemctl start fsbhoa-minutes.service`; the draft arrives at the Test chair.
2. `sudo systemctl enable --now fsbhoa-minutes.timer`
3. After 2-3 IT Committee meetings, decide about other committees (they come from the roster automatically; check `minutes.py roster` shows a chair).
