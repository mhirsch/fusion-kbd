#!/bin/bash
# install-gui.sh - installs the GTK4 app, Quick Settings extension,
# privileged helper, and polkit rule.
# Run the main install.sh FIRST (it installs fusion-setmode etc.).
set -e

if [ "$EUID" -ne 0 ]; then
  echo "Please run with sudo: sudo ./install-gui.sh"
  exit 1
fi

# The non-root user who invoked sudo (needed for the extension install)
REAL_USER="${SUDO_USER:-$USER}"
USER_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)

BIN=/usr/local/bin
SHARE=/usr/share
EXT_UUID="fusion-kbd@fusionkbd.local"
EXT_DIR="$USER_HOME/.local/share/gnome-shell/extensions/$EXT_UUID"

echo "==> Checking dependencies..."
apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 policykit-1

echo "==> Installing privileged helper..."
install -m 755 gui/fusion-kbd-helper "$BIN/fusion-kbd-helper"

echo "==> Installing GTK4 app..."
install -m 755 gui/fusion-kbd-settings "$BIN/fusion-kbd-settings"

echo "==> Installing desktop launcher..."
install -m 644 gui/fusion-kbd-settings.desktop "$SHARE/applications/fusion-kbd-settings.desktop"

echo "==> Installing icon..."
install -d "$SHARE/icons/hicolor/scalable/apps"
install -m 644 gui/fusion-kbd.svg "$SHARE/icons/hicolor/scalable/apps/fusion-kbd.svg"
gtk-update-icon-cache -f "$SHARE/icons/hicolor" 2>/dev/null || true

echo "==> Installing polkit rule..."
install -m 644 polkit/50-fusion-kbd.rules /etc/polkit-1/rules.d/50-fusion-kbd.rules

echo "==> Seeding default profiles (if none exist)..."
install -d /var/lib/fusion-kbd
if [ ! -f /var/lib/fusion-kbd/profiles.json ]; then
  install -m 644 gui/default-profiles.json /var/lib/fusion-kbd/profiles.json
fi

echo "==> Installing GNOME Shell extension for $REAL_USER..."
install -d "$EXT_DIR"
install -m 644 extension/extension.js "$EXT_DIR/extension.js"
install -m 644 extension/metadata.json "$EXT_DIR/metadata.json"
[ -f extension/stylesheet.css ] && install -m 644 extension/stylesheet.css "$EXT_DIR/stylesheet.css"
chown -R "$REAL_USER":"$REAL_USER" "$EXT_DIR"

echo ""
echo "Done!"
echo ""
echo "  * Launch the app:   search 'Fusion Keyboard RGB' in Activities"
echo "  * Enable the tile:  log out and back in, then run:"
echo "      gnome-extensions enable $EXT_UUID"
echo "    (a full GNOME session restart is required for new extensions)"
echo ""
