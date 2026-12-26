import argparse
import os
import socket
from pathlib import Path

import uvicorn

from app import app
from release_update import appimage_path
from run import HOST, BrowserServer


def main():
    parser = argparse.ArgumentParser(prog="THU-Days")
    parser.add_argument("--check", action="store_true", help="检查窗口与示例报告后退出")
    args = parser.parse_args()
    if args.check and "THU_DAYS_CHECK_APPIMAGE" in os.environ:
        image = appimage_path()
        if image is None or not image.samefile(os.environ["THU_DAYS_CHECK_APPIMAGE"]):
            raise RuntimeError("未能确认应用更新所需的 AppImage 路径")
    root = Path(__file__).resolve().parent
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(root / "browsers")
    os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(root / "playwright" / "driver" / "node")
    with socket.create_server((HOST, 0)) as listener:
        config = uvicorn.Config(app, host=HOST, port=listener.getsockname()[1],
                                log_config=None, access_log=False, ws="none")
        server = BrowserServer(config)
        server.packaged = True
        server.check = args.check
        server.run(sockets=[listener])
        if not server.started:
            raise RuntimeError("年度总结服务未能启动")


if __name__ == "__main__":
    main()
