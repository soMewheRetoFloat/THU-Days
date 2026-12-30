import asyncio
import ctypes
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import httpx


REPOSITORY = "soMewheRetoFloat/THU-Days"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
ASSETS = {"darwin": "THU-Days.dmg", "win32": "THU-Days.exe", "linux": "THU-Days-linux-x86_64.AppImage"}
HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
         "github-releases.githubusercontent.com"}
LIMIT = 600 * 1024 * 1024
logger = logging.getLogger(__name__)


class UpdateError(Exception):
    pass


def version_numbers(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", value):
        raise UpdateError("无法确认正式版的版本号。")
    return tuple(map(int, value.split(".")))


VERSION = Path(__file__).with_name("VERSION").read_text(encoding="ascii").strip()
version_numbers(VERSION)
CHANGELOG = Path(__file__).with_name("static") / "changelog.json"
DOWNLOAD_GUIDE = "macOS（Apple 芯片）下载 .dmg，Windows x64 下载 .exe，Linux x86_64 下载 .AppImage 并允许作为程序运行，Chrome / Edge 与 Firefox（127+）浏览器扩展下载对应 .zip 解压加载。安装说明见仓库首页。"


def changelog_entries():
    return json.loads(CHANGELOG.read_text(encoding="utf-8"))


def changelog_for(version):
    for entry in changelog_entries():
        if entry.get("version") == version:
            return entry
    return None


def format_release_notes(version):
    version_numbers(version)
    entry = changelog_for(version)
    if not entry or not entry.get("items"):
        raise UpdateError(f"static/changelog.json 缺少版本 {version} 的更新日志。")
    lines = [f"## v{version} · {entry['title']}", ""]
    if entry.get("summary"):
        lines.extend([entry["summary"], ""])
    for item in entry["items"]:
        lines.append(f"- **{item['kind']}**：{item['text']}")
    lines.extend(["", "---", "", DOWNLOAD_GUIDE])
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    digest: str
    name: str = ASSETS[sys.platform]
    notes: str = ""

    @property
    def url(self):
        return f"https://github.com/{REPOSITORY}/releases/download/v{self.version}/{self.name}"

    @classmethod
    def parse(cls, data, name=ASSETS[sys.platform]):
        if name not in ASSETS.values():
            raise UpdateError("无法识别此安装包。")
        tag = data["tag_name"]
        if (data["draft"] is not False or data["prerelease"] is not False
                or not isinstance(tag, str) or not tag.startswith("v")):
            raise UpdateError("这条发布记录不是正式版。")
        version = tag[1:]
        version_numbers(version)
        files = [a for a in data["assets"] if a["name"] == name]
        if len(files) != 1 or files[0]["state"] != "uploaded":
            raise UpdateError("最新版本缺少当前系统的安装包。")
        asset = files[0]
        size, digest = asset["size"], asset["digest"]
        if (type(size) is not int or not 0 < size <= LIMIT or not isinstance(digest, str)
                or not re.fullmatch("sha256:[0-9a-f]{64}", digest)):
            raise UpdateError("安装包大小或校验值无效。")
        body = data.get("body")
        notes = body.strip()[:8000] if isinstance(body, str) else ""
        release = cls(version, size, digest[7:], name, notes)
        if asset["browser_download_url"] != release.url:
            raise UpdateError("下载地址与发布仓库不符。")
        return release


def check_url(url):
    if url.scheme != "https" or url.host not in HOSTS or url.port is not None or url.userinfo:
        raise UpdateError("下载地址不属于 GitHub。")


def verify(file, release):
    if file.is_symlink() or not file.is_file() or file.stat().st_size != release.size:
        raise UpdateError("更新文件不完整。")
    with file.open("rb") as content:
        if hashlib.file_digest(content, "sha256").hexdigest() != release.digest:
            raise UpdateError("更新文件的 SHA-256 校验失败。")


async def download(client, release, path, on_progress=None):
    url = httpx.URL(release.url)
    for _ in range(5):
        check_url(url)
        async with client.stream("GET", url) as response:
            if response.has_redirect_location:
                url = response.next_request.url
                continue
            response.raise_for_status()
            total = 0
            if on_progress is not None:
                on_progress(0)
            with path.open("xb") as dest:
                async for block in response.aiter_raw():
                    total += len(block)
                    if total > release.size:
                        raise UpdateError("更新文件超过发布的大小。")
                    dest.write(block)
                    if on_progress is not None:
                        on_progress(total)
                dest.flush()
                os.fsync(dest.fileno())
            verify(path, release)
            return
    raise UpdateError("下载地址跳转次数过多。")


def appimage_path():
    image = Path(os.environ.get("APPIMAGE", ""))
    return image if image.is_absolute() else None


def locations():
    if sys.platform == "darwin":
        target = Path(sys.executable).resolve().parents[2]
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        target = Path(os.environ["THU_DAYS_LAUNCHER"])
        base = Path(os.environ["LOCALAPPDATA"])
    else:
        target = appimage_path()
        if target is None:
            raise UpdateError("未找到可更新的 AppImage 路径。")
        base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".config"
    return target, base / "THU-Days" / "disable-auto-update"


def detach_mac(mount):
    for delay in (0.2, 0.5):
        try:
            subprocess.run(["/usr/bin/hdiutil", "detach", mount], check=True)
            return
        except subprocess.CalledProcessError:
            time.sleep(delay)
    subprocess.run(["/usr/bin/hdiutil", "detach", "-force", mount], check=True)


def stage_mac(image, version):
    mount = image.parent / "volume"
    mount.mkdir()
    app = image.parent / "THU-Days.app"
    subprocess.run(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
                    "-mountpoint", mount, image], check=True, stdin=subprocess.DEVNULL)
    copied = False
    try:
        subprocess.run(["/usr/bin/ditto", mount / app.name, app], check=True)
        copied = True
    finally:
        try:
            detach_mac(mount)
        except (OSError, subprocess.CalledProcessError):
            if copied:
                raise
            logger.exception("复制应用失败后无法卸载更新卷 %s", mount)
    check_mac(app, version)


