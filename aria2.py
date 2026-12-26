"""A private aria2c daemon controlled over JSON-RPC on localhost."""
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener

_opener = build_opener(ProxyHandler({}))  # never send localhost calls through a proxy


class Aria2:
    def __init__(self, exe, data_dir):
        self.exe, self.conf = exe, data_dir / "aria2.conf"
        self.proc = None

    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.url, self.token = f"http://127.0.0.1:{port}/jsonrpc", secrets.token_hex(16)
        # The secret goes in a private file so it does not show up in the process list
        self.conf.unlink(missing_ok=True)
        with os.fdopen(os.open(self.conf, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(f"rpc-secret={self.token}\n")
        self.proc = subprocess.Popen(
            [self.exe, f"--conf-path={self.conf}", "--enable-rpc", f"--rpc-listen-port={port}",
             f"--stop-with-process={os.getpid()}", "--max-concurrent-downloads=10", "--quiet"],
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        for _ in range(50):
            try:
                self.call("getVersion")
                return
            except OSError:
                time.sleep(0.1)
        raise OSError("aria2c did not start")

    def call(self, method, *params):
        body = {"jsonrpc": "2.0", "id": 1, "method": f"aria2.{method}",
                "params": [f"token:{self.token}", *params]}
        request = Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        # aria2 answers errors with HTTP 400, which urllib raises as an OSError
        with _opener.open(request, timeout=2) as response:
            return json.load(response)["result"]

    def stop(self):
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            self.call("shutdown")
            self.proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
        self.conf.unlink(missing_ok=True)
