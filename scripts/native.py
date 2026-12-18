"""Small process manager for the laptop profile."""

import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import psutil

root = Path(".local").resolve()
exe = root / "llama/build/bin/llama-server"
services = {
    "desk": (8181, "health"),
    "api": (8180, "health"),
    "llm": (8182, "v1/models"),
}


def process(name):
    file = root / (name + ".pid")
    if file.exists():
        try:
            p = psutil.Process(int(file.read_text()))
            expected = str(exe) if name == "llm" else f"nimbus.{name}:app"
            if expected in p.cmdline() and p.cwd() == str(Path.cwd()):
                return p
        except psutil.NoSuchProcess:
            pass


def start(name):
    port, health = services[name]
    if not process(name):
        cmd = (
            [
                str(exe),
                "-m",
                ".local/models/qwen.gguf",
                "--alias",
                "Qwen3-4B-Instruct-2507-Q4_K_M",
                "-c",
                "24576",
                "-np",
                "4",
                "-ngl",
                "99",
                "--no-webui",
            ]
            if name == "llm"
            else [sys.executable, "-m", "uvicorn", f"nimbus.{name}:app", "--no-access-log"]
        )
        with (root / (name + ".log")).open("a") as log:
            p = subprocess.Popen(
                cmd + ["--host", "127.0.0.1", "--port", str(port)],
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            (root / (name + ".pid")).write_text(str(p.pid))
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/{health}", timeout=5) as r:
                if r.status == 200:
                    print(name, port, "ok")
                    return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"check .local/{name}.log")


def stop(name):
    if p := process(name):
        p.send_signal(signal.SIGTERM)
        p.wait(30)


if __name__ == "__main__":
    action = sys.argv[1]
    for name in sys.argv[2:] or services:
        if action in ("down", "restart"):
            stop(name)
        if action in ("up", "restart"):
            start(name)
