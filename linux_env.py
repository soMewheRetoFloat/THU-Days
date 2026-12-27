from ctypes.util import find_library
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys


MIN_WEBKIT_VERSION = (2, 40, 0)
SYSTEM_LIB_DIRS = (
    "/lib",
    "/lib64",
    "/usr/lib",
    "/usr/lib64",
    "/usr/lib/x86_64-linux-gnu",
    "/usr/lib/aarch64-linux-gnu",
    "/usr/local/lib",
    "/usr/local/lib64",
)
FROZEN_GTK_VARS = (
    "GI_TYPELIB_PATH",
    "GIO_MODULE_DIR",
    "GTK_DATA_PREFIX",
    "GTK_EXE_PREFIX",
    "GTK_PATH",
    "PANGO_LIBDIR",
    "PANGO_SYSCONFDIR",
    "GDK_PIXBUF_MODULE_FILE",
)


def sanitize_frozen_gtk_env(env=None, *, meipass=None):
    target = os.environ if env is None else env
    root = getattr(sys, "_MEIPASS", None) if meipass is None else meipass
    if not root:
        return
    base = os.path.normpath(str(root))
    prefix = base + os.sep
    for name in FROZEN_GTK_VARS:
        value = target.get(name)
        if not value:
            continue
        norm = os.path.normpath(value)
        if norm == base or norm.startswith(prefix):
            target.pop(name, None)
    xdg = target.get("XDG_DATA_DIRS")
    if xdg:
        share = os.path.join(base, "share")
        kept = [part for part in xdg.split(os.pathsep) if part and os.path.normpath(part) != share]
        if kept:
            target["XDG_DATA_DIRS"] = os.pathsep.join(kept)
        else:
            target.pop("XDG_DATA_DIRS", None)
    # 还原当前进程 LD_LIBRARY_PATH，防止 WebKit2GTK 派生的 Web/Network 子进程继承 _MEIPASS。
    if "LD_LIBRARY_PATH_ORIG" in target:
        orig = target["LD_LIBRARY_PATH_ORIG"]
        if orig:
            target["LD_LIBRARY_PATH"] = orig
        else:
            target.pop("LD_LIBRARY_PATH", None)
    elif "LD_LIBRARY_PATH" in target:
        kept_libs = [
            part for part in target["LD_LIBRARY_PATH"].split(os.pathsep)
            if part and os.path.normpath(part) != base and not os.path.normpath(part).startswith(prefix)
        ]
        if kept_libs:
            target["LD_LIBRARY_PATH"] = os.pathsep.join(kept_libs)
        else:
            target.pop("LD_LIBRARY_PATH", None)


def host_subprocess_env(env=None):
    target = dict(os.environ if env is None else env)
    sanitize_frozen_gtk_env(target)
    return target


def _library_search_dirs(env):
    dirs = []
    for var in ("LD_LIBRARY_PATH_ORIG", "LD_LIBRARY_PATH"):
        raw = env.get(var, "")
        for item in raw.split(os.pathsep):
            if item and item not in dirs:
                dirs.append(item)
    for item in SYSTEM_LIB_DIRS:
        if item not in dirs:
            dirs.append(item)
    return dirs


def _has_shared_library(short_name, patterns, *, env, finder):
    if finder(short_name):
        return True
    for directory in _library_search_dirs(env):
        folder = Path(directory)
        if not folder.is_dir():
            continue
        for pattern in patterns:
            if any(folder.glob(pattern)):
                return True
    return False


def select_webkit_versions(repository=None):
    if repository is None:
        import gi

        repository = gi.Repository.get_default()
    webkit_versions = set(repository.enumerate_versions("WebKit2"))
    soup_versions = set(repository.enumerate_versions("Soup"))
    if "4.1" in webkit_versions and "3.0" in soup_versions:
        return "4.1", "3.0"
    if "4.0" in webkit_versions and "2.4" in soup_versions:
        return "4.0", "2.4"
    return None


def _default_gi_probe():
    import gi

    repo = gi.Repository.get_default()
    gtk_versions = set(repo.enumerate_versions("Gtk"))
    gdk_versions = set(repo.enumerate_versions("Gdk"))
    webkit_versions = set(repo.enumerate_versions("WebKit2"))
    soup_versions = set(repo.enumerate_versions("Soup"))
    runtime_version = None
    pair = select_webkit_versions(repo)
    if "3.0" in gtk_versions and "3.0" in gdk_versions and pair is not None:
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("WebKit2", pair[0])
        gi.require_version("Soup", pair[1])
        from gi.repository import WebKit2

        runtime_version = (
            int(WebKit2.get_major_version()),
            int(WebKit2.get_minor_version()),
            int(WebKit2.get_micro_version()),
        )
    return {
        "gtk": gtk_versions,
        "gdk": gdk_versions,
        "webkit2": webkit_versions,
        "soup": soup_versions,
        "pair": pair,
        "webkit_version": runtime_version,
    }


