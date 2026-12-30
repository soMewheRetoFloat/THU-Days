from pathlib import Path
import shutil
import sys


PRUNE_DIRS = (
    "gi_typelibs",
    "gio_modules",
    "lib/gdk-pixbuf",
    "share/glib-2.0",
    "share/gtk-3.0",
    "share/icons",
    "share/themes",
    "share/mime",
    "share/fontconfig",
    "share/locale",
)

# 顶层 _internal/ 仅保留 Python 运行时与跨发行版 SONAME 不一致的轻量压缩/数值库，
# 其余宿主系统共享库（GTK/WebKit2GTK/GLib/OpenSSL/LZMA/UUID/图形库等）一律交由宿主动态加载。
KEEP_TOP_LEVEL_LIB_PREFIXES = (
    "libpython",
    "libbz2.so",
    "libmpdec.so",
)


def is_top_level_shared_lib(name):
    return name.startswith("lib") and (name.endswith(".so") or ".so." in name)


def prune_internal(internal_dir):
    root = Path(internal_dir)
    if not root.is_dir():
        raise FileNotFoundError(root)
    removed = []
    for rel in PRUNE_DIRS:
        target = root / rel
        if target.exists():
            shutil.rmtree(target)
            removed.append(rel)
    for parent in ("share", "lib"):
        folder = root / parent
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            continue
        name = entry.name
        if is_top_level_shared_lib(name) and not name.startswith(KEEP_TOP_LEVEL_LIB_PREFIXES):
            entry.unlink()
            removed.append(name)
    return removed


if __name__ == "__main__":
    pruned = prune_internal(sys.argv[1])
    print(f"已剥离 {len(pruned)} 项宿主系统库或目录。")
