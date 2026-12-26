import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen


REPO = "soMewheRetoFloat/THU-Days"
OLD, NEW = "1.0.0", "1.0.1"
# 两次正式发布的 SHA256SUMS，分别核对启动文件和应用下载的文件。
ASSETS = {
    "win32": (
        "THU-Days.exe",
        "4707c103d57c6dd51f9580f07871aa180796554f691d96fd13a7d9e275c129b4",
        "0bb93a84b3b9434c9d564d84d4b6162bd846d7a91a98c46133722b0df09dc00e",
    ),
    "linux": (
        "THU-Days-linux-x86_64.AppImage",
        "4c12b43ac8c6b0f9eb649419f2143dacc183a1d18e4c63539d4a015d6e21ee24",
        "f452b239803640b9d8cd9efa7496755594a70a5fdebca138bfb4b0e8156f1031",
    ),
}
AVAILABLE = f"发现新版本 {NEW}。"
READY = "下载完成，退出应用时将自动更新。"
CURRENT = "已是最新版本。"


def verify(path, expected, stage):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"{stage}缺少常规文件")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    print(stage, path.name, "SHA-256", digest)
    if digest != expected:
        raise RuntimeError(f"{stage}与正式发布的文件不一致")


def download_old(path, expected):
    # 应用始终检查 latest，发布下一版后不能继续用这组版本验证。
    with urlopen(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=30) as response:
        latest = json.load(response)
    if latest["tag_name"] != f"v{NEW}":
        raise RuntimeError(f"最新正式版必须为 {NEW}")
    print("GitHub 最新正式版", NEW)
    url = f"https://github.com/{REPO}/releases/download/v{OLD}/{path.name}"
    with urlopen(url, timeout=60) as response, path.open("xb") as output:
        shutil.copyfileobj(response, output)
    verify(path, expected, "首次启动前")
    if sys.platform == "linux":
        path.chmod(0o755)


def wait_until(proc, predicate, description, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"{description}期间应用提前退出，退出码 {proc.returncode}")
        if predicate():
            return
        time.sleep(0.5)
    raise TimeoutError(description)


def launch(path, version, env):
    proc = subprocess.Popen([str(path)], cwd=path.parent, env=env)
    print("启动", version, path.name, "PID", proc.pid)
    return proc


def check_panel(proc, version, read, install, path):
    def wait_status(status, timeout):
        def matches():
            text = read()
            if "重新检查" in text or "重试" in text:
                raise RuntimeError("更新面板报告操作失败")
            if "检查更新时会连接 GitHub" in text:
                raise RuntimeError("更新面板未取得 GitHub 最新版本信息")
            return f"当前版本 {version}" in text and status in text

        wait_until(proc, matches, f"等待当前版本 {version} 显示「{status}」", timeout)
        print(f"当前版本 {version}，{status}")

    if version == NEW:
        wait_status(CURRENT, 60)
        return
    wait_status(AVAILABLE, 60)
    print("选择「下载并更新」")
    install()
    wait_status(READY, 300)
    _, old_digest, new_digest = ASSETS[sys.platform]
    staged, = path.parent.glob(".thu-update-*/" + path.name)
    verify(staged, new_digest, "应用下载后")
    verify(path, old_digest, "退出旧版前")


def windows(path, version, env):
    from ctypes import wintypes
    from playwright.sync_api import sync_playwright

    # 仅为本次测试启动的 WebView2 开启本机调试端口。
    with socket.create_server(("127.0.0.1", 0)) as listener:
        host, port = listener.getsockname()
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"--remote-debugging-address={host} --remote-debugging-port={port}"
    )
    proc = launch(path, version, env)

    def listening():
        with socket.socket() as probe:
            probe.settimeout(1)
            return probe.connect_ex((host, port)) == 0

    wait_until(proc, listening, "等待 WebView2 启动")
    endpoint = f"http://{host}:{port}"

    def loaded():
        with urlopen(endpoint + "/json/list", timeout=5) as response:
            return any(item["type"] == "page" and item["url"].startswith("http://127.0.0.1:")
                       for item in json.load(response))

    wait_until(proc, loaded, "等待 WebView2 载入本机首页")
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(endpoint)
        context, = browser.contexts
        page, = context.pages
        page.locator("#updateToggle").click()
        panel = page.locator("#updatePanel")
        check_panel(proc, version, panel.inner_text, page.locator("#updateInstall").click, path)

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    hwnd = user.FindWindowW(None, "清华园里的一年 · THU-Days")
    if not hwnd or not user.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
        raise ctypes.WinError(ctypes.get_last_error())
    return proc


