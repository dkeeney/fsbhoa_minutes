#!/bin/bash
# setup-nas.sh - install or update fsbhoa_minutes on nas. Run as pi (sudo), from a copy of the
# repo, e.g. after home copies it to /tmp/fsbhoa_minutes:
#   bash /tmp/fsbhoa_minutes/setup-nas.sh /tmp/fsbhoa_minutes
# Safe to run again (updates the code, keeps config, password and Claude login).
# Never enables the timer: that is a separate, deliberate step (see README).
set -euo pipefail
SRC=$(readlink -f "${1:-$(dirname "$0")}")
SHARE=/home/pi/shared
COMM=$SHARE/Automation/claude/committees
say() { echo "--- $*"; }

say "packages"
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-openpyxl python3-docx poppler-utils catdoc >/dev/null

say "user 'minutes' (no sudo, no login shell, no SSH)"
id minutes >/dev/null 2>&1 || sudo useradd --create-home --shell /usr/sbin/nologin \
    --comment "FSBHOA minutes automation (no sudo)" minutes
sudo chmod 700 /home/minutes
if id -nG minutes | tr ' ' '\n' | grep -qxE 'sudo|adm|pi'; then echo "STOP: minutes is in a privileged group"; exit 1; fi

say "group 'minutes-w' on committees/ (minutes and pi via Samba can both edit the drafts)"
getent group minutes-w >/dev/null || sudo groupadd minutes-w
sudo usermod -aG minutes-w minutes
sudo usermod -aG minutes-w pi
sudo chgrp -R minutes-w "$COMM"
sudo chmod -R g+rwX "$COMM"
sudo find "$COMM" -type d -exec chmod g+s {} +

say "code in /opt/fsbhoa_minutes (root-owned: the minutes user can't change its own code)"
sudo rm -rf /opt/fsbhoa_minutes.new
sudo mkdir -p /opt/fsbhoa_minutes.new
sudo cp -r "$SRC"/minutes.py "$SRC"/prompt.md "$SRC"/set-password.sh "$SRC"/config.ini.example \
           "$SRC"/README.md "$SRC"/systemd "$SRC"/setup-nas.sh /opt/fsbhoa_minutes.new/
sudo chown -R root:root /opt/fsbhoa_minutes.new
sudo chmod -R u=rwX,go=rX /opt/fsbhoa_minutes.new
sudo chmod 755 /opt/fsbhoa_minutes.new/minutes.py /opt/fsbhoa_minutes.new/set-password.sh
[ -d /opt/fsbhoa_minutes ] && sudo rm -rf /opt/fsbhoa_minutes.old && sudo mv /opt/fsbhoa_minutes /opt/fsbhoa_minutes.old
sudo mv /opt/fsbhoa_minutes.new /opt/fsbhoa_minutes

say "config (kept if it exists)"
sudo -u minutes mkdir -p /home/minutes/.config/fsbhoa/minutes
sudo -u minutes chmod 700 /home/minutes/.config/fsbhoa/minutes
if ! sudo test -f /home/minutes/.config/fsbhoa/minutes/config.ini; then
    sudo install -m 600 -o minutes -g minutes /opt/fsbhoa_minutes/config.ini.example /home/minutes/.config/fsbhoa/minutes/config.ini
    echo "   created config.ini from the example: fill in admin and trial_copy"
fi

say "Claude Code for the minutes user (its own copy and login; pi's is not used)"
if ! sudo test -x /home/minutes/.local/bin/claude; then
    sudo -u minutes -H bash -c 'cd ~ && curl -fsSL https://claude.ai/install.sh | bash' | tail -3
fi
sudo -u minutes -H /home/minutes/.local/bin/claude --version || true

say "systemd units (timer installed but NOT enabled)"
sudo install -m 644 /opt/fsbhoa_minutes/systemd/fsbhoa-minutes.service /opt/fsbhoa_minutes/systemd/fsbhoa-minutes.timer /etc/systemd/system/
sudo systemctl daemon-reload
echo "   timer: $(systemctl is-enabled fsbhoa-minutes.timer 2>/dev/null || true) / $(systemctl is-active fsbhoa-minutes.timer 2>/dev/null || true)"

say "done. Still to do by hand (README): Claude login, app password, overrides file, test, then the timer"
