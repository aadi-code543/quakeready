"""
export_onnx.py - turn the YOLOE model into an ONNX file for the website.

Run this (with the full requirements.txt installed) whenever you change the
object names ("prompts") in app/hazards.py:

    python tools/export_onnx.py

What it does:
  1. Loads YOLOE and sets our prompts, exactly like app/detector.py does.
     This is the only step that needs PyTorch and the big text encoder.
  2. Exports it to ONNX, a standard file format for neural networks. The
     prompts become fixed numbers inside the file, so the website never
     needs the text encoder.
  3. Cuts off the segmentation-mask output (we only use boxes).
  4. Saves the list of prompts next to it, so detector.py can check that the
     file still matches hazards.py.

Output: models/quakeready-yoloe.onnx and models/quakeready-yoloe.json
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import onnx  # noqa: E402

from app import detector  # noqa: E402
from app.hazards import all_prompts  # noqa: E402


def main():
    model, _ = detector._load_model()
    # dynamic=True lets the file accept any photo shape (not only 640x640),
    # so it pads photos exactly like Ultralytics does on a laptop.
    exported = Path(model.export(format="onnx", imgsz=detector.IMG_SIZE,
                                 dynamic=True, simplify=True, opset=17))
    detector.MODELS_DIR.mkdir(exist_ok=True)
    onnx.utils.extract_model(str(exported), str(detector.ONNX_FILE), ["images"], ["output0"])
    prompts, _ = all_prompts()
    detector.ONNX_PROMPTS_FILE.write_text(json.dumps(
        {"model": detector.MODEL_FILE, "prompts": prompts}, indent=1))
    exported.unlink()
    size_mb = detector.ONNX_FILE.stat().st_size / 1e6
    print(f"Saved {detector.ONNX_FILE} ({size_mb:.0f} MB) and {detector.ONNX_PROMPTS_FILE.name}")


if __name__ == "__main__":
    main()
