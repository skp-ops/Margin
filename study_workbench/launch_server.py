#!/usr/bin/env python3
"""Detach the local workbench server from the controlling terminal."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 6:
        print(
            "usage: launch_server.py PYTHON SERVER HOST PORT LOG_FILE",
            file=sys.stderr,
        )
        return 2
    python_bin, server_script, host, port, log_file = sys.argv[1:]
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(log_file, "ab", buffering=0) as log_handle:
            process = subprocess.Popen(
                [
                    python_bin,
                    "-u",
                    server_script,
                    "--host",
                    host,
                    "--port",
                    port,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
                cwd=str(Path(server_script).resolve().parent.parent),
            )
    except OSError as exc:
        print(f"无法启动工作台进程：{exc}", file=sys.stderr)
        return 1
    print(process.pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
