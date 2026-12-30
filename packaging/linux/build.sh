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

icon="$root/static/THU-Days.ico"
frame=$(identify -format '%w %h\n' "$icon" | awk '$1 == 256 && $2 == 256 {print NR - 1}')
[[ "$frame" =~ ^[0-9]+$ ]]
convert "${icon}[${frame}]" "$release/THU-Days.png"
[[ "$(identify -format '%wx%h' "$release/THU-Days.png")" == 256x256 ]]

python -m PyInstaller --name THU-Days --onedir --noupx --log-level WARN \
    --specpath "$release" --distpath "$release" --workpath "$release/work" \
    --add-data "$root/templates:templates" --add-data "$root/static:static" \
    --add-data "$root/VERSION:." --add-data "$release/THU-Days.png:." \
    --add-data "$root/sample_dining.json:." --add-data "$root/LICENSE:." --add-data "$root/README.md:." \
    --collect-data tzdata --copy-metadata icalendar --copy-metadata recurring-ical-events \
    --hidden-import embedded_auth --hidden-import embedded_linux --hidden-import linux_env \
    --hidden-import webview.platforms.gtk --hidden-import gi --hidden-import cairo \
    --exclude-module playwright --exclude-module greenlet \
    --exclude-module embedded_macos --exclude-module embedded_windows \
    --exclude-module webview.platforms.cocoa --exclude-module webview.platforms.winforms \
    --exclude-module webview.platforms.edgechromium --exclude-module webview.platforms.qt \
    --exclude-module webview.platforms.cef \
    "$root/linux_main.py"

mkdir -p "$appdir/usr"
mv "$release/THU-Days" "$appdir/usr/bin"
ln -s usr/bin/THU-Days "$appdir/AppRun"
internal="$appdir/usr/bin/_internal"
python packaging/linux/prune_system_libs.py "$internal"
python packaging/linux/check_bundle.py "$appdir/usr/bin/THU-Days"

cp packaging/linux/THU-Days.desktop "$appdir/"
desktop-file-validate "$appdir/THU-Days.desktop"
cp "$release/THU-Days.png" "$appdir/THU-Days.png"
ARCH=x86_64 "$release/appimagetool" --appimage-extract-and-run \
    --runtime-file "$release/runtime" "$appdir" "$app"

# 使用空白用户目录验证环境扫描拒绝路径与桌面自检路径。
mkdir -m 700 "$release/home"
export HOME="$release/home" THU_DAYS_CHECK_APPIMAGE="$app"
if env -u DISPLAY -u WAYLAND_DISPLAY "$app" --appimage-extract-and-run --check \
    >"$release/headless.out" 2>"$release/headless.err"; then
    echo "缺少图形会话时未拒绝启动。" >&2
    exit 1
fi
grep -q "当前 Linux 系统环境不支持" "$release/headless.err"

run_check() {
    timeout 180s xvfb-run -a -s "-screen 0 1280x900x24" \
        dbus-run-session -- \
        env NO_AT_BRIDGE=1 GTK_A11Y=none GTK_USE_PORTAL=0 GDK_BACKEND=x11 \
            WEBKIT_DISABLE_DMABUF_RENDERER=1 WEBKIT_DISABLE_COMPOSITING_MODE=1 \
        "$@"
}

run_check "$app" --appimage-extract-and-run --check
if [[ -r /dev/fuse && -w /dev/fuse ]]; then
    run_check "$app" --check
else
    echo "当前环境没有可用的 /dev/fuse，仅验证了解压运行。"
fi
mv "$app" "$root/dist/$name"
ls -lh "$root/dist/$name"
echo "$root/dist/$name"