def check_mac(app, version):
    with (app / "Contents/Info.plist").open("rb") as source:
        info = plistlib.load(source)
    if (app.is_symlink() or not isinstance(info, dict) or info.get("CFBundleIdentifier") != "org.thudays.annual"
            or info.get("CFBundleShortVersionString") != version or info.get("CFBundleExecutable") != "THU-Days"):
        raise UpdateError("应用标识或版本号与发布信息不符。")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)


def swap_mac(app, target):
    # 两个应用位于同一文件系统，交换失败时保留原应用。
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(app), os.fsencode(target), 0x00000002) != 0:  # RENAME_SWAP
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def handoff_windows(file, target, release, identity):
    import _winapi

    # 等待启动器退出后才更换正在使用的 exe。只向子进程传递等待权限。
    handle = _winapi.OpenProcess(0x00100000, True, os.getppid())
    try:
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": [handle]}
        child = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve())],
                                 startupinfo=startup, stdin=subprocess.PIPE)
        with child.stdin:
            child.stdin.write(json.dumps([handle, str(file), str(target), release.__dict__, identity]).encode())
    finally:
        _winapi.CloseHandle(handle)


def report_failure():
    logger.exception("应用更新失败")
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(None, "更新失败。请重新打开应用并检查更新。", "THU-Days", 0x30)
        except OSError:
            logger.exception("无法显示更新失败提示")


