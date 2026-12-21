"""
detector.py - finds furniture in a photo using an open-vocabulary YOLO model.

Why not regular YOLO?
  Regular YOLO models are trained on the COCO dataset, which has 80 fixed
  classes. COCO has "tv", "bed" and "refrigerator", but NO bookshelf, dresser,
  wardrobe or water heater, which are the most dangerous things in a quake.
  Open-vocabulary models pair the YOLO detector with a text encoder, so we can
  type the names of the objects we want and it searches for those words.

Two models from Ultralytics can do this, and this file supports both:
  * YOLOE (default): newer (2025), more accurate at "zero-shot" detection,
    and its text encoder (MobileCLIP) downloads from GitHub.
  * YOLO-World: the original open-vocabulary YOLO. Uses OpenAI's CLIP text
    encoder. Set MODEL_FILE = "yolov8s-worldv2.pt" below to use it instead.

The first run downloads the model weights automatically (about 25 MB for the
detector plus a few hundred MB for the text encoder, once).

Two ways to run the model ("backends"):
  * ONNX (used on the website): if models/quakeready-yoloe.onnx exists, we run
    it with ONNX Runtime. That file is the same YOLOE model with our object
    names already "baked in", exported by tools/export_onnx.py and kept in
    the repo. It needs no PyTorch and no text encoder, so the server fits
    in 512 MB of memory.
  * Ultralytics (the original way, and the fallback): if the ONNX file is
    missing, onnxruntime isn't installed, or QUAKEREADY_BACKEND=ultralytics,
    we load the PyTorch model and compute the text embeddings.
Both give the same boxes (checked on the sample photos, Dec 2026).
"""

import importlib.util
import json
import os
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .hazards import CATALOG, all_prompts

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
ONNX_FILE = MODELS_DIR / "quakeready-yoloe.onnx"
ONNX_PROMPTS_FILE = MODELS_DIR / "quakeready-yoloe.json"  # the baked-in words

# "m" = medium model (about 60 MB). Tested on 14 real room photos (Oct 24):
# it found the door in the living-room sample that the small model called a
# cabinet, and it mixed up fewer things. About 0.3 s per photo on a laptop CPU.
# Options: "yoloe-11s-seg.pt" (smaller, twice as fast, more mistakes),
# "yoloe-11m-seg.pt", "yoloe-11l-seg.pt" (bigger, no clear gain in our test),
# or "yolov8s-worldv2.pt" for YOLO-World.
MODEL_FILE = "yoloe-11m-seg.pt"

# Ignore detections the model is less sure about than this (0 to 1).
# Open-vocabulary scores run lower than normal YOLO, so this is fairly low.
MIN_CONFIDENCE = 0.12


@lru_cache(maxsize=1)
def _load_model():
    """Load the detection model once and reuse it (loading takes a few seconds).

    lru_cache remembers the return value, so every later call is instant.
    """
    # Imported here (not at the top) so the physics tests run without
    # needing the heavy machine-learning libraries installed.
    from ultralytics import YOLOE, YOLOWorld

    prompts, keys = all_prompts()
    if "world" in MODEL_FILE:
        model = YOLOWorld(MODEL_FILE)
        model.set_classes(prompts)  # tell the model which words to look for
    else:
        model = YOLOE(MODEL_FILE)
        # YOLOE wants the words already turned into "text embeddings"
        # (lists of numbers that capture their meaning), so we compute those.
        model.set_classes(prompts, model.get_text_pe(prompts))
    return model, keys


# ---------------------------------------------------------------------------
# ONNX backend (no PyTorch). This repeats by hand the three steps Ultralytics
# does inside model.predict(): resize the photo, run the network, and sort
# through its 8,400 guesses with non-maximum suppression (NMS).
# ---------------------------------------------------------------------------

IMG_SIZE = 640   # the network looks at photos at most 640 pixels on a side
NMS_IOU = 0.5    # two boxes overlapping more than this = the same object


def use_onnx() -> bool:
    """True if we should run the exported ONNX model instead of PyTorch."""
    if os.environ.get("QUAKEREADY_BACKEND") == "ultralytics":
        return False
    return ONNX_FILE.exists() and importlib.util.find_spec("onnxruntime") is not None


@lru_cache(maxsize=1)
def _load_onnx():
    import onnxruntime as ort   # imported here, like ultralytics above

    prompts, keys = all_prompts()
    baked = json.loads(ONNX_PROMPTS_FILE.read_text())["prompts"]
    if baked != prompts:
        # The object names are frozen inside the ONNX file. If you change the
        # prompts in hazards.py, the file must be exported again.
        raise RuntimeError("hazards.py prompts changed since the ONNX model was "
                           "exported. Run: python tools/export_onnx.py")
    options = ort.SessionOptions()
    # Small servers have little memory: don't keep a big scratch buffer.
    options.enable_cpu_mem_arena = False
    threads = os.environ.get("QUAKEREADY_THREADS")
    if threads:
        options.intra_op_num_threads = int(threads)
    session = ort.InferenceSession(str(ONNX_FILE), options,
                                   providers=["CPUExecutionProvider"])
    return session, prompts, keys


