"""
Robot photo processing for MatchBox.

Photos are uploaded from a phone/tablet through the web server (see ``web_photos/``).
Each upload is stored untouched, then a background worker:

1. fixes orientation (EXIF) and bounds the working size,
2. removes the background with a segmentation model (BiRefNet by default, U²-Net as the
   low-resource option) run directly through ``onnxruntime`` - no ``rembg`` dependency,
   so the standalone builds stay small (see experiments/background_removal for the comparison),
3. removes people (team members behind the robot, hands on it): a person detector (YOLOX-S)
   finds them and a person segmentation model (U²-Net human) outlines them,
4. keeps only the robot: blobs separate from it (controllers, driver hubs, table legs) go,
5. runs the model again on a crop around the robot, for sharper detail, limited to near the
   first result so the closer look can't bring back what was removed,
6. crops to the robot and fits it onto a fixed-size transparent canvas, so every
   processed photo has identical dimensions.

The salient-object models keep anything that stands out, not just the robot; steps 3-5 come
from testing on real event photos, where 17 of 24 cut-outs had people, controllers, driver
hubs or chairs in them (experiments/background_removal, round 3).

Processed photos are named after the team number (``processed/<team>.png``), ready for overlays.
With the "two photos per team" option, each team also gets ``<team>-red.png`` and
``<team>-blue.png``: the robot with its red and with its blue alliance signs.

Pillow, numpy and onnxruntime are imported lazily.  If they (or the model) are
unavailable the photo is still resized onto the canvas, just without the cut-out,
and the result is flagged so the operator can reprocess it later.  Without the two
people models, cut-outs still happen, just without step 3.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import queue
import re
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, cast

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt
    from PIL import Image
    from matchbox import MatchBoxConfig

logger = logging.getLogger("matchbox")

TEAM_RE = re.compile(r"^[0-9]{1,6}$")
SIGN_COLORS: tuple[str, ...] = ("red", "blue")  # alliance sign colours for the two-photo option
# A photo's key is its file stem: "<team>" or "<team>-red" / "<team>-blue"
PHOTO_KEY_RE = re.compile(r"^([0-9]{1,6})(?:-(red|blue))?$")
_ORIGINAL_RE = re.compile(r"^([0-9]{1,6})(?:-(red|blue))?_")
ALLOWED_FORMATS: dict[str, str] = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 100_000_000
WORK_MAX_EDGE = 3000  # longest edge of the working copy handed to the model
CANVAS_MARGIN = 0.04  # fraction of the canvas left empty around the robot
THUMB_WIDTH = 320
MODEL_RETRY_SECONDS = 300.0  # don't hammer a failing download on every upload
IDLE_UNLOAD_SECONDS = 600.0  # release the model's memory after this long without photos
MIN_CANVAS = 200
MAX_CANVAS = 4000

# Clean-up of the cut-out (tuned on real event photos, experiments/background_removal round 3)
PERSON_MIN_SCORE = 0.3  # detector confidence (objectness x P(person)) to count as a person
PERSON_BOX_GROW = 0.05  # people are only removed inside their detection box, grown by this much
PERSON_MIN_OVERLAP = 0.03  # ...and only if the cut-out covers at least this share of the box
PERSON_SOLID = (0.3, 0.7)  # person segmentation scores ramp from "keep" to "remove" over this range
ZOOM_PAD = 0.08  # margin around the robot for the closer second look (share of its longest side)
ZOOM_MAX_AREA = 0.9  # skip the second look when the robot plus margin already fills the photo
NEAR_SHARE = 0.01  # the second look may only add pixels this close to the first (share of the diagonal)
MAIN_MIN_SHARE = 0.25  # a separate blob stays only if it is this big compared to the robot...
MAIN_MAX_GAP = 0.01  # ...and this close to it (share of the diagonal)

PHOTO_DIRNAME = "robot_photos"


IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


@dataclass(frozen=True)
class ModelSpec:
    label: str
    filename: str
    url: str
    sha256: str
    size: int
    input_size: int  # the ONNX exports have a fixed square input
    sigmoid: bool = False  # BiRefNet outputs logits, U²-Net probabilities
    mean: tuple[float, float, float] = IMAGENET_MEAN
    std: tuple[float, float, float] = IMAGENET_STD


_REMBG_RELEASE = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/"
_BIREFNET_RELEASE = "https://github.com/ZhengPeng7/BiRefNet/releases/download/v1/"

# Files keep their upstream names, so a machine that already ran rembg reuses its ~/.u2net cache.
MODEL_SPECS: dict[str, ModelSpec] = {
    # Best on real robot photos: open frames, crisp edges. ~3.3 GB RAM and ~7 s per photo on 2 threads.
    "birefnet-512": ModelSpec(
        label="BiRefNet 512 px (best quality, 941 MB download)",
        filename="BiRefNet-general-resolution_512x512-fp16-epoch_216.onnx",
        url=_BIREFNET_RELEASE + "BiRefNet-general-resolution_512x512-fp16-epoch_216.onnx",
        sha256="18b64a270d3abe7d36e665500c3f24136bcaf7616771b4cb21c6e8c57fec7237",
        size=940_526_436,
        input_size=512,
        sigmoid=True,
    ),
    # Low-resource option: ~1 GB RAM and under a second per photo, but fills in open robot frames.
    "u2net": ModelSpec(
        label="U²-Net (fast, low memory, 176 MB download)",
        filename="u2net.onnx",
        url=_REMBG_RELEASE + "u2net.onnx",
        sha256="8d10d2f3bb75ae3b6d527c77944fc5e7dcd94b29809d47a739a7a728a912b491",
        size=175_997_641,
        input_size=320,
    ),
    # Kept so existing settings keep working; not offered in the UI (lowest quality).
    "u2netp": ModelSpec(
        label="U²-Net-P (tiny, lowest quality)",
        filename="u2netp.onnx",
        url=_REMBG_RELEASE + "u2netp.onnx",
        sha256="309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8",
        size=4_574_861,
        input_size=320,
    ),
}
DEFAULT_MODEL = "birefnet-512"

# Helpers for removing people, used with either model.  Both are Apache-2.0.
HELPER_SPECS: dict[str, ModelSpec] = {
    # COCO object detector; only its "person" class is used.  ~0.2 s per photo.
    "yolox-s": ModelSpec(
        label="YOLOX-S person detector (36 MB download)",
        filename="yolox_s.onnx",
        url="https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx",
        sha256="c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
        size=35_858_002,
        input_size=640,
    ),
    # Segments people only, so it outlines a person behind a robot without taking the robot.  ~0.6 s.
    "u2net-human": ModelSpec(
        label="U²-Net human segmentation (176 MB download)",
        filename="u2net_human_seg.onnx",
        url=_REMBG_RELEASE + "u2net_human_seg.onnx",
        sha256="01eb6a29a5c4d8edb30b56adad9bb3a2a0535338e480724a213e0acfd2d1c73c",
        size=175_997_641,
        input_size=320,
    ),
}
PEOPLE_MODELS: tuple[str, ...] = ("yolox-s", "u2net-human")


class PhotoRejected(ValueError):
    """The upload cannot be accepted (bad team number, not an image, too big...)."""


class BackgroundRemovalUnavailable(RuntimeError):
    """Background removal cannot run right now (missing libraries, no model, offline...)."""


def normalize_team(raw: str) -> str:
    """Validate a team number and strip leading zeros."""
    raw = raw.strip()
    if not TEAM_RE.match(raw) or int(raw) == 0:
        raise PhotoRejected("Team number must be 1-6 digits")
    return str(int(raw))


def normalize_color(raw: str) -> str:
    """'' (single photo), 'red' or 'blue'."""
    color = raw.strip().lower()
    if color and color not in SIGN_COLORS:
        raise PhotoRejected("Sign colour must be red or blue")
    return color


def photo_key(team: str, color: str) -> str:
    """File stem for a team's photo: ``10298`` or ``10298-red``."""
    return f"{team}-{color}" if color else team


