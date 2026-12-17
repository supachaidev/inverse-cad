"""failure_analysis.py — why do some plans score a low Wall IoU?

Companion to eval_cubicasa.py (run it from the inverse-cad repo root, next to
that file). It makes no API calls: it reads the saved parser output in
<results>/parser/*.simple.json and the CubiCasa5K ground truth.

For every plan in <results>/eval.csv it writes:

  realign.csv   one row per plan: the Wall IoU exactly as eval_cubicasa.py
                scores it, and the Wall IoU after the predicted walls are
                re-placed on the ground-truth walls with ONE uniform scale and
                ONE shift (no rotation, no flip, no per-axis stretch, the
                predicted geometry is not edited), chosen to maximise IoU.
  panels/<id>.png   original plan | walls as positioned for scoring
                    (grey = ground truth, red = predicted) | predicted walls
                    (red) and ground-truth walls (green) on the original plan
                    after re-placement.

The re-placed IoU uses the ground truth to position the prediction, so it is a
diagnostic upper bound on what a better alignment step would give. It is not a
score of the system. A large gap between the two numbers means the low score
comes from alignment (the two wall sets do not cover the same extent, so
fitting each one's bounding box to the canvas separately shifts the whole
plan), not from a wrong layout.

Usage:
    python failure_analysis.py \\
        --root data/cubicasa5k \\
        --results results/claude-opus-5-5 \\
        --out out/failure-analysis
"""

import argparse
import csv
import json
import statistics
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import eval_cubicasa as E

C = 512    # the canvas eval_cubicasa.py scores on
P = 1024   # padded canvas, so a scaled or shifted prediction is never clipped


def load_simple(path):
    payload = json.load(open(path))
    if isinstance(payload, dict) and len(payload) == 1:   # same unwrapping as eval_cubicasa.run_parser
        inner = next(iter(payload.values()))
        if isinstance(inner, dict) and "walls" in inner:
            return inner
    return payload


def rasterize(polys, s=1.0, dx=0.0, dy=0.0):
    o = (P - C) / 2
    moved = [[((x - C / 2) * s + C / 2 + dx + o, (y - C / 2) * s + C / 2 + dy + o) for x, y in p] for p in polys]
    return E.rasterize_polys(moved, (P, P))


def best_shift(gt_fft, gt_area, pred_mask):
    """Best IoU over all integer shifts of pred_mask, by cross-correlation."""
    corr = np.fft.irfft2(gt_fft * np.conj(np.fft.rfft2(pred_mask.astype(np.float32))), s=pred_mask.shape)
    inter = np.rint(corr)
    iou = inter / (gt_area + pred_mask.sum() - inter)
    dy, dx = np.unravel_index(np.argmax(iou), iou.shape)
    dy = dy - P if dy > P // 2 else dy
    dx = dx - P if dx > P // 2 else dx
    return float(iou.max()), int(dx), int(dy)


def realign(gt_norm, pred_norm):
    """(iou, scale, dx, dy): one uniform scale in [0.5, 1.6] and one shift."""
    gt_mask = rasterize(gt_norm)
    gt_fft, gt_area = np.fft.rfft2(gt_mask.astype(np.float32)), gt_mask.sum()
    best = (0.0, 1.0, 0, 0)
    for s in np.arange(0.5, 1.601, 0.05):
        v, dx, dy = best_shift(gt_fft, gt_area, rasterize(pred_norm, s))
        if v > best[0]:
            best = (v, float(s), dx, dy)
    s0 = best[1]
    for s in np.arange(s0 - 0.05, s0 + 0.0501, 0.005):
        v, dx, dy = best_shift(gt_fft, gt_area, rasterize(pred_norm, s))
        if v > best[0]:
            best = (v, float(s), dx, dy)
    _, s, dx, dy = best
    return E.iou_mask(gt_mask, rasterize(pred_norm, s, dx, dy)), s, dx, dy