def linux(path, version, env):
    proc = launch(path, version, env)
    window, = subprocess.check_output(
        ["xdotool", "search", "--sync", "--onlyvisible", "--name", "清华园里的一年"],
        text=True, timeout=60,
    ).splitlines()
    subprocess.run(["xdotool", "windowactivate", "--sync", window,
                    "mousemove", "--window", window, "12", "220", "click", "1"],
                   check=True, timeout=10)

    def keys(*names):
        active = subprocess.check_output(["xdotool", "getactivewindow"], text=True, timeout=5)
        if active.strip() != window:
            raise RuntimeError("应用窗口已失去焦点")
        subprocess.run(["xdotool", "key", "--clearmodifiers", "--delay", "100", *names],
                       check=True, timeout=10)

    # 只在启动时清空独立桌面的剪贴板。每个阶段要读到新的提示才能通过。
    clipboard = ["xclip", "-selection", "clipboard", "-target", "UTF8_STRING"]
    subprocess.run(clipboard, input=b" ", check=True, timeout=5)
    previous = None

    def read():
        nonlocal previous
        keys("ctrl+a")
        keys("ctrl+c")
        time.sleep(0.25)
        text = subprocess.check_output([*clipboard, "-o"], text=True, timeout=5)
        labels = ("切换账号", "更新", "一键生成年度总结", "应用更新", "当前版本", "下载并更新")
        state = (len(text), [label for label in labels if label in text])
        if state != previous:
            print("桌面复制字符数和匹配文字", *state)
            previous = state
        return text

    def home_ready():
        text = read()
        return all(label in text for label in ("切换账号", "更新", "一键生成年度总结"))

    def install():
        # Escape 将焦点送回更新按钮。再次展开后依次经过自动检查、检查更新、下载并更新。
        keys("Escape", "space", "Tab", "Tab", "Tab", "space")

    # 窗口标题先于首页脚本就绪。等页面能响应键盘并显示控件后再开始导航。
    wait_until(proc, home_ready, "等待首页显示更新按钮并响应复制", 25)
    print("已读取首页文字")
    # 品牌、六个栏目、年份、切换账号、更新。
    keys(*(["Tab"] * 10), "space")
    wait_until(proc, lambda: "应用更新" in read(), "等待展开应用更新面板", 15)
    print("已展开应用更新面板")
    check_panel(proc, version, read, install, path)
    keys("ctrl+w")
    return proc


def upgrade(path, env, run):
    name, _, new_digest = ASSETS[sys.platform]
    for version in (OLD, NEW):
        proc = run(path, version, env)
        code = proc.wait(timeout=90)
        print("关闭窗口", version, "退出码", code)
        if code:
            raise RuntimeError(f"{version} 未正常退出")
        # Windows 在启动器退出后由独立进程完成替换，等待它移除下载目录。
        wait_until(None, lambda: not any(path.parent.glob(".thu-update-*")), "等待清理更新目录", 130)
        verify(path, new_digest, f"{version} 退出后原路径")
        if not os.access(path, os.X_OK):
            raise RuntimeError("更新后缺少执行权限")
    print(f"{name} 已完整验证 {OLD} → {NEW}")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("THU_TEST_RUNNER") != "github-hosted":
        raise RuntimeError("仅在 GitHub 托管的独立测试桌面执行")
    name, old_digest, _ = ASSETS[sys.platform]
    work = Path(__file__).resolve().parents[1] / ".thu-days" / "work"
    work.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=work))
    path = folder / name
    download_old(path, old_digest)
    home = folder / "home"
    home.mkdir(mode=0o700)
    env = dict(os.environ, TMPDIR=str(folder), TMP=str(folder), TEMP=str(folder))
    if sys.platform == "linux":
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
        with subprocess.Popen(["openbox", "--sm-disable"], env=env) as manager:
            try:
                upgrade(path, env, linux)
            finally:
                manager.terminate()
    else:
        env["LOCALAPPDATA"] = str(home)
        upgrade(path, env, windows)


if __name__ == "__main__":
    main()
