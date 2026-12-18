import os
import secrets
from pathlib import Path

if not Path(".env").exists():
    keys = ["POSTGRES_PASSWORD", "SERVICE_KEY", "LAB_KEY", "ALICE", "ANTON", "BORIS", "OLGA"]
    with os.fdopen(os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        for key in keys:
            print(key + "=" + secrets.token_hex(24), file=f)
