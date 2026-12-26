import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from check_runtime import RUNTIME, check_runtime


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORK = ROOT / ".thu-days" / "win"
DOWNLOADS = WORK / "downloads"
DEST = ROOT / "dist" / "THU-Days.exe"
PYTHON = "python-3.12.10-embed-amd64.zip"
PYTHON_HASH = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
FILES = (
    "desktop_main.py", "run.py", "app.py", "desktop.py", "campus_session.py",
    "embedded_auth.py", "embedded_windows.py", "release_update.py",
    "native_window.py", "school_auth.py", "campus_api.py", "campus_http.py",
    "card_transport.py", "library_seats.py", "campus_imports.py", "campus_calendar.py",
    "campus_history.py", "campus_sports.py",
    "sample_dining.json", "README.md", "LICENSE", "requirements.txt", "VERSION",
)


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fetch(name, url, digest, offline):
    target = DOWNLOADS / name
    if not target.is_file():
        if offline:
            raise FileNotFoundError(target)
        print(f"正在下载 {name}", flush=True)
        partial = target.with_suffix(".part")
        with urlopen(url, timeout=120) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        if checksum(partial) != digest:
            raise ValueError(f"{name} 下载校验失败")
        partial.replace(target)
    if checksum(target) != digest:
        raise ValueError(f"请检查本机缓存 {target} 的 SHA-256 校验值")
    return target


def add_file(archive, path, name):
    # 统一 ZIP 时间，避免仅因重新构建就生成新的程序缓存目录。
    entry = ZipInfo(name)
    entry.compress_type = ZIP_DEFLATED
    with archive.open(entry, "w") as out, path.open("rb") as source:
        shutil.copyfileobj(source, out)


def install_wheels(stage, offline):
    # pip 在跨平台下载时会按构建机解析系统标记，显式列出 Windows 依赖以免引入 macOS 框架。
    wheel_args = [
        "--platform", "win_amd64", "--implementation", "cp", "--python-version", "3.12", "--abi", "cp312",
        "--only-binary=:all:", "--no-deps", "--find-links", str(DOWNLOADS), "-r", str(HERE / "webview.txt"),
        "-r", str(ROOT / "requirements.txt"), "-r", str(HERE / "constraints.txt"), "colorama==0.4.6",
    ]
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
    if not offline:
        # proxy-tools 仅发布了源码包，可在构建机上生成通用 wheel。
        subprocess.run([*pip, "wheel", "--no-deps", "--wheel-dir", DOWNLOADS, "proxy-tools==0.1.0"], check=True)
        subprocess.run([*pip, "download", "-d", DOWNLOADS, *wheel_args], check=True)
    subprocess.run([
        *pip, "install", "--no-index", "--no-compile", "--no-warn-conflicts",
        "--target", stage, *wheel_args,
    ], check=True)


def pack_runtime(scratch, stage):
    bundle = scratch / RUNTIME.name
    with ZipFile(bundle, "w") as archive:
        for path in sorted(stage.rglob("*")):
            relative = path.relative_to(stage)
            if path.is_file() and relative.parts[0] not in ("bin", "Scripts"):
                add_file(archive, path, relative.as_posix())
    check_runtime(bundle)
    bundle.replace(RUNTIME)


def prepare(scratch, offline):
    subprocess.run(["go", "mod", "download"], check=True, cwd=scratch)
    python = fetch(PYTHON, f"https://www.python.org/ftp/python/3.12.10/{PYTHON}", PYTHON_HASH, offline)
    stage = scratch / "runtime"
    install_wheels(stage, offline)
    with ZipFile(python) as archive:
        archive.extractall(stage)
    print("正在打包 Windows 运行环境", flush=True)
    pack_runtime(scratch, stage)


def assemble(scratch):
    bundle = scratch / "bundle.zip"
    shutil.copyfile(RUNTIME, bundle)
    check_runtime(bundle)
    with ZipFile(bundle, "a") as archive:
        for name in FILES:
            add_file(archive, ROOT / name, name)
        for folder in ("static", "templates"):
            for path in sorted((ROOT / folder).rglob("*")):
                if path.is_file() and not path.name.startswith("."):
                    add_file(archive, path, path.relative_to(ROOT).as_posix())
        goroot = Path(subprocess.check_output(["go", "env", "GOROOT"], text=True).strip())
        # Homebrew 在 libexec 的上一层提供 Go 许可。
        go_package = goroot.parent if goroot.name == "libexec" else goroot
        add_file(archive, go_package / "LICENSE", "GO-LICENSE.txt")
    build_id = checksum(bundle)[:20]
    for name in ("archive.go", "launch_windows.go", "bundle_test.go"):
        shutil.copyfile(HERE / name, scratch / name)
    print("正在构建 Windows x64 应用", flush=True)
    # 使用本机 Go 生成图标资源，按包编译时一起链接 .syso。
    subprocess.run(["go", "run", HERE / "icon" / "main.go", ROOT / "static" / "THU-Days.ico"],
                   check=True, cwd=scratch)
    subprocess.run([
        "go", "build", "-trimpath", "-buildvcs=false", "-ldflags",
        f"-s -w -H windowsgui -X main.bundleID={build_id}", "-o", DEST.name, ".",
    ], check=True, cwd=scratch, env={**os.environ, "GOOS": "windows", "GOARCH": "amd64", "CGO_ENABLED": "0"})
    subprocess.run(
        ["go", "test", "-v", "-count=1", "archive.go", "bundle_test.go"],
        cwd=scratch, check=True,
    )
    if os.name == "nt":
        subprocess.run(
            [scratch / DEST.name, "--check"], cwd=scratch, check=True, timeout=180,
            env={**os.environ, "LOCALAPPDATA": str(scratch / "check")},
        )
    DEST.parent.mkdir(exist_ok=True)
    (scratch / DEST.name).replace(DEST)
    print(f"{DEST}  SHA-256 {checksum(DEST)}")


def main():
    parser = argparse.ArgumentParser(description="打包 Windows x64 免安装版")
    parser.add_argument("--offline", action="store_true", help="只使用已下载好的运行环境和依赖")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="仅准备运行环境和图标编译依赖")
    mode.add_argument("--assemble", action="store_true", help="复用之前准备的运行环境，打包当前源码")
    args = parser.parse_args()
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    temp = WORK / "tmp"
    temp.mkdir(exist_ok=True)
    os.environ.update(
        TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp), GOTMPDIR=str(temp),
        GOCACHE=str(WORK / "go-cache"), GOPATH=str(WORK / "go-path"),
        GOMODCACHE=str(WORK / "go-path" / "pkg" / "mod"), GOWORK="off",
        PIP_CACHE_DIR=str(WORK / "cache"), GOTOOLCHAIN="local",
    )
    if args.offline:
        os.environ["GOPROXY"] = "off"
    with TemporaryDirectory(dir=WORK) as directory:
        scratch = Path(directory)
        for name in ("go.mod", "go.sum"):
            shutil.copyfile(HERE / name, scratch / name)
        if not args.assemble:
            prepare(scratch, args.offline)
        if not args.prepare:
            assemble(scratch)


if __name__ == "__main__":
    main()
