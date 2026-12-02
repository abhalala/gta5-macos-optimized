#!/bin/bash
# Build GTA Menu.app into ~/Applications and register it as a login item (LaunchAgent).
set -euo pipefail
cd "$(dirname "$0")"

APP="$HOME/Applications/GTA Menu.app"
LABEL="local.gtactl.menu"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -o "$APP/Contents/MacOS/GTAMenu" GTAMenu.swift
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>$LABEL</string>
  <key>CFBundleName</key><string>GTA Menu</string>
  <key>CFBundleExecutable</key><string>GTAMenu</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSUIElement</key><true/>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>CFBundleURLTypes</key><array><dict>
    <key>CFBundleURLName</key><string>$LABEL</string>
    <key>CFBundleURLSchemes</key><array><string>gtamenu</string></array>
  </dict></array>
  <!-- macOS charges the game's device access to this app. A process that touches one of these
       without a usage string here is killed on the spot, which hangs the game at startup. -->
  <key>NSMicrophoneUsageDescription</key><string>GTA V opens the microphone for voice chat when it starts. Story mode works with either answer.</string>
  <key>NSCameraUsageDescription</key><string>Steam or the Rockstar launcher asked for the camera. GTA V does not need it.</string>
  <key>NSBluetoothAlwaysUsageDescription</key><string>GTA V looks for Bluetooth game controllers.</string>
  <key>NSLocalNetworkUsageDescription</key><string>Steam looks for other devices on your network (Remote Play, local transfers). GTA V story mode does not need it.</string>
</dict></plist>
EOF
codesign --force --sign - "$APP"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP"

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$APP/Contents/MacOS/GTAMenu</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
</dict></plist>
EOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $APP and login agent $PLIST"
