import os
from pathlib import Path
import subprocess
import sys

from PyInstaller.archive.readers import CArchiveReader
from prune_system_libs import KEEP_TOP_LEVEL_LIB_PREFIXES, is_top_level_shared_lib


REQUIRED_MODULES = (
    "release_update",
    "embedded_auth",
    "embedded_linux",
    "linux_env",
    "native_window",
    "webview.platforms.gtk",
    "gi",
    "cairo",
)
FORBIDDEN_PREFIXES = (
    "playwright",
    "greenlet",
    "embedded_macos",
    "embedded_windows",
    "webview.platforms.cocoa",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "webview.platforms.qt",
    "webview.platforms.cef",
)
FORBIDDEN_INTERNAL_GLOBS = (
    "browsers",
    "playwright",
    "gi_typelibs",
    "gio_modules",
    "lib/gdk-pixbuf",
)


def _check_ldd(binary, internal):
    env = dict(os.environ)
    existing = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = f"{internal}{os.pathsep}{existing}" if existing else str(internal)
    output = subprocess.check_output(["ldd", str(binary)], text=True, env=env)
    missing = [line.strip() for line in output.splitlines() if "not found" in line]
    if missing:
        raise RuntimeError(f"{binary.relative_to(internal.parent)} 存在未解析的共享库: {'; '.join(missing)}")


def check_bundle(path):
    binary = Path(path)
    archive = CArchiveReader(str(binary))
    modules = set(archive.open_embedded_archive("PYZ.pyz").toc)
    for name in REQUIRED_MODULES:
        if name not in modules:
            raise RuntimeError(f"Linux 应用缺少模块 {name}")
    for module in modules:
        for prefix in FORBIDDEN_PREFIXES:
            if module == prefix or module.startswith(prefix + "."):
                raise RuntimeError(f"Linux 应用包含多余模块 {module}")
    internal = binary.parent / "_internal"
    if not (internal / "THU-Days.png").is_file():
        raise RuntimeError("Linux 应用缺少主窗口图标 THU-Days.png")
    if not (internal / "webview" / "js" / "api.js").is_file():
        raise RuntimeError("Linux 应用缺少 pywebview 桥接脚本 webview/js/api.js")
    for pattern in FORBIDDEN_INTERNAL_GLOBS:
        matched = list(internal.glob(pattern))
        if matched:
            raise RuntimeError(f"Linux 应用包含不应打包的组件: {matched[0].name}")
    for entry in sorted(internal.iterdir()):
        if entry.is_dir():
            continue
        if is_top_level_shared_lib(entry.name) and not entry.name.startswith(KEEP_TOP_LEVEL_LIB_PREFIXES):
            raise RuntimeError(f"Linux 应用顶层包含未剥离的宿主共享库: {entry.name}")
    _check_ldd(binary, internal)
    gi_ext = list((internal / "gi").glob("_gi*.so"))
    cairo_ext = list((internal / "cairo").glob("_cairo*.so"))
    if not gi_ext or not cairo_ext:
        raise RuntimeError("Linux 应用缺少 PyGObject 或 pycairo 原生扩展")
    checked = 0
    for ext in sorted(internal.rglob("*.so*")):
        if ext.is_file() and not ext.is_symlink() and (ext.suffix == ".so" or ".so." in ext.name):
            _check_ldd(ext, internal)
            checked += 1
    if checked < 2:
        raise RuntimeError("未能核验 Linux 应用内的原生扩展共享库")


if __name__ == "__main__":
    check_bundle(sys.argv[1])
