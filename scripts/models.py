"""Public weights only. Resume interrupted downloads and verify before use."""

import subprocess
import sys
from hashlib import sha256
from pathlib import Path

E5 = "Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78"
QWEN = "unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/a06e946bb6b655725eafa393f4a9745d460374c9"
files = {
    "tokenizer.json": (
        E5 + "/tokenizer.json",
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
    "e5.onnx": (
        E5 + "/onnx/model_quantized.onnx",
        "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    ),
    "qwen.gguf": (
        QWEN + "/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
        "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
    ),
}


def download(name):
    url, digest = files[name]
    path = Path(".local/models") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    if not path.exists():
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--retry-all-errors",
                "--retry",
                "4",
                "-C",
                "-",
                "-o",
                str(part),
                "https://huggingface.co/" + url,
            ],
            check=True,
        )
    h = sha256()
    with (path if path.exists() else part).open("rb") as f:
        for chunk in iter(lambda: f.read(2**20), b""):
            h.update(chunk)
    if h.hexdigest() != digest:
        raise ValueError(f"{name}: wrong SHA256")
    if not path.exists():
        part.rename(path)
    print(name, "OK", flush=True)


if __name__ == "__main__":
    for name in sys.argv[1:] or files:
        download(name)