def describe(team: str, color: str) -> str:
    return f"team {team}" + (f" ({color} signs)" if color else "")


def get_model_dir() -> Path:
    override = os.environ.get("U2NET_HOME")
    return Path(override) if override else Path.home() / ".u2net"


def check_dependencies() -> str | None:
    """Return None if everything needed for image processing is importable, else why not."""
    missing: list[str] = []
    for module, package in (("PIL", "Pillow"), ("numpy", "numpy"), ("onnxruntime", "onnxruntime")):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    if missing:
        return f"Missing Python packages: {', '.join(missing)} (pip install -r requirements.txt)"
    return None


# --------------------------------------------------------------------------- image helpers


def load_working_image(source: Path | bytes) -> Image.Image:
    """Open a photo, apply EXIF rotation, flatten transparency and bound its size."""
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(source) if isinstance(source, bytes) else source)
    if img.width * img.height > MAX_PIXELS:
        raise PhotoRejected("Image is too large")
    if img.format == "JPEG":
        # Lets the JPEG decoder skip work: decode at reduced scale when the photo is huge.
        _ = img.draft("RGB", (WORK_MAX_EDGE, WORK_MAX_EDGE))
    _ = img.load()
    img = ImageOps.exif_transpose(img) or img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        img = flat
    else:
        img = img.convert("RGB")
    if max(img.size) > WORK_MAX_EDGE:
        img.thumbnail((WORK_MAX_EDGE, WORK_MAX_EDGE), Image.Resampling.LANCZOS)
    return img


