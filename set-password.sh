#!/bin/bash
# set-password.sh - store the minutes Gmail account's app password (run by dkeen on nas):
#   sudo -u minutes -H /opt/fsbhoa_minutes/set-password.sh
# The password is typed (pasted) here, never shown, never on the share, never through Claude.
set -euo pipefail
[ "$(id -un)" = minutes ] || { echo "Run it as the minutes user: sudo -u minutes -H $0"; exit 1; }
D="$HOME/.config/fsbhoa/minutes"
mkdir -p "$D"; chmod 700 "$D"
read -r -s -p "Paste the 16-letter Gmail app password, then press Enter: " PW; echo
PW=${PW// /}
[ ${#PW} -eq 16 ] || { echo "That was ${#PW} letters, not 16. Nothing saved."; exit 1; }
umask 077
printf '%s\n' "$PW" > "$D/password"
echo "Saved."
if python3 - "$D/password" <<'EOF'
import configparser, imaplib, sys
cp = configparser.ConfigParser(); cp.read(sys.argv[1].rsplit("/", 1)[0] + "/config.ini")
m = imaplib.IMAP4_SSL(cp.get("mail", "imap_host", fallback="imap.gmail.com"), 993, timeout=30)
m.login(cp.get("mail", "account"), open(sys.argv[1]).read().strip()); m.logout()
EOF
then echo "Login to the minutes account works."
else echo "Saved, but the login test failed: check the account name in config.ini and that IMAP is on."
fi
