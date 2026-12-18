"""Private Unix socket in the project directory, no TCP listener."""

import subprocess
import sys
from pathlib import Path

from pgserver._commands import POSTGRES_BIN_PATH

data = Path(".local/pg").resolve()


def pg(cmd, *args, check=True):
    return subprocess.run([POSTGRES_BIN_PATH / cmd, "-D", data, *args], check=check)


if sys.argv[1] == "up":
    if not (data / "PG_VERSION").exists():
        pg("initdb", "--no-locale", "-E", "UTF8", "-U", "postgres", "-A", "trust")
    if pg("pg_ctl", "status", check=False).returncode:
        pg("pg_ctl", "-o", f"""-h '' -k '{data}'""", "-l", str(data / "server.log"), "-w", "start")
elif (data / "postmaster.pid").exists():
    pg("pg_ctl", "-m", "fast", "-w", "stop")
