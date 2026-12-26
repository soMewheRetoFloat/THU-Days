#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ "$(uname -s)-$(uname -m)" != Linux-x86_64 ]]; then
    echo "请在 Linux x86_64 系统上构建。" >&2
    exit 1
fi

root=$PWD
build="$root/.thu-days/linux"
name=THU-Days-linux-x86_64.AppImage
export TMPDIR="$root/.thu-days/work"
export PYINSTALLER_CONFIG_DIR="$build/cache"
mkdir -p "$TMPDIR" "$build" "$root/dist"
release=$(mktemp -d "$build/release.XXXXXXXX")
trap 'rm -rf -- "$release"' EXIT
export PLAYWRIGHT_BROWSERS_PATH="$release/browsers"
appdir="$release/THU-Days.AppDir"
app="$release/$name"

download() {
    local url="$1" file="$2" sha="$3"
    curl -fsSL --proto '=https' --proto-redir '=https' "$url" -o "$file"
    printf '%s  %s\n' "$sha" "$file" | sha256sum --check
}
download https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
    "$release/appimagetool" ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
download https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
    "$release/runtime" 2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
chmod +x "$release/appimagetool"

# 窗口和后台认证共用完整版 Chromium，只收录当前版本的浏览器目录。
python -m playwright install --no-shell chromium
chromium=("$PLAYWRIGHT_BROWSERS_PATH"/chromium-[0-9]*)
if [[ ${#chromium[@]} != 1 || ! -x "${chromium[0]}/chrome-linux64/chrome" ]]; then
    echo "无法确认 Playwright 当前使用的 Chromium 版本。" >&2
    exit 1
fi
python -m PyInstaller --name THU-Days --onedir --noupx --log-level WARN \
    --specpath "$release" --distpath "$release" --workpath "$release/work" \
    --add-data "$root/templates:templates" --add-data "$root/static:static" \
    --add-data "$root/VERSION:." \
    --add-data "$root/sample_dining.json:." --add-data "$root/LICENSE:." --add-data "$root/README.md:." \
    --collect-data tzdata --copy-metadata icalendar --copy-metadata recurring-ical-events \
    --exclude-module native_window --exclude-module webview \
    --exclude-module embedded_macos --exclude-module embedded_windows \
    "$root/linux_main.py"

mkdir -p "$appdir/usr"
mv "$release/THU-Days" "$appdir/usr/bin"
ln -s usr/bin/THU-Days "$appdir/AppRun"
internal="$appdir/usr/bin/_internal"
mkdir "$internal/browsers"
cp -a "${chromium[0]}" "$internal/browsers/"
python packaging/linux/check_bundle.py "$appdir/usr/bin/THU-Days" "${chromium[0]##*/}"

cp packaging/linux/THU-Days.desktop "$appdir/"
desktop-file-validate "$appdir/THU-Days.desktop"
icon="$root/static/THU-Days.ico"
frame=$(identify -format '%w %h\n' "$icon" | awk '$1 == 256 && $2 == 256 {print NR - 1}')
[[ "$frame" =~ ^[0-9]+$ ]]
convert "${icon}[${frame}]" "$appdir/THU-Days.png"
[[ "$(identify -format '%wx%h' "$appdir/THU-Days.png")" == 256x256 ]]
ARCH=x86_64 "$release/appimagetool" --appimage-extract-and-run \
    --runtime-file "$release/runtime" "$appdir" "$app"

# 使用空白用户目录运行成品，避免外部浏览器缓存影响检查结果。
unset PLAYWRIGHT_BROWSERS_PATH PLAYWRIGHT_NODEJS_PATH
mkdir -m 700 "$release/home"
export HOME="$release/home" THU_DAYS_CHECK_APPIMAGE="$app"
timeout 180s xvfb-run -a "$app" --appimage-extract-and-run --check
if [[ -r /dev/fuse && -w /dev/fuse ]]; then
    timeout 180s xvfb-run -a "$app" --check
else
    echo "当前环境没有可用的 /dev/fuse，仅验证了解压运行。"
fi
mv "$app" "$root/dist/$name"
echo "$root/dist/$name"