def _letterbox(image_bgr):
    """Shrink the photo so its long side is 640 px, then pad the edges with
    gray so both sides are a multiple of 32 (the network needs that).
    Returns the network input plus the scale and padding, to undo it later."""
    h, w = image_bgr.shape[:2]
    scale = min(IMG_SIZE / h, IMG_SIZE / w)
    new_w, new_h = round(w * scale), round(h * scale)
    pad_w = (IMG_SIZE - new_w) % 32 / 2    # split the padding between
    pad_h = (IMG_SIZE - new_h) % 32 / 2    # both sides, like Ultralytics
    if (new_w, new_h) != (w, h):
        image_bgr = cv2.resize(image_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    top, bottom = round(pad_h - 0.1), round(pad_h + 0.1)
    left, right = round(pad_w - 0.1), round(pad_w + 0.1)
    padded = cv2.copyMakeBorder(image_bgr, top, bottom, left, right,
                                cv2.BORDER_CONSTANT, value=(114, 114, 114))
    # BGR -> RGB, 0-255 -> 0-1, and (height, width, color) -> (1, color, h, w)
    blob = padded[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    return np.ascontiguousarray(blob), scale, left, top


def _detect_onnx(image_bgr):
    """Returns a list of (box, class_index, confidence), like model.predict."""
    session, prompts, keys = _load_onnx()
    blob, scale, left, top = _letterbox(image_bgr)
    # Output: one column per guess. Rows 0-3 are the box (center x, center y,
    # width, height), then one score per prompt, then 32 numbers for the
    # segmentation mask, which we don't use.
    out = session.run(["output0"], {"images": blob})[0][0]
    n_classes = len(prompts)
    boxes_cxcywh = out[:4].T
    scores = out[4:4 + n_classes].T              # (guesses, prompts)
    class_index = scores.argmax(axis=1)
    confidence = scores.max(axis=1)
    keep = confidence > MIN_CONFIDENCE
    boxes_cxcywh, class_index, confidence = boxes_cxcywh[keep], class_index[keep], confidence[keep]
    if len(confidence) == 0:
        return []

    # Center/size -> corners, then undo the padding and scaling.
    cx, cy, bw, bh = boxes_cxcywh.T
    corners = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
    corners -= [left, top, left, top]
    corners /= scale
    h, w = image_bgr.shape[:2]
    corners[:, [0, 2]] = corners[:, [0, 2]].clip(0, w)
    corners[:, [1, 3]] = corners[:, [1, 3]].clip(0, h)

    # Non-maximum suppression, "agnostic" (ignores the class): when boxes
    # overlap a lot, keep only the most confident one. OpenCV wants x, y, w, h.
    xywh = np.column_stack([corners[:, :2], corners[:, 2:] - corners[:, :2]])
    picked = cv2.dnn.NMSBoxes(xywh.tolist(), confidence.tolist(), MIN_CONFIDENCE, NMS_IOU)
    picked = np.array(picked).flatten()[:300]
    return [(corners[i].tolist(), int(class_index[i]), float(confidence[i])) for i in picked]


def _detect_ultralytics(image_bgr):
    """Returns a list of (box, class_index, confidence) using PyTorch."""
    model, _ = _load_model()
    results = model.predict(
        image_bgr,
        conf=MIN_CONFIDENCE,
        iou=NMS_IOU,
        # agnostic_nms: if "bookshelf" and "bookcase" both fire on the same
        # object, keep only the more confident box instead of both.
        agnostic_nms=True,
        verbose=False,
    )[0]
    return list(zip(results.boxes.xyxy.tolist(),
                    [int(c) for c in results.boxes.cls.tolist()],
                    results.boxes.conf.tolist()))


def detect(image_bgr: np.ndarray):
    """Run detection on an OpenCV image (BGR color order).

    Returns a list of dicts, one per object:
        {"key": "bookshelf", "prompt": "bookcase", "confidence": 0.61,
         "box": [x1, y1, x2, y2]}      # pixel corners, top-left origin
    """
    prompts, keys = all_prompts()
    raw = _detect_onnx(image_bgr) if use_onnx() else _detect_ultralytics(image_bgr)

    detections = []
    for box, class_index, conf in raw:
        key = keys[class_index]
        if key is None:
            continue  # a distractor ("chandelier", "stove"...): not a hazard
        if conf < CATALOG[key].get("min_confidence", MIN_CONFIDENCE):
            continue  # this kind of object needs a more confident detection
        detections.append({
            "key": key,
            "prompt": prompts[class_index],
            "confidence": round(float(conf), 3),
            "box": [round(v, 1) for v in box],
        })
    return detections
