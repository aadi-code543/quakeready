"""
download_model.py - fetch the exported ONNX model for the website.

The model file is 84 MB, too big to keep in the Git repository comfortably,
so it's attached to a GitHub Release instead. Render runs this script while
it builds the site (see render.yaml). You can also run it on your laptop:

    python tools/download_model.py

After that, app/detector.py uses the ONNX model instead of PyTorch.
If you export a new model (tools/export_onnx.py), upload it to a new release
and update MODEL_URL and MODEL_SHA256 below.
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "models" / "quakeready-yoloe.onnx"
MODEL_URL = ("https://github.com/aadi-code543/quakeready/releases/download/"
             "model-v1/quakeready-yoloe.onnx")
# A fingerprint of the correct file, so a broken download is caught.
MODEL_SHA256 = "b3ffdd36e1ebd57dbed748b2fac16defa95c4a1b858f590857df6a7450220123"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    if TARGET.exists() and sha256(TARGET) == MODEL_SHA256:
        print(f"{TARGET.name} is already here.")
        return
    TARGET.parent.mkdir(exist_ok=True)
    print(f"Downloading {MODEL_URL} ...")
    partial = TARGET.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, partial)
    if sha256(partial) != MODEL_SHA256:
        partial.unlink()
        sys.exit("Download was corrupted (fingerprint doesn't match). Try again.")
    partial.replace(TARGET)
    print(f"Saved {TARGET} ({TARGET.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