def replace_windows():
    import _winapi

    handle, file, target, release, identity = json.load(sys.stdin.buffer)
    file, target = Path(file), Path(target)
    launcher = Path(os.environ["THU_DAYS_LAUNCHER"])
    folder = file.parent
    # 只有启动器旁的更新目录可以递归清理。
    trusted = (launcher.is_absolute() and folder.parent == launcher.parent
               and folder.name.startswith(".thu-update-") and not folder.is_symlink()
               and not folder.is_junction())
    try:
        if not trusted or target != launcher or target.suffix.lower() != ".exe" or file.name != ASSETS["win32"]:
            raise UpdateError("安装目录无效。")
        if _winapi.WaitForSingleObject(handle, 120000) != _winapi.WAIT_OBJECT_0:
            raise UpdateError("等待旧版退出超时。")
        release = Release(**release)
        for attempt in range(5):
            verify(file, release)
            ensure_unchanged(target, identity)
            try:
                os.replace(file, target)
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.1 * 2 ** attempt)
    except (OSError, UpdateError):
        if trusted:
            shutil.rmtree(folder, ignore_errors=True)
        report_failure()
        return
    try:
        folder.rmdir()
    except OSError:
        logger.warning("更新完成，无法删除临时目录 %s", folder, exc_info=True)


def file_id(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size]


def ensure_unchanged(target, identity):
    if target.is_symlink() or file_id(target) != identity:
        raise UpdateError("应用文件已变更，请重新打开应用。")