def probe_linux_environment(*, env=None, lib_finder=find_library, spec_finder=find_spec, gi_probe=None):
    target_env = os.environ if env is None else env
    issues = []

    if not target_env.get("DISPLAY") and not target_env.get("WAYLAND_DISPLAY"):
        issues.append("未检测到图形桌面会话（DISPLAY 与 WAYLAND_DISPLAY 均未设置）。")

    has_girepo = _has_shared_library(
        "girepository-1.0", ("libgirepository-1.0.so*",), env=target_env, finder=lib_finder
    )
    if not has_girepo:
        issues.append("缺少系统共享库 libgirepository-1.0。")

    if not _has_shared_library("gtk-3", ("libgtk-3.so*",), env=target_env, finder=lib_finder):
        issues.append("缺少系统共享库 libgtk-3。")

    if not _has_shared_library("cairo", ("libcairo.so*",), env=target_env, finder=lib_finder):
        issues.append("缺少系统共享库 libcairo。")

    if not _has_shared_library("cairo-gobject", ("libcairo-gobject.so*",), env=target_env, finder=lib_finder):
        issues.append("缺少系统共享库 libcairo-gobject。")

    has_webkit41 = (
        _has_shared_library("webkit2gtk-4.1", ("libwebkit2gtk-4.1.so*",), env=target_env, finder=lib_finder)
        and _has_shared_library("soup-3.0", ("libsoup-3.0.so*",), env=target_env, finder=lib_finder)
    )
    has_webkit40 = (
        _has_shared_library("webkit2gtk-4.0", ("libwebkit2gtk-4.0.so*",), env=target_env, finder=lib_finder)
        and _has_shared_library("soup-2.4", ("libsoup-2.4.so*",), env=target_env, finder=lib_finder)
    )
    if not (has_webkit41 or has_webkit40):
        issues.append("缺少系统共享库 WebKit2GTK（需要 libwebkit2gtk-4.1 + libsoup-3.0，或 libwebkit2gtk-4.0 + libsoup-2.4）。")

    has_gi = spec_finder("gi") is not None
    if not has_gi:
        issues.append("缺少 Python PyGObject（gi）绑定。")

    if spec_finder("cairo") is None:
        issues.append("缺少 Python pycairo（cairo）绑定。")

    if has_gi and has_girepo:
        probe = _default_gi_probe if gi_probe is None else gi_probe
        try:
            info = probe()
        except Exception as error:
            issues.append(f"加载系统 GTK / WebKit2GTK 元数据失败：{error}")
            return issues
        if "3.0" not in info["gtk"] or "3.0" not in info["gdk"]:
            issues.append("缺少 GTK 3.0 的 GObject Introspection 元数据（gir1.2-gtk-3.0）。")
        if info["pair"] is None:
            issues.append("缺少 WebKit2GTK 的 GObject Introspection 元数据（gir1.2-webkit2-4.1 或 gir1.2-webkit2-4.0）。")
        elif info["webkit_version"] is not None and info["webkit_version"] < MIN_WEBKIT_VERSION:
            current = ".".join(str(part) for part in info["webkit_version"])
            minimum = ".".join(str(part) for part in MIN_WEBKIT_VERSION[:2])
            issues.append(f"系统 WebKit2GTK 版本过低（当前 {current}，需要 {minimum} 及以上）。")

    return issues


def format_unsupported_message(issues):
    lines = [
        "当前 Linux 系统环境不支持直接运行 THU-Days（需要 GTK 3 与 WebKit2GTK 2.40+）：",
        *[f"  - {item}" for item in issues],
        "",
        "请先安装对应系统依赖后重试：",
        "  Ubuntu / Debian: sudo apt install libgtk-3-0 libwebkit2gtk-4.1-0 gir1.2-gtk-3.0 gir1.2-webkit2-4.1",
        "  Fedora:          sudo dnf install gtk3 webkit2gtk4.1",
        "  Arch Linux:      sudo pacman -S gtk3 webkit2gtk-4.1",
    ]
    return "\n".join(lines)


def _notify_graphical_error(message):
    if sys.stderr.isatty() or (not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")):
        return
    clean_env = host_subprocess_env()
    for command in (
        ("zenity", "--error", "--no-markup", "--title=THU-Days 环境不支持", f"--text={message}"),
        ("kdialog", "--error", message, "--title", "THU-Days 环境不支持"),
    ):
        executable = shutil.which(command[0])
        if not executable:
            continue
        try:
            subprocess.Popen(
                [executable, *command[1:]],
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass
        return


def ensure_linux_environment():
    sanitize_frozen_gtk_env()
    issues = probe_linux_environment()
    if not issues:
        return
    message = format_unsupported_message(issues)
    print(message, file=sys.stderr, flush=True)
    _notify_graphical_error(message)
    raise SystemExit(1)
