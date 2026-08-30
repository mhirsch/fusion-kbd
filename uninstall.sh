#!/bin/bash
set -e
echo "==> Stopping and disabling service..."
systemctl stop fusion-kbd.service 2>/dev/null || true
systemctl disable fusion-kbd.service 2>/dev/null || true
rm -f /etc/systemd/system/fusion-kbd.service
rm -f /etc/systemd/system/fusion-kbd-restore
systemctl daemon-reload

echo "==> Removing binaries..."
rm -f /usr/local/bin/fusion-setmode
rm -f /usr/local/bin/fusion-setcustom
rm -f /usr/local/bin/fusion-kbd-restore
rm -f /usr/local/bin/kb

echo "==> Removing GUI (if install-gui.sh was run)..."
rm -f /usr/local/bin/fusion-kbd-helper
rm -f /usr/local/bin/fusion-kbd-settings
rm -f /usr/share/applications/fusion-kbd-settings.desktop
rm -f /usr/share/icons/hicolor/scalable/apps/fusion-kbd.svg
rm -f /etc/polkit-1/rules.d/50-fusion-kbd.rules
gtk-update-icon-cache -f /usr/share/icons/hicolor 2>/dev/null || true

echo "==> Removing GNOME Shell extension..."
EXT_UUID="fusion-kbd@fusionkbd.local"
REAL_USER="${SUDO_USER:-$USER}"
USER_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)
if [ -n "$USER_HOME" ]; then
  rm -rf "$USER_HOME/.local/share/gnome-shell/extensions/$EXT_UUID"
fi

echo "==> Removing state..."
rm -rf /var/lib/fusion-kbd

echo "Done."
echo "(If the Quick Settings tile is still showing, log out and back in.)"