class UpdateManager:
    @classmethod
    def create(cls):
        if sys.platform == "linux" and appimage_path() is None:
            return None
        return cls()

    def __init__(self):
        self.target, self.disabled = locations()
        self.seen_file = self.disabled.with_name("seen-version")
        self.seen_version = self._read_seen_version()
        self.show_notes = self._has_unseen_notes()
        self.identity = file_id(self.target)
        self.enabled = not self.disabled.exists()
        self.state = "idle"
        self.error = None
        self.task = self.release = self.folder = None
        self.preparing = False
        self.downloaded = 0
        self.verifying = False

    def _read_seen_version(self):
        try:
            return self.seen_file.read_text(encoding="ascii").strip() or None
        except (OSError, UnicodeDecodeError):
            return None

    def _has_unseen_notes(self):
        if self.seen_version == VERSION:
            return False
        try:
            return bool(changelog_for(VERSION))
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError):
            logger.warning("无法读取版本 %s 的更新日志", VERSION, exc_info=True)
            return False

    def start(self):
        if self.enabled:
            self.request("check")

    def request(self, action):
        if action == "status":
            pass
        elif action == "dismiss_notes":
            try:
                self.seen_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.seen_file.write_text(VERSION + "\n", encoding="ascii")
                if os.name == "posix":
                    os.chmod(self.seen_file, 0o600)
            except OSError:
                return {"error": "无法保存更新日志已读状态。"}
            self.seen_version = VERSION
            self.show_notes = False
        elif self.state in ("checking", "downloading"):
            return {"error": "请等待当前更新操作完成。"}
        elif action in ("enable", "disable"):
            try:
                if action == "enable":
                    self.disabled.unlink(missing_ok=True)
                else:
                    self.disabled.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    self.disabled.touch(mode=0o600)
            except OSError:
                return {"error": "无法保存自动检查设置。"}
            self.enabled = action == "enable"
        elif action == "check" and self.state != "ready":
            self.release = self.error = None
            self.downloaded = 0
            self.verifying = False
            self.state = "checking"
            self.task = asyncio.create_task(self.run())
        elif action == "install" and self.state == "available":
            self.error = None
            self.downloaded = 0
            self.verifying = False
            self.state = "downloading"
            self.task = asyncio.create_task(self.run())
        else:
            return {"error": "当前无法执行这个更新操作。"}
        return {"current": VERSION, "enabled": self.enabled, "state": self.state, "error": self.error,
                "available": self.release.version if self.release else None,
                "available_notes": self.release.notes if self.release else "",
                "downloaded_bytes": self.downloaded,
                "total_bytes": self.release.size if self.release else 0,
                "verifying": self.verifying,
                "show_notes": self.show_notes}

    def _record_progress(self, count):
        self.downloaded = count

    async def run(self):
        # 使用独立的网络连接，学校登录信息和报告不会传给 GitHub。
        cancelled = False
        try:
            async with httpx.AsyncClient(headers={"User-Agent": f"THU-Days/{VERSION}", "Accept-Encoding": "identity"},
                                         timeout=httpx.Timeout(30, connect=10), follow_redirects=False) as client:
                if self.state == "checking":
                    response = await client.get(LATEST)
                    response.raise_for_status()
                    release = Release.parse(response.json())
                    if version_numbers(release.version) > version_numbers(VERSION):
                        self.release = release
                        self.state = "available"
                    else:
                        self.state = "current"
                else:
                    await self.prepare(client)
                    self.state = "ready"
        except asyncio.CancelledError:
            cancelled = True
            raise
        except UpdateError as exc:
            self.error = str(exc)
        except ImportError:
            self.error = "当前版本不支持 SOCKS 代理，请检查代理设置。"
        except httpx.InvalidURL:
            self.error = "代理或下载地址无效，请检查代理设置或稍后重试。"
        except httpx.HTTPError:
            self.error = "连接 GitHub 失败，请检查网络或稍后重试。"
        except (KeyError, TypeError, AttributeError, ValueError, plistlib.InvalidFileException):
            self.error = "无法确认发布信息，请稍后重试。"
        except (OSError, subprocess.CalledProcessError):
            self.error = "准备更新失败，请确认磁盘空间和应用所在目录的写入权限。"
        finally:
            self.verifying = False
            if not cancelled and (self.error or self.state not in ("available", "current", "ready")):
                self.state = "error"
                self.error = self.error or "更新操作未完成，请稍后重试。"
            if self.state != "ready":
                self.downloaded = 0
                self.try_cleanup()

    async def prepare(self, client):
        ensure_unchanged(self.target, self.identity)
        suffix = {"darwin": ".app", "win32": ".exe", "linux": ".appimage"}[sys.platform]
        if not self.target.is_absolute() or self.target.suffix.lower() != suffix:
            raise UpdateError("请保留原应用的文件扩展名。")
        if not os.access(self.target.parent, os.W_OK):
            raise UpdateError("请先把应用移到有写入权限的文件夹，再打开应用更新。")
        self.downloaded = 0
        self.verifying = False
        self.folder = Path(tempfile.mkdtemp(dir=self.target.parent, prefix=".thu-update-"))
        file = self.folder / ASSETS[sys.platform]
        await download(client, self.release, file, on_progress=self._record_progress)
        self.downloaded = self.release.size
        if sys.platform == "darwin":
            self.verifying = True
            self.preparing = True
            try:
                await asyncio.to_thread(stage_mac, file, self.release.version)
            finally:
                self.preparing = False
                self.verifying = False
        elif sys.platform == "linux":
            file.chmod(0o755)

    def cleanup(self):
        if self.folder:
            mount = self.folder / "volume"
            if sys.platform == "darwin" and os.path.ismount(mount):
                detach_mac(mount)
                if os.path.ismount(mount):
                    raise UpdateError("更新卷仍在使用，已保留临时目录。")
            shutil.rmtree(self.folder)
            self.folder = None

    def try_cleanup(self):
        try:
            self.cleanup()
        except (UpdateError, OSError, subprocess.CalledProcessError):
            logger.exception("无法清理更新目录 %s", self.folder)

    async def close(self):
        if self.task and not self.task.done():
            if not self.preparing:
                self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                return
        if self.state != "ready":
            return
        self.state = "closed"
        try:
            file = self.folder / ASSETS[sys.platform]
            verify(file, self.release)
            ensure_unchanged(self.target, self.identity)
            if sys.platform == "darwin":
                app = self.folder / "THU-Days.app"
                check_mac(app, self.release.version)
                swap_mac(app, self.target)
            elif sys.platform == "win32":
                handoff_windows(file, self.target, self.release, self.identity)
                self.folder = None
            else:
                os.replace(file, self.target)
        except (UpdateError, OSError, subprocess.CalledProcessError, plistlib.InvalidFileException):
            report_failure()
        finally:
            self.try_cleanup()


if __name__ == "__main__" and sys.platform == "win32":
    replace_windows()
