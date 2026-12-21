"""Checks for the website's ONNX model (no model file or PyTorch needed)."""

import json

from app import detector
from app.hazards import all_prompts


def test_onnx_prompts_match_hazards():
    # The ONNX file has the prompt words frozen inside. If this fails, you
    # changed hazards.py: run tools/export_onnx.py and upload the new model.
    baked = json.loads(detector.ONNX_PROMPTS_FILE.read_text())["prompts"]
    assert baked == all_prompts()[0]


def test_letterbox_pads_to_multiple_of_32():
    import numpy as np
    image = np.zeros((480, 900, 3), dtype=np.uint8)   # a wide photo
    blob, scale, left, top = detector._letterbox(image)
    _, channels, h, w = blob.shape
    assert channels == 3 and w == 640 and h % 32 == 0
    assert abs(scale - 640 / 900) < 1e-9 and left == 0 and top > 0
