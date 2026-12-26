import socket
import sys

import uvicorn

from app import app
from native_window import run_native
from run import HOST


def main():
    with socket.create_server((HOST, 0)) as listener:
        config = uvicorn.Config(app, host=HOST, port=listener.getsockname()[1],
                                log_config=None, access_log=False, ws="none")
        check = next((arg for arg in sys.argv[1:] if arg in ("--check", "--check-auth")), None)
        run_native(config, listener, check=check)


if __name__ == "__main__":
    main()
