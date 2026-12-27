import argparse
import os
import socket

import uvicorn

from app import app
from linux_env import ensure_linux_environment
from native_window import run_native
from release_update import appimage_path
from run import HOST


def main():
    parser = argparse.ArgumentParser(prog="THU-Days")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="检查窗口与示例报告后退出")
    group.add_argument("--check-auth", action="store_true", help="检查窗口、学校认证入口与示例报告后退出")
    args = parser.parse_args()
    check = "--check-auth" if args.check_auth else ("--check" if args.check else None)
    if check and "THU_DAYS_CHECK_APPIMAGE" in os.environ:
        image = appimage_path()
        if image is None or not image.samefile(os.environ["THU_DAYS_CHECK_APPIMAGE"]):
            raise RuntimeError("未能确认应用更新所需的 AppImage 路径")
    ensure_linux_environment()
    with socket.create_server((HOST, 0)) as listener:
        config = uvicorn.Config(app, host=HOST, port=listener.getsockname()[1],
                                log_config=None, access_log=False, ws="none")
        run_native(config, listener, check=check)


if __name__ == "__main__":
    main()