def fit_to_canvas(cutout: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Crop to the visible subject and centre it, scaled to fit, on a transparent canvas."""
    from PIL import Image

    canvas_w, canvas_h = size
    rgba = cutout.convert("RGBA")
    visible = [255 if a > 10 else 0 for a in range(256)]  # alpha lookup table: ignore faint specks
    bbox = rgba.getchannel("A").point(visible).getbbox()
    subject = rgba.crop(bbox) if bbox else rgba

    avail_w = max(1, round(canvas_w * (1 - 2 * CANVAS_MARGIN)))
    avail_h = max(1, round(canvas_h * (1 - 2 * CANVAS_MARGIN)))
    scale = min(avail_w / subject.width, avail_h / subject.height)
    new_w = max(1, round(subject.width * scale))
    new_h = max(1, round(subject.height * scale))
    # Pillow resizes RGBA with premultiplied alpha, so edges don't pick up dark fringes.
    subject = subject.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    canvas.paste(subject, ((canvas_w - new_w) // 2, (canvas_h - new_h) // 2))  # no mask: copy RGBA verbatim
    return canvas


def grow_mask(solid: npt.NDArray[np.bool_], radius: int) -> npt.NDArray[np.bool_]:
    """Dilate a boolean mask by ``radius`` pixels (square neighbourhood, separable running max)."""
    out = solid.copy()
    for axis in (0, 1):
        src = out.copy()
        for k in range(1, radius + 1):
            if axis == 0:
                out[k:] |= src[:-k]
                out[:-k] |= src[k:]
            else:
                out[:, k:] |= src[:, :-k]
                out[:, :-k] |= src[:, k:]
    return out


def keep_main_subject(mask: Image.Image, min_share: float = MAIN_MIN_SHARE, max_gap: float = MAIN_MAX_GAP) -> Image.Image:
    """Keep the robot (the largest blob) and drop everything separate from it.

    On real event photos every separate blob was something else: a controller or driver hub
    on the table, a table leg, a cable, a ball.  They would also widen the crop and shrink the
    robot on the canvas.  A separate blob survives only if it is at least ``min_share`` of the
    robot's area and within ``max_gap`` (share of the image diagonal) of it, i.e. a big piece
    of the robot that came out disconnected.  No OpenCV: connected components are found from
    per-row runs of a downscaled copy of the mask.
    """
    import numpy as np
    from PIL import Image, ImageFilter

    small = mask.copy()
    small.thumbnail((1024, 1024), Image.Resampling.BILINEAR)
    w, h = small.size
    solid = np.asarray(small, dtype=np.uint8) > 127

    # 1. Runs of foreground pixels per row, as parallel lists: row, start, end (exclusive)
    padded = np.zeros((h, w + 2), dtype=np.int8)
    padded[:, 1:-1] = solid
    edges = cast("npt.NDArray[np.int8]", np.diff(padded, axis=1))
    rises, falls = np.nonzero(np.equal(edges, 1)), np.nonzero(np.equal(edges, -1))
    run_row: list[int] = rises[0].tolist()
    run_start: list[int] = rises[1].tolist()
    run_end: list[int] = falls[1].tolist()
    count = len(run_start)
    if count == 0 or count > 200_000:  # nothing there, or pathological speckle not worth cleaning
        return mask

    first_in_row = [count] * (h + 1)  # index of each row's first run (runs are sorted by row)
    for i in range(count - 1, -1, -1):
        first_in_row[run_row[i]] = i
    for r in range(h - 1, -1, -1):
        first_in_row[r] = min(first_in_row[r], first_in_row[r + 1])

    # 2. Union-find: runs in neighbouring rows that touch (diagonals included) are one blob
    parent = list(range(count))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for r in range(1, h):
        i, a_end = first_in_row[r - 1], first_in_row[r]
        j, b_end = first_in_row[r], first_in_row[r + 1]
        while i < a_end and j < b_end:
            if run_start[i] <= run_end[j] and run_start[j] <= run_end[i]:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
            if run_end[i] < run_end[j]:
                i += 1
            else:
                j += 1

    # 3. Area per blob
    area: dict[int, int] = {}
    for i in range(count):
        root = find(i)
        area[root] = area.get(root, 0) + run_end[i] - run_start[i]
    if len(area) <= 1:
        return mask
    main = max(area, key=lambda k: area[k])
    keep = {main}
    big = {root for root in area if root != main and area[root] >= min_share * area[main]}
    if big:
        # Blobs within max_gap of the main blob: paint it, grow it, test each big blob's runs against that
        main_img = np.zeros((h, w), dtype=np.bool_)
        for i in range(count):
            if find(i) == main:
                main_img[run_row[i], run_start[i]:run_end[i]] = True
        near = grow_mask(main_img, max(1, round(max_gap * math.hypot(w, h))))
        for i in range(count):
            root = find(i)
            if root in big and root not in keep and bool(near[run_row[i], run_start[i]:run_end[i]].any()):
                keep.add(root)
    if len(keep) == len(area):
        return mask

    # 4. Paint kept runs, grow slightly so each blob keeps its soft edge, then scale back up
    kept = np.zeros((h, w), dtype=np.uint8)
    for i in range(count):
        if find(i) in keep:
            kept[run_row[i], run_start[i]:run_end[i]] = 255
    grow = max(3, round(min(h, w) * 0.01)) | 1
    keep_img = Image.fromarray(kept).filter(ImageFilter.MaxFilter(grow)).resize(mask.size, Image.Resampling.NEAREST)
    cleaned = np.minimum(np.asarray(mask, dtype=np.uint8), np.asarray(keep_img, dtype=np.uint8))
    return Image.fromarray(cleaned)


def solid_share(mask: Image.Image) -> float:
    """Share of the mask that is mostly opaque."""
    histogram = mask.histogram()
    return sum(histogram[128:]) / max(1, mask.width * mask.height)


def zoom_box(mask: Image.Image) -> tuple[int, int, int, int] | None:
    """Region for a closer second look at the robot: its bounding box plus a margin.

    None when there is nothing there, or when the robot already fills the photo (the
    model would see the same picture again)."""
    bbox = mask.point([255 if v > 127 else 0 for v in range(256)]).getbbox()
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    pad = ZOOM_PAD * max(x1 - x0, y1 - y0)
    left, top = max(0, int(x0 - pad)), max(0, int(y0 - pad))
    right, bottom = min(mask.width, int(x1 + pad)), min(mask.height, int(y1 + pad))
    if (right - left) * (bottom - top) > ZOOM_MAX_AREA * mask.width * mask.height:
        return None
    return left, top, right, bottom


def limit_to_near(mask: Image.Image, reference: Image.Image, share: float = NEAR_SHARE) -> Image.Image:
    """Zero ``mask`` wherever it is further than ``share`` of the diagonal from ``reference``'s subject."""
    import numpy as np
    from PIL import Image

    small = reference.copy()
    small.thumbnail((1024, 1024), Image.Resampling.BILINEAR)
    solid = np.asarray(small, dtype=np.uint8) > 127
    near = grow_mask(solid, max(1, round(share * math.hypot(small.width, small.height))))
    near_img = Image.fromarray(near.astype(np.uint8) * 255).resize(mask.size, Image.Resampling.NEAREST)
    return Image.fromarray(np.minimum(np.asarray(mask, dtype=np.uint8), np.asarray(near_img, dtype=np.uint8)))


def remove_people(mask: Image.Image, people: npt.NDArray[np.float32]) -> Image.Image:
    """Fade the mask out where ``people`` (0..1, same size) says there is a person."""
    import numpy as np
    from PIL import Image

    kept = np.asarray(mask, dtype=np.float32) * (1.0 - people)
    return Image.fromarray(np.clip(kept + 0.5, 0, 255).astype(np.uint8))


def _non_max_suppression(
    boxes: list[tuple[float, float, float, float]], scores: list[float], max_overlap: float = 0.45
) -> list[tuple[float, float, float, float]]:
    """Best-scoring boxes first, dropping any that overlap a kept box by more than ``max_overlap`` IoU."""

    def area(b: tuple[float, float, float, float]) -> float:
        return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])

    kept: list[tuple[float, float, float, float]] = []
    for _score, box in sorted(zip(scores, boxes), key=lambda pair: -pair[0]):
        for other in kept:
            inter = max(0.0, min(box[2], other[2]) - max(box[0], other[0])) * max(0.0, min(box[3], other[3]) - max(box[1], other[1]))
            if inter / (area(box) + area(other) - inter + 1e-9) > max_overlap:
                break
        else:
            kept.append(box)
    return kept


