#!/bin/bash
# set-password.sh - store the minutes mail account's password (run by dkeen on nas):
#   sudo -u minutes -H /opt/fsbhoa_minutes/set-password.sh
# The password is typed (pasted) here, never shown, never on the share, never through Claude.
# Gmail account: the 16-letter app password (spaces are dropped). Other mail (since 2026-12-20:
# board@fsbhoa.com at Bluehost): the mailbox password, stored exactly as typed.
set -euo pipefail
[ "$(id -un)" = minutes ] || { echo "Run it as the minutes user: sudo -u minutes -H $0"; exit 1; }
D="$HOME/.config/fsbhoa/minutes"
mkdir -p "$D"; chmod 700 "$D"
ACCT=$(python3 -c 'import configparser,sys; cp=configparser.ConfigParser(); cp.read(sys.argv[1]); print(cp.get("mail","account"))' "$D/config.ini")
if [[ "$ACCT" == *@gmail.com ]]; then
    read -r -s -p "Paste the 16-letter Gmail app password for $ACCT, then press Enter: " PW; echo
    PW=${PW// /}
    [ ${#PW} -eq 16 ] || { echo "That was ${#PW} letters, not 16. Nothing saved."; exit 1; }
else
    read -r -s -p "Paste the mailbox password for $ACCT, then press Enter: " PW; echo
    [ ${#PW} -ge 8 ] || { echo "That was only ${#PW} characters. Nothing saved."; exit 1; }
fi
umask 077
printf '%s\n' "$PW" > "$D/password"
unset PW
echo "Saved."
if python3 - "$D/password" <<'PYEOF'
import configparser, imaplib, sys
cp = configparser.ConfigParser(); cp.read(sys.argv[1].rsplit("/", 1)[0] + "/config.ini")
pw = open(sys.argv[1]).read().rstrip("\n")
m = imaplib.IMAP4_SSL(cp.get("mail", "imap_host", fallback="imap.gmail.com"), 993, timeout=30)
m.login(cp.get("mail", "account"), pw); m.logout()
PYEOF
then echo "Login to the minutes account works."
else echo "Saved, but the login test failed: check the account name and imap_host in config.ini, and the password."
fi