def panel(raster_path, gt, gt_norm, pred_norm, fit, size=560):
    s, dx, dy = fit
    # 1) original
    a = Image.open(raster_path).convert("RGB")
    # 2) as positioned for scoring (identity orientation)
    b = Image.new("RGB", (C * 2, C * 2), "white")
    d = ImageDraw.Draw(b, "RGBA")
    for p in gt_norm:
        d.polygon([(x * 2, y * 2) for x, y in p], fill=(150, 150, 150, 255))
    for p in pred_norm:
        d.polygon([(x * 2, y * 2) for x, y in p], fill=(225, 35, 35, 175))
    # 3) re-placed prediction mapped back into the raster's pixel frame
    x0, y0, x1, y1 = E._polys_bbox(gt["walls"])
    sg = min((C - 4) / max(x1 - x0, 1e-9), (C - 4) / max(y1 - y0, 1e-9))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    pred_img = [[(((x - C / 2) * s + C / 2 + dx - C / 2) / sg + cx, ((y - C / 2) * s + C / 2 + dy - C / 2) / sg + cy)
                 for x, y in p] for p in pred_norm]
    xs = [x for p in pred_img for x, _ in p] + [0, a.width]
    ys = [y for p in pred_img for _, y in p] + [0, a.height]
    ox, oy = int(max(0, -min(xs))) + 8, int(max(0, -min(ys))) + 8
    c = Image.new("RGB", (int(max(xs)) + ox + 8, int(max(ys)) + oy + 8), "white")
    c.paste(Image.blend(a, Image.new("RGB", a.size, "white"), 0.45), (ox, oy))
    d = ImageDraw.Draw(c, "RGBA")
    for p in gt["walls"]:
        d.polygon([(x + ox, y + oy) for x, y in p], fill=(0, 150, 60, 150))
    lw = max(3, int(max(c.size) / 260))
    for p in pred_img:
        pts = [(x + ox, y + oy) for x, y in p]
        d.polygon(pts, fill=(225, 35, 35, 70))
        d.line(pts + [pts[0]], fill=(225, 35, 35, 255), width=lw)
    out = Image.new("RGB", (size * 3 + 40, size), "white")
    for k, im in enumerate((a, b, c)):
        im = im.copy()
        im.thumbnail((size, size), Image.LANCZOS)
        out.paste(im, (k * (size + 20) + (size - im.width) // 2, (size - im.height) // 2))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="CubiCasa5K root (contains high_quality_architectural/ ...)")
    ap.add_argument("--results", required=True, help="folder with eval.csv and parser/*.simple.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-panels", action="store_true")
    args = ap.parse_args()

    results, out = Path(args.results), Path(args.out)
    (out / "panels").mkdir(parents=True, exist_ok=True)
    rows = []
    for r in csv.DictReader(open(results / "eval.csv")):
        sid = r["sample_id"]
        subset, num = sid.rsplit("_", 1)
        sample = Path(args.root) / subset / num
        gt = E.parse_svg_groundtruth(sample / "model.svg")
        pred = E.parser_walls_to_polys(load_simple(results / "parser" / f"{sid}.simple.json"))
        if not gt["walls"] or not pred:
            continue
        gt_norm = E._normalize_to_canvas(gt["walls"], E._polys_bbox(gt["walls"]), (C, C))
        pred_norm = E._normalize_to_canvas(pred, E._polys_bbox(pred), (C, C))
        scored, _ = E.iou_max_symmetry(E.rasterize_polys(gt_norm, (C, C)), E.rasterize_polys(pred_norm, (C, C)))
        assert f"{scored:.4f}" == r["wall_iou"], (sid, scored, r["wall_iou"])   # same number eval_cubicasa.py wrote
        v, s, dx, dy = realign(gt_norm, pred_norm)
        rows.append({"sample_id": sid, "wall_iou": f"{scored:.4f}", "wall_iou_realigned": f"{v:.4f}",
                     "scale": f"{s:.3f}", "dx": dx, "dy": dy,
                     "parser_walls": r["parser_walls"], "gt_walls": r["gt_walls"], "gt_rooms": r["gt_rooms"]})
        print(f"{sid}: scored {scored:.3f} -> realigned {v:.3f}  (scale {s:.3f}, shift {dx},{dy})")
        if not args.no_panels:
            panel(sample / "F1_scaled.png", gt, gt_norm, pred_norm, (s, dx, dy)).save(out / "panels" / f"{sid}.png")

    with open(out / "realign.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    def summary(name, group):
        if group:
            a = statistics.mean(float(x["wall_iou"]) for x in group)
            b = statistics.mean(float(x["wall_iou_realigned"]) for x in group)
            print(f"{name:<24} n={len(group):>2}  mean scored {a:.3f}  mean realigned {b:.3f}")

    print()
    summary("all plans", rows)
    summary("scored < 0.3", [x for x in rows if float(x["wall_iou"]) < 0.3])
    summary("scored 0.3 to 0.5", [x for x in rows if 0.3 <= float(x["wall_iou"]) < 0.5])
    summary("scored >= 0.5", [x for x in rows if float(x["wall_iou"]) >= 0.5])
    n = sum(float(x["wall_iou_realigned"]) >= 0.5 for x in rows)
    print(f"realigned >= 0.5: {n} of {len(rows)}")
    print(f"\nWrote {out / 'realign.csv'}" + ("" if args.no_panels else f" and {out / 'panels'}/"))


if __name__ == "__main__":
    main()