def _save_png_atomic(img: Image.Image, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".tmp")
    img.save(tmp, format="PNG")
    os.replace(tmp, dest)


# --------------------------------------------------------------------------- background removal


class BackgroundRemover:
    """Salient-object segmentation (BiRefNet / U²-Net) and people removal through onnxruntime,
    with lazy model download.  ``model`` arguments name a MODEL_SPECS or HELPER_SPECS entry."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._sessions: dict[str, object] = {}
        self._failures: dict[str, tuple[float, str]] = {}

    def model_path(self, model: str) -> Path:
        return get_model_dir() / self._spec(model).filename

    def model_ready(self, model: str) -> bool:
        spec = self._spec(model)
        path = self.model_path(model)
        return path.is_file() and path.stat().st_size == spec.size

    def last_error(self, model: str) -> str | None:
        failure = self._failures.get(model)
        if failure and time.time() - failure[0] < MODEL_RETRY_SECONDS:
            return failure[1]
        return None

    def people_ready(self) -> bool:
        return all(self.model_ready(name) for name in PEOPLE_MODELS)

    def people_error(self) -> str | None:
        """Why people can't be removed right now (a recent download or load failure), if so."""
        for name in PEOPLE_MODELS:
            error = self.last_error(name)
            if error:
                return error
        return None

    @staticmethod
    def _name(model: str) -> str:
        return model if model in MODEL_SPECS or model in HELPER_SPECS else DEFAULT_MODEL

    @classmethod
    def _spec(cls, model: str) -> ModelSpec:
        name = cls._name(model)
        return MODEL_SPECS.get(name) or HELPER_SPECS[name]

    def unload(self) -> None:
        """Release loaded models (they are reloaded on the next photo)."""
        with self._lock:
            if self._sessions:
                self._sessions.clear()
                logger.info("📷 Released the robot photo models after a quiet period")

    def warm_up(self, model: str, allow_download: bool) -> None:
        """Load the model and the people models so the first photo isn't slow.  Never raises."""
        for name in (model, *PEOPLE_MODELS):
            try:
                if allow_download or self.model_ready(name):
                    _ = self._get_session(name, allow_download=allow_download)
            except BackgroundRemovalUnavailable as e:
                what = "background removal" if name == model else "removing people from photos"
                logger.warning(f"📷 Robot photo {what} unavailable: {e}")

    def _get_session(self, model: str, allow_download: bool = True) -> object:
        with self._lock:
            model = self._name(model)
            session = self._sessions.get(model)
            if session is not None:
                return session

            failure = self._failures.get(model)
            if failure and time.time() - failure[0] < MODEL_RETRY_SECONDS:
                raise BackgroundRemovalUnavailable(failure[1])

            try:
                session = self._load_session(model, allow_download)
            except BackgroundRemovalUnavailable as e:
                if allow_download:
                    self._failures[model] = (time.time(), str(e))
                raise
            _ = self._failures.pop(model, None)
            self._sessions[model] = session
            return session

    def _load_session(self, model: str, allow_download: bool) -> object:
        problem = check_dependencies()
        if problem:
            raise BackgroundRemovalUnavailable(problem)
        import onnxruntime as ort  # pyright: ignore[reportMissingTypeStubs]

        spec = self._spec(model)
        path = self.model_path(model)
        if not self.model_ready(model):
            if not allow_download:
                raise BackgroundRemovalUnavailable("Model not downloaded yet")
            self._download(spec, path)

        options = ort.SessionOptions()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        # OBS is usually encoding on this same machine: keep inference from taking every core,
        # and skip onnxruntime's memory arena (BiRefNet's peak RAM roughly halves: ~3.3 GB vs 4.5+ GB).
        options.intra_op_num_threads = 2
        options.enable_cpu_mem_arena = False
        try:
            session = ort.InferenceSession(
                str(path), sess_options=options, providers=["CPUExecutionProvider"]  # pyright: ignore[reportUnknownArgumentType]
            )
        except Exception as e:
            # A corrupt file would otherwise fail forever; drop it so the next try re-downloads.
            try:
                path.unlink()
            except OSError:
                pass
            raise BackgroundRemovalUnavailable(f"Could not load model {spec.filename}: {e}") from e
        logger.info(f"📷 Loaded robot photo model: {path}")
        return session

    @staticmethod
    def _download(spec: ModelSpec, dest: Path) -> None:
        logger.info(f"📷 Downloading robot photo model {spec.filename} ({spec.size // (1024 * 1024)} MB)...")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".partial")
        digest = hashlib.sha256()
        try:
            request = urllib.request.Request(spec.url, headers={"User-Agent": "MatchBox"})
            with urllib.request.urlopen(request, timeout=30) as response, open(tmp, "wb") as out:  # pyright: ignore[reportAny]
                received = 0
                next_report = 25
                while True:
                    chunk = cast(bytes, response.read(1024 * 1024))  # pyright: ignore[reportAny]
                    if not chunk:
                        break
                    _ = out.write(chunk)
                    _ = digest.update(chunk)
                    received += len(chunk)
                    percent = received * 100 // spec.size
                    if percent >= next_report:
                        logger.info(f"📷 Model download {min(percent, 100)}%")
                        next_report += 25
            if digest.hexdigest() != spec.sha256:
                raise BackgroundRemovalUnavailable(f"Downloaded {spec.filename} failed its checksum")
            os.replace(tmp, dest)
            logger.info(f"📷 Model saved to {dest}")
        except BackgroundRemovalUnavailable:
            raise
        except Exception as e:
            raise BackgroundRemovalUnavailable(
                f"Could not download {spec.filename} ({e}). Connect to the internet once, "
                + f"or place the file in {dest.parent}"
            ) from e
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def predict(self, img: Image.Image, model: str) -> Image.Image:
        """Return an 8-bit mask (255 = robot) the same size as ``img``."""
        session = self._get_session(model)  # raises BackgroundRemovalUnavailable (e.g. missing packages) first
        mask = self._segment(session, self._spec(model), img)
        # Stretch the middle of the range so faint haze disappears and solid areas are fully opaque.
        lut = [min(255, max(0, round((v - 24) * 255 / (255 - 48)))) for v in range(256)]
        return mask.point(lut)

    @staticmethod
    def _run(session: object, tensor: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
        """Run a single-input model and return its first output."""
        import numpy as np

        run = cast("Callable[..., list[object]]", getattr(session, "run"))
        input_name = cast(str, getattr(getattr(session, "get_inputs")()[0], "name"))  # pyright: ignore[reportAny]
        return np.asarray(run(None, {input_name: tensor})[0], dtype=np.float32)

    @classmethod
    def _segment(cls, session: object, spec: ModelSpec, img: Image.Image) -> Image.Image:
        """Run a segmentation model (fixed square input, one-channel map out) at ``img``'s size, 0-255."""
        import numpy as np
        from PIL import Image

        size = (spec.input_size, spec.input_size)
        small = img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
        arr = np.asarray(small, dtype=np.float32)
        arr = arr / max(float(arr.max()), 1e-6)
        arr = (arr - np.array(spec.mean, dtype=np.float32)) / np.array(spec.std, dtype=np.float32)
        tensor = np.ascontiguousarray(arr.transpose(2, 0, 1)[None, ...], dtype=np.float32)

        pred = cast("npt.NDArray[np.float32]", cls._run(session, tensor)[0, 0])
        if spec.sigmoid:
            pred = 1.0 / (1.0 + np.exp(-pred))
        low, high = float(pred.min()), float(pred.max())
        pred = (pred - low) / max(high - low, 1e-8)
        scaled = (pred * 255.0).astype(np.uint8)
        return Image.fromarray(scaled).resize(img.size, Image.Resampling.LANCZOS)

    def people_mask(self, img: Image.Image, cut: Image.Image) -> npt.NDArray[np.float32] | None:
        """How much each pixel of ``img`` is a person (0..1), where people overlap the cut-out.

        Returns None when nobody does.  People are outlined by a person segmentation model
        but only inside (slightly grown) person detections that overlap ``cut``, so a part of
        a robot that looks a little like a person elsewhere in the photo is never removed.
        Raises BackgroundRemovalUnavailable if the people models can't be loaded."""
        import numpy as np

        width, height = img.size
        solid = np.asarray(cut, dtype=np.uint8) > 127
        region = np.zeros((height, width), dtype=np.bool_)
        for x0, y0, x1, y1 in self._person_boxes(img):
            grow_x, grow_y = (x1 - x0) * PERSON_BOX_GROW, (y1 - y0) * PERSON_BOX_GROW
            left, top = max(0, int(x0 - grow_x)), max(0, int(y0 - grow_y))
            right, bottom = min(width, int(x1 + grow_x)), min(height, int(y1 + grow_y))
            if right > left and bottom > top and float(solid[top:bottom, left:right].mean()) > PERSON_MIN_OVERLAP:
                region[top:bottom, left:right] = True
        if not region.any():
            return None

        name = "u2net-human"
        person = np.asarray(self._segment(self._get_session(name), self._spec(name), img), dtype=np.float32) / 255.0
        low, high = PERSON_SOLID
        person = np.clip((person - low) / (high - low), 0.0, 1.0)
        return cast("npt.NDArray[np.float32]", person * region)

    def _person_boxes(self, img: Image.Image) -> list[tuple[float, float, float, float]]:
        """People in the photo as (x0, y0, x1, y1) boxes, from the YOLOX-S detector."""
        import numpy as np
        from PIL import Image

        name = "yolox-s"
        session = self._get_session(name)
        size = self._spec(name).input_size
        width, height = img.size
        scale = min(size / width, size / height)
        resized = img.convert("RGB").resize(
            (max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.BILINEAR)
        canvas = np.full((size, size, 3), 114.0, dtype=np.float32)  # YOLOX pads with grey 114
        pixels = np.asarray(resized, dtype=np.float32)[:, :, ::-1]  # trained on BGR images, 0-255
        canvas[: pixels.shape[0], : pixels.shape[1]] = pixels
        out = cast("npt.NDArray[np.float32]", self._run(session, np.ascontiguousarray(canvas.transpose(2, 0, 1)[None, ...]))[0])

        # Each row: (dx, dy, log w, log h, objectness, 80 class scores) for one cell of the
        # 8, 16 and 32 px grids, in that order.  "person" is COCO class 0.
        cells: list[npt.NDArray[np.float32]] = []
        strides: list[npt.NDArray[np.float32]] = []
        for stride in (8, 16, 32):
            n = size // stride
            ys, xs = np.meshgrid(np.arange(n, dtype=np.float32), np.arange(n, dtype=np.float32), indexing="ij")
            cells.append(np.stack((xs.ravel(), ys.ravel()), axis=1))
            strides.append(np.full((n * n, 1), float(stride), dtype=np.float32))
        grid, step = np.concatenate(cells), np.concatenate(strides)
        score = cast("npt.NDArray[np.float32]", out[:, 4] * out[:, 5])
        keep = score > PERSON_MIN_SCORE
        centre = cast("npt.NDArray[np.float32]", (out[keep, :2] + grid[keep]) * step[keep])
        half = cast("npt.NDArray[np.float32]", np.exp(out[keep, 2:4]) * step[keep] / 2.0)
        corners = cast("list[list[float]]", (np.concatenate((centre - half, centre + half), axis=1) / scale).tolist())
        boxes = [(c[0], c[1], c[2], c[3]) for c in corners]
        return _non_max_suppression(boxes, cast("list[float]", score[keep].tolist()))


# --------------------------------------------------------------------------- job handling


@dataclass
class PhotoJob:
    team: str
    original: Path
    color: str = ""  # '' for the single photo, or the alliance sign colour ('red' / 'blue')
    state: str = "queued"  # queued | processing | done | error
    message: str = ""
    bg_removed: bool = False
    updated: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return photo_key(self.team, self.color)

    def to_dict(self) -> dict[str, object]:
        return {
            "team": self.team,
            "color": self.color,
            "key": self.key,
            "state": self.state,
            "message": self.message,
            "bg_removed": self.bg_removed,
            "updated": self.updated,
        }


class RobotPhotoProcessor:
    """Stores uploads and processes them one at a time on a background thread."""

    def __init__(self, base_dir: Callable[[], Path], config: MatchBoxConfig) -> None:
        self._base_dir: Callable[[], Path] = base_dir
        self._config: MatchBoxConfig = config
        self._remover: BackgroundRemover = BackgroundRemover()
        self._people_warned: float = 0.0  # when the last "people models unavailable" warning was logged
        self._queue: queue.Queue[PhotoJob | None] = queue.Queue()
        self._jobs: dict[str, PhotoJob] = {}
        self._jobs_lock: threading.Lock = threading.Lock()
        self._worker: threading.Thread | None = None

    # ---- paths

    @property
    def photo_dir(self) -> Path:
        return self._base_dir() / PHOTO_DIRNAME

    def _subdir(self, name: str) -> Path:
        path = self.photo_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def image_path(self, kind: str, key: str) -> Path | None:
        """Path of a servable image ('processed' or 'thumbs'), or None.  ``key`` ("10298", "10298-red") is validated."""
        if kind not in ("processed", "thumbs") or not PHOTO_KEY_RE.match(key):
            return None
        path = self.photo_dir / kind / f"{key}.png"
        return path if path.is_file() else None

    # ---- settings

    def _canvas_size(self) -> tuple[int, int]:
        def clamp(value: object, default: int) -> int:
            try:
                return max(MIN_CANVAS, min(MAX_CANVAS, int(cast(int, value))))
            except (TypeError, ValueError):
                return default

        return clamp(self._config.robot_photo_width, 1200), clamp(self._config.robot_photo_height, 900)

    def _model(self) -> str:
        model = self._config.robot_photo_model
        return model if model in MODEL_SPECS else DEFAULT_MODEL

    def capabilities(self) -> dict[str, object]:
        model = self._model()
        width, height = self._canvas_size()
        dependency_error = check_dependencies()
        return {
            "width": width,
            "height": height,
            "model": model,
            "model_label": MODEL_SPECS[model].label,
            "dependencies_ok": dependency_error is None,
            "model_ready": dependency_error is None and self._remover.model_ready(model),
            # Why cut-outs aren't happening (shown to photographers), if they aren't
            "problem": dependency_error or self._remover.last_error(model),
            # People removal: both helper models downloaded / why they can't be used right now
            "people_removal_ready": dependency_error is None and self._remover.people_ready(),
            "people_problem": None if dependency_error else self._remover.people_error(),
            "people_download_mb": round(sum(HELPER_SPECS[n].size for n in PEOPLE_MODELS) / 1_000_000),
        }

    def download_model(self) -> None:
        """Download/load the configured model and the people models now (blocking)."""
        self._remover.warm_up(self._model(), allow_download=True)

    def start_warmup(self) -> None:
        """Load already-downloaded models in the background.  Never downloads."""
        model = self._model()
        _ = threading.Thread(target=self._remover.warm_up, args=(model, False), daemon=True).start()

    # ---- submitting work

    def submit(self, team_raw: str, data: bytes, color_raw: str = "") -> PhotoJob:
        """Validate and store an upload, then queue it for processing.

        ``color_raw`` is '' for a team's single photo, or 'red' / 'blue' for the photo with
        that alliance's signs."""
        from PIL import Image

        team = normalize_team(team_raw)
        color = normalize_color(color_raw)
        key = photo_key(team, color)
        if not data:
            raise PhotoRejected("Empty upload")
        if len(data) > MAX_UPLOAD_BYTES:
            raise PhotoRejected("Photo is too large")

        try:
            probe = Image.open(io.BytesIO(data))
            image_format = probe.format or ""
            if probe.width * probe.height > MAX_PIXELS:
                raise PhotoRejected("Photo has too many pixels")
            probe.verify()
        except PhotoRejected:
            raise
        except Exception:
            raise PhotoRejected("That file is not a valid photo") from None
        if image_format not in ALLOWED_FORMATS:
            raise PhotoRejected("Photo must be a JPEG, PNG or WebP image")

        originals = self._subdir("originals")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        original = originals / f"{key}_{stamp}.{ALLOWED_FORMATS[image_format]}"
        counter = 1
        while original.exists():
            original = originals / f"{key}_{stamp}-{counter}.{ALLOWED_FORMATS[image_format]}"
            counter += 1
        tmp = original.with_name(original.name + ".tmp")
        _ = tmp.write_bytes(data)
        os.replace(tmp, original)

        logger.info(f"📷 Robot photo received for {describe(team, color)} ({len(data) // 1024} KB)")
        return self._enqueue(team, color, original)

    def _enqueue(self, team: str, color: str, original: Path) -> PhotoJob:
        job = PhotoJob(team=team, original=original, color=color)
        with self._jobs_lock:
            self._jobs[job.key] = job
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="robot-photos", daemon=True)
                self._worker.start()
        self._queue.put(job)
        return job

    def reprocess_all(self) -> int:
        """Re-run each photo's most recent original (after changing size/model settings)."""
        latest: dict[tuple[str, str], Path] = {}
        originals = self.photo_dir / "originals"
        if originals.is_dir():
            for path in sorted(originals.iterdir()):
                match = _ORIGINAL_RE.match(path.name)
                if match and path.suffix.lower().lstrip(".") in ALLOWED_FORMATS.values():
                    latest[(match.group(1), match.group(2) or "")] = path  # sorted by name == by timestamp
        for (team, color), path in latest.items():
            _ = self._enqueue(team, color, path)
        return len(latest)

    def get_job(self, key: str) -> PhotoJob | None:
        with self._jobs_lock:
            return self._jobs.get(key)

    def status(self, team: str, color: str = "") -> dict[str, object] | None:
        """Processing state for one photo: the live job if there is one, else what is on disk."""
        key = photo_key(team, color)
        job = self.get_job(key)
        if job is not None:
            return job.to_dict()
        path = self.image_path("processed", key)
        if path is None:
            return None
        return {"team": team, "color": color, "key": key, "state": "done", "updated": path.stat().st_mtime}

    def stop(self) -> None:
        # Only signal a running worker; a stale sentinel would make a later worker exit immediately.
        if self._worker is not None and self._worker.is_alive():
            self._queue.put(None)

    # ---- listing

    def list_photos(self) -> list[dict[str, object]]:
        """Every photo (one per team, or per team and sign colour) that exists or is in flight,
        ordered by team number, then single / red / blue."""
        entries: dict[str, dict[str, object]] = {}
        processed = self.photo_dir / "processed"
        if processed.is_dir():
            for path in processed.glob("*.png"):
                match = PHOTO_KEY_RE.match(path.stem)
                if not match:
                    continue
                meta: dict[str, object] = {}
                try:
                    meta = cast("dict[str, object]", json.loads(path.with_suffix(".json").read_text()))
                except (OSError, ValueError):
                    pass
                entries[path.stem] = {
                    "team": match.group(1),
                    "color": match.group(2) or "",
                    "key": path.stem,
                    "state": "done",
                    "has_image": True,
                    "bg_removed": bool(meta.get("bg_removed", True)),
                    "message": str(meta.get("message", "")),
                    "updated": path.stat().st_mtime,
                }
        with self._jobs_lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.state != "done":  # finished jobs are already represented by their files
                entries[job.key] = {**entries.get(job.key, {}), **job.to_dict()}
        order = {"": 0, "red": 1, "blue": 2}
        return sorted(entries.values(), key=lambda e: (int(cast(str, e["team"])), order.get(cast(str, e["color"]), 3)))

    # ---- worker

    def _run(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=IDLE_UNLOAD_SECONDS)
            except queue.Empty:
                self._remover.unload()  # BiRefNet holds ~1 GB even when idle; give it back to OBS
                continue
            if job is None:
                return
            try:
                self._process(job)
            except Exception as e:
                logger.error(f"📷 Failed to process robot photo for {describe(job.team, job.color)}: {e}")
                job.state = "error"
                job.message = str(e) or type(e).__name__
                job.updated = time.time()

    def _process(self, job: PhotoJob) -> None:
        job.state = "processing"
        job.updated = time.time()
        started = time.time()

        img = load_working_image(job.original)
        cutout, removed, message = self._cut_out(img)
        canvas = fit_to_canvas(cutout, self._canvas_size())

        from PIL import Image

        processed_dir = self._subdir("processed")
        thumbs_dir = self._subdir("thumbs")
        thumb_h = round(THUMB_WIDTH * canvas.height / canvas.width)
        thumb = canvas.resize((THUMB_WIDTH, thumb_h), Image.Resampling.LANCZOS)
        _save_png_atomic(thumb, thumbs_dir / f"{job.key}.png")
        meta = {"bg_removed": removed, "message": message, "original": job.original.name}
        _ = (processed_dir / f"{job.key}.json").write_text(json.dumps(meta))
        _save_png_atomic(canvas, processed_dir / f"{job.key}.png")  # last: its mtime marks completion

        job.bg_removed = removed
        job.message = message
        job.state = "done"
        job.updated = time.time()
        logger.info(
            f"📷 Photo of {describe(job.team, job.color)} ready in {time.time() - started:.1f}s"
            + ("" if removed else f" (background NOT removed: {message})")
        )

    def _cut_out(self, img: Image.Image) -> tuple[Image.Image, bool, str]:
        """Return (RGBA image, background_removed, note)."""
        rgba = img.convert("RGBA")
        try:
            mask = self._remover.predict(img, self._model())
        except BackgroundRemovalUnavailable as e:
            return rgba, False, str(e)
        except Exception as e:
            logger.error(f"📷 Background removal failed: {e}")
            return rgba, False, f"Background removal failed: {e}"

        if solid_share(mask) < 0.005:
            return rgba, False, "No robot detected in the photo"
        try:
            mask = self._clean_up(img, mask)
        except Exception as e:  # clean-up is a nicety: never lose the photo over it
            logger.warning(f"📷 Skipped clean-up of the cut-out: {e}")
        rgba.putalpha(mask)
        return rgba, True, ""

    def _clean_up(self, img: Image.Image, first: Image.Image) -> Image.Image:
        """Remove people and separate blobs, then take a closer second look at the robot."""
        people = self._find_people(img, first)

        def tidy(mask: Image.Image) -> Image.Image:
            return keep_main_subject(mask if people is None else remove_people(mask, people))

        mask = tidy(first)
        box = zoom_box(mask)
        if box is None:
            return mask
        try:
            closer = self._remover.predict(img.crop(box), self._model())
        except Exception as e:
            logger.warning(f"📷 Skipped the closer look at the robot: {e}")
            return mask

        from PIL import Image

        second = Image.new("L", img.size, 0)
        second.paste(closer, box[:2])
        # Only sharpen what the first pass found: things it (or the clean-up) dropped stay dropped
        second = tidy(limit_to_near(second, mask))
        if solid_share(second) < 0.5 * solid_share(mask):  # the closer look lost the robot: don't trust it
            logger.warning("📷 The closer look at the robot lost most of it; using the first pass")
            return mask
        return second

    def _find_people(self, img: Image.Image, cut: Image.Image) -> npt.NDArray[np.float32] | None:
        try:
            return self._remover.people_mask(img, cut)
        except BackgroundRemovalUnavailable as e:
            problem = f"People aren't removed from robot photos: {e}"
        except Exception as e:
            problem = f"Removing people from the photo failed: {e}"
        if time.time() - self._people_warned > MODEL_RETRY_SECONDS:  # once in a while, not every photo
            self._people_warned = time.time()
            logger.warning(f"📷 {problem}")
        return None
