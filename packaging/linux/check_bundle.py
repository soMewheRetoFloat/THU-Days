import os
import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def check_bundle(path, revision):
    archive = CArchiveReader(path)
    modules = archive.open_embedded_archive("PYZ.pyz").toc
    if "release_update" not in modules:
        raise RuntimeError("Linux 应用缺少更新模块")
    internal = Path(path).parent / "_internal"
    for name in ("playwright/driver/node", f"browsers/{revision}/chrome-linux64/chrome"):
        if not (internal / name).is_file() or not os.access(internal / name, os.X_OK):
            raise RuntimeError(f"应用内的 {name} 无法执行")


if __name__ == "__main__":
    check_bundle(*sys.argv[1:])
