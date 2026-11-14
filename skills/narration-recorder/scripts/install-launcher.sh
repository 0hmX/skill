#!/bin/bash
# Installs "Narration Recorder.app" into ~/Applications (shows up in Launchpad, Spotlight and Raycast).
# Clicking it starts the local server if needed and opens the recorder in the browser.
# Re-run after moving the skill folder. Usage: bash install-launcher.sh [/path/to/Applications]
set -euo pipefail

skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
apps="${1:-$HOME/Applications}"
app="$apps/Narration Recorder.app"
bun_bin="$(command -v bun || echo "$HOME/.bun/bin/bun")"

[ -x "$bun_bin" ] || { echo "bun not found; install it from https://bun.sh" >&2; exit 1; }
command -v ffmpeg >/dev/null || echo "warning: ffmpeg not found (brew install ffmpeg); takes will be kept raw" >&2

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Icon: 1024 px PNG -> every size macOS wants -> .icns
iconset="$work/AppIcon.iconset"
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
  sips -z $size $size "$skill_dir/assets/icon-1024.png" --out "$iconset/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z $double $double "$skill_dir/assets/icon-1024.png" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset" -o "$work/AppIcon.icns"

# A stay-open AppleScript applet is a real Mac app: it checks in with the Dock (no endless bouncing),
# clicking its Dock icon reopens the page, and Quit stops the server it started.
cat > "$work/launcher.applescript" <<SCRIPT
property serverPid : ""
property pageUrl : "http://127.0.0.1:5400/"

on serverUp()
  return (do shell script "curl -s -o /dev/null -w '%{http_code}' " & pageUrl & "api/projects || true") is "200"
end serverUp

on run
  set serverPid to ""
  if not serverUp() then
    set serverPid to do shell script "export PATH='$(dirname "$bun_bin")':/opt/homebrew/bin:/usr/local/bin:\$PATH; mkdir -p \$HOME/NarrationRecorder; nohup '$bun_bin' '$skill_dir/app/server.ts' serve >> \$HOME/NarrationRecorder/server.log 2>&1 < /dev/null & echo \$!"
    repeat 50 times
      if serverUp() then exit repeat
      delay 0.2
    end repeat
  end if
  do shell script "open " & quoted form of pageUrl
end run

on reopen
  do shell script "open " & quoted form of pageUrl
end reopen

on quit
  if serverPid is not "" then do shell script "kill " & serverPid & " 2>/dev/null || true"
  continue quit
end quit
SCRIPT

rm -rf "$app"
osacompile -s -o "$app" "$work/launcher.applescript"
cp "$work/AppIcon.icns" "$app/Contents/Resources/applet.icns"
plutil -replace CFBundleIdentifier -string com.0hmx.narration-recorder "$app/Contents/Info.plist"
plutil -replace CFBundleName -string "Narration Recorder" "$app/Contents/Info.plist"
# Newer macOS reads the icon from Assets.car first; drop it so applet.icns is used, then re-sign the bundle.
rm -f "$app/Contents/Resources/Assets.car"
plutil -remove CFBundleIconName "$app/Contents/Info.plist" 2>/dev/null || true
plutil -replace CFBundleIconFile -string applet "$app/Contents/Info.plist"
codesign --force --deep -s - "$app" >/dev/null 2>&1 || true

# Refresh Launchpad/Spotlight's view of the icon.
touch "$app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app" >/dev/null 2>&1 || true
echo "Installed: $app"
