"""Round 3: clean-up of BiRefNet-512 cut-outs on real event photos (people, controllers, chairs).

BiRefNet cuts robots out well, but on photos taken at an event it also keeps everything
else that stands out: people behind the robot, hands on it, controllers and driver hubs on
the table, chairs, table legs.  This script compares, per photo:

    now     BiRefNet-512 + the original keep-main rule (MatchBox before round 3)
    people  + people removed (YOLOX-S person boxes, U2-Net human segmentation inside them)
            + keep only the largest blob (and big pieces right next to it)
    final   + a second BiRefNet pass on a crop around the robot, limited to near the first

and writes the cut-outs plus a contact sheet (photo | now | people | final).  MatchBox
ships "final" (robot_photos.RobotPhotoProcessor._clean_up).

    python cleanup.py --out results/cleanup photos/*.jpg
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageOps

import methods
from methods import build_methods, fetch_model, keep_main_subject

YOLOX = ("yolox_s.onnx", "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063", 35_858_002,
         "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/")
HUMAN = ("u2net_human_seg.onnx", "01eb6a29a5c4d8edb30b56adad9bb3a2a0535338e480724a213e0acfd2d1c73c", 175_997_641,
         "https://github.com/danielgatis/rembg/releases/download/v0.0.0/")


def session(spec: tuple[str, str, int, str]) -> ort.InferenceSession:
    path = fetch_model(spec[0], spec[1], spec[2], host=spec[3])
    options = ort.SessionOptions()
    options.intra_op_num_threads = methods.THREADS
    options.enable_cpu_mem_arena = methods.ARENA
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


def person_boxes(yolox: ort.InferenceSession, img: Image.Image, threshold: float = 0.3) -> list[list[float]]:
    size = 640
    w, h = img.size
    r = min(size / w, size / h)
    x = np.full((size, size, 3), 114, np.float32)
    a = np.asarray(img.resize((round(w * r), round(h * r)), Image.Resampling.BILINEAR), np.float32)[:, :, ::-1]
    x[: a.shape[0], : a.shape[1]] = a
    out = yolox.run(None, {"images": x.transpose(2, 0, 1)[None].copy()})[0][0]
    grids, strides = [], []
    for st in (8, 16, 32):
        n = size // st
        yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), st))
    g, s = np.concatenate(grids).astype(np.float32), np.concatenate(strides).astype(np.float32)
    score = out[:, 4] * out[:, 5]  # objectness x P(person)
    keep = score > threshold
    xy, wh = (out[keep, :2] + g[keep]) * s[keep], np.exp(out[keep, 2:4]) * s[keep]
    boxes = (np.concatenate([xy - wh / 2, xy + wh / 2], 1) / r).tolist()
    idx = cv2.dnn.NMSBoxes([[b[0], b[1], b[2] - b[0], b[3] - b[1]] for b in boxes], score[keep].tolist(), threshold, 0.45)
    return [boxes[i] for i in np.array(idx).reshape(-1)]


def people_map(yolox: ort.InferenceSession, human: ort.InferenceSession, img: Image.Image, cut: np.ndarray) -> np.ndarray | None:
    W, H = img.size
    region = np.zeros((H, W), bool)
    for x0, y0, x1, y1 in person_boxes(yolox, img):
        gx, gy = 0.05 * (x1 - x0), 0.05 * (y1 - y0)
        X0, Y0, X1, Y1 = int(max(0, x0 - gx)), int(max(0, y0 - gy)), int(min(W, x1 + gx)), int(min(H, y1 + gy))
        if X1 > X0 and Y1 > Y0 and cut[Y0:Y1, X0:X1].mean() > 0.03:
            region[Y0:Y1, X0:X1] = True
    if not region.any():
        return None
    a = np.asarray(img.resize((320, 320), Image.Resampling.LANCZOS), np.float32)
    a = (a / max(a.max(), 1e-6) - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
    p = human.run(None, {human.get_inputs()[0].name: a.transpose(2, 0, 1)[None].astype(np.float32)})[0][0, 0]
    p = (p - p.min()) / max(p.max() - p.min(), 1e-8)
    p = np.asarray(Image.fromarray((p * 255).astype(np.uint8)).resize((W, H), Image.Resampling.LANCZOS), np.float32) / 255
    return np.clip((p - 0.3) / 0.4, 0, 1) * region


def keep_largest(mask: np.ndarray, min_share: float = 0.25, max_gap: float = 0.01) -> np.ndarray:
    """uint8 mask: the largest blob, plus blobs >= min_share of it within max_gap of the diagonal."""
    solid = (mask > 127).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    if n <= 2:
        return mask
    main = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    dist = cv2.distanceTransform((lab != main).astype(np.uint8), cv2.DIST_L2, 5)
    keep = np.zeros(n, bool)
    keep[main] = True
    for c in range(1, n):
        if st[c, cv2.CC_STAT_AREA] >= min_share * st[main, cv2.CC_STAT_AREA] and dist[lab == c].min() <= max_gap * np.hypot(*mask.shape):
            keep[c] = True
    grow = max(1, round(0.005 * min(mask.shape)))
    kept = cv2.dilate(keep[lab].astype(np.uint8), np.ones((2 * grow + 1, 2 * grow + 1), np.uint8)) > 0
    return (mask * kept).astype(np.uint8)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path("results/cleanup"))
    parser.add_argument("photos", nargs="+", type=Path)
    args = parser.parse_args()
    for v in ("now", "people", "final"):
        os.makedirs(args.out / v, exist_ok=True)

    methods.ARENA = False  # as in MatchBox: BiRefNet's peak RAM roughly halves
    birefnet = build_methods()["birefnet-512"]
    birefnet.load()
    yolox, human = session(YOLOX), session(HUMAN)
    rows = []
    for path in args.photos:
        img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        img.thumbnail((3000, 3000))
        W, H = img.size
        t = time.time()
        first = np.asarray(birefnet.predict(img), np.uint8)
        results = {"now": np.asarray(keep_main_subject(Image.fromarray(first)))}
        people = people_map(yolox, human, img, first > 127)
        without = first if people is None else (first * (1 - people)).astype(np.uint8)
        results["people"] = keep_largest(without)
        ys, xs = np.nonzero(results["people"] > 127)
        final = results["people"]
        if len(xs):
            pad = 0.08 * max(xs.max() - xs.min(), ys.max() - ys.min())
            X0, Y0 = int(max(0, xs.min() - pad)), int(max(0, ys.min() - pad))
            X1, Y1 = int(min(W, xs.max() + pad)), int(min(H, ys.max() + pad))
            if (X1 - X0) * (Y1 - Y0) <= 0.9 * W * H:
                second = np.zeros_like(first)
                second[Y0:Y1, X0:X1] = np.asarray(birefnet.predict(img.crop((X0, Y0, X1, Y1))), np.uint8)
                r = max(1, round(0.01 * np.hypot(W, H)))
                near = cv2.dilate((results["people"] > 127).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0
                second = second * near
                if people is not None:
                    second = (second * (1 - people)).astype(np.uint8)
                second = keep_largest(second.astype(np.uint8))
                if (second > 127).sum() >= 0.5 * (results["people"] > 127).sum():
                    final = second
        results["final"] = final
        print(f"{path.name}: {time.time() - t:.1f}s, people {'found' if people is not None else 'none'}", flush=True)
        tiles = [img.copy()]
        for v, m in results.items():
            rgba = img.convert("RGBA")
            rgba.putalpha(Image.fromarray(m))
            box = Image.fromarray(m).point([255 if x > 10 else 0 for x in range(256)]).getbbox()
            cut = rgba.crop(box) if box else rgba
            cut.save(args.out / v / f"{path.stem}.png")
            tiles.append(cut)
        rows.append((path.stem, tiles))

    tw, th = 300, 225
    sheet = Image.new("RGB", (4 * tw, len(rows) * (th + 18)), "white")
    draw = ImageDraw.Draw(sheet)
    for i, (name, tiles) in enumerate(rows):
        for j, (tile, label) in enumerate(zip(tiles, ("photo", "now", "people", "final"))):
            tile = tile.copy()
            tile.thumbnail((tw, th))
            bg = Image.new("RGBA", tile.size, (200, 200, 200, 255))
            bg.alpha_composite(tile.convert("RGBA"))
            sheet.paste(bg.convert("RGB"), (j * tw + (tw - tile.width) // 2, i * (th + 18) + 18))
            draw.text((j * tw + 4, i * (th + 18) + 3), f"{name} {label}", fill="black")
    sheet.save(args.out / "sheet.jpg", quality=85)
    print(f"Contact sheet: {args.out / 'sheet.jpg'}")


if __name__ == "__main__":
    main()
