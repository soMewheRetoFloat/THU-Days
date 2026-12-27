#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
root=$PWD
build="$root/.thu-days/mac"
python="$root/.thu-days/venv/bin/python"
export TMPDIR="$root/.thu-days/work"
export PYINSTALLER_CONFIG_DIR="$build/cache"
mkdir -p "$TMPDIR" "$build" "$root/dist"
version=$("$python" -B -c 'from release_update import VERSION; print(VERSION)')
release=$(mktemp -d "$build/release.XXXXXXXX")
trap 'rm -rf -- "$release"' EXIT
stage="$release/volume"
mkdir -p "$stage"
"$python" -m PyInstaller --name THU-Days --windowed --onedir \
  --icon "$root/packaging/THU-Days.icns" \
  --osx-bundle-identifier org.thudays.annual --log-level WARN \
  --specpath "$release" --distpath "$release/app" --workpath "$release/work" \
  --add-data "$root/templates:templates" --add-data "$root/static:static" \
  --add-data "$root/VERSION:." \
  --add-data "$root/sample_dining.json:." --add-data "$root/LICENSE:." --add-data "$root/README.md:." \
  --collect-data tzdata --copy-metadata icalendar --copy-metadata recurring-ical-events \
  --hidden-import embedded_auth --hidden-import embedded_macos \
  --hidden-import objc --hidden-import WebKit --hidden-import PyObjCTools.AppHelper \
  --hidden-import AppKit --hidden-import Foundation \
  --exclude-module playwright --exclude-module greenlet --exclude-module embedded_windows \
  --exclude-module embedded_linux --exclude-module linux_env \
  "$root/desktop_main.py"

app="$stage/THU-Days.app"
mv "$release/app/THU-Days.app" "$app"
icon=$(plutil -extract CFBundleIconFile raw -o - "$app/Contents/Info.plist")
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$version" "$app/Contents/Info.plist"
cmp "$root/packaging/THU-Days.icns" "$app/Contents/Resources/$icon"
modules="$release/modules.txt"
"$root/.thu-days/venv/bin/pyi-archive_viewer" --brief --recursive "$app/Contents/MacOS/THU-Days" > "$modules"
for module in release_update embedded_auth embedded_macos objc WebKit PyObjCTools.AppHelper AppKit Foundation webview.platforms.cocoa; do
    if ! grep -Fxq " $module" "$modules"; then
        echo "Mac 应用缺少 $module" >&2
        exit 1
    fi
done
if [ -e "$app/Contents/Resources/browsers" ] || grep -Eq '^ (playwright|greenlet|embedded_windows|embedded_linux|linux_env)(\.|$)' "$modules"; then
    echo "Mac 应用包含多余的浏览器或其他平台组件" >&2
    exit 1
fi
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
"$app/Contents/MacOS/THU-Days" --check
ln -s /Applications "$stage/Applications"
hdiutil create -quiet -volname THU-Days -srcfolder "$stage" -format UDZO "$release/THU-Days.dmg"
hdiutil verify "$release/THU-Days.dmg"
mv "$release/THU-Days.dmg" "$root/dist/THU-Days.dmg"
if [ -e "$root/dist/THU-Days.app" ]; then
    mv "$root/dist/THU-Days.app" "$release/previous.app"
fi
mv "$app" "$root/dist/THU-Days.app"
echo "$root/dist/THU-Days.app"
