"""eval_cubicasa.py — evaluate parse_floorplan.py against CubiCasa5K ground truth.

Per sample folder:
  1. Parse model.svg   -> ground-truth walls/doors/windows/rooms (pixel polygons).
  2. Run parse_floorplan.py on F1_scaled.png (or load cached output, or skip
     entirely with --dry-run).
  3. Rasterize wall masks (bbox-normalized to a shared canvas) and compute the
     max IoU over the D4 symmetry group (4 rotations x 2 reflections).
     This is shape/topology IoU, not absolute-scale IoU — both sides are
     independently fitted to the same canvas, then aligned over rotation/flip.
     Captures whether the parser recovered the layout, ignores
     meters-per-pixel calibration and frame-orientation errors.
  4. Append per-plan row to CSV: counts + wall IoU.
  5. Write a side-by-side comparison PNG (raster | GT overlay | parser overlay).

Usage:
    python eval_cubicasa.py \\
        --root data/cubicasa5k \\
        --samples-file data/cubicasa5k/test.txt \\
        --out-dir out/eval \\
        --limit 10            # quick smoke test
        [--dry-run]           # skip parser invocation; GT-only stats + panels
        [--model claude-opus-5-5]
"""

import argparse
import csv
import json
import math
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from parse_floorplan import DEFAULT_MODEL

SVG_NS = "{http://www.w3.org/2000/svg}"

# ---------------------------------------------------------------------------
# SVG ground-truth extraction
# ---------------------------------------------------------------------------

def _parse_polygon(elem):
    nums = []
    for tok in elem.get("points", "").replace(",", " ").split():
        nums.append(float(tok))
    return list(zip(nums[0::2], nums[1::2]))


def parse_svg_groundtruth(svg_path):
    """Returns dict with width/height (SVG units) and lists of polygons in
    SVG pixel coordinates for walls / doors / windows / rooms, plus n_floors."""
    root = ET.parse(svg_path).getroot()
    width = float(root.get("width"))
    height = float(root.get("height"))
    walls, doors, windows, rooms = [], [], [], []
    n_floors = 0
    for g in root.iter(f"{SVG_NS}g"):
        cls = g.get("class", "").strip()
        if not cls:
            continue
        if cls.startswith("Floorplan Floor-"):
            n_floors += 1
            continue
        kind = cls.split()[0]  # robust to "Wall ", "Wall External", "Door Swing Beside"
        poly_elem = g.find(f"{SVG_NS}polygon")
        if poly_elem is None:
            continue
        poly = _parse_polygon(poly_elem)
        if kind == "Wall":
            walls.append(poly)
        elif kind == "Door":
            doors.append(poly)
        elif kind == "Window":
            windows.append(poly)
        elif kind == "Space" and "Outdoor" not in cls:
            rooms.append(poly)
    return {
        "width": width, "height": height, "n_floors": n_floors,
        "walls": walls, "doors": doors, "windows": windows, "rooms": rooms,
    }


def filter_indoor_walls(walls, indoor_rooms, margin_frac=0.05):
    """Keep walls whose centroid lies inside the indoor-rooms bbox + margin.
    Excludes walls bounding only outdoor structures (carports, terraces, garages)
    — RoomPlan's design scope is indoor, so penalizing the parser for missing
    these is unfair."""
    bbox = _polys_bbox(indoor_rooms)
    if bbox is None:
        return walls
    x0, y0, x1, y1 = bbox
    m = max(x1 - x0, y1 - y0) * margin_frac
    x0, y0, x1, y1 = x0 - m, y0 - m, x1 + m, y1 + m
    out = []
    for w in walls:
        cx, cy = _polygon_centroid(w)
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            out.append(w)
    return out

# ---------------------------------------------------------------------------
# Parser invocation (cached by output base path)
# ---------------------------------------------------------------------------

def run_parser(image_path, out_base, model):
    simple_path = Path(str(out_base) + ".simple.json")
    if not simple_path.exists():
        cmd = [sys.executable, "parse_floorplan.py", str(image_path),
               str(out_base), "--model", model]
        subprocess.run(cmd, check=True)
    with open(simple_path) as f:
        payload = json.load(f)
    # Recover from older cached files where Opus wrapped the response in
    # an extra single-key envelope (since fixed in parse_floorplan.py).
    if isinstance(payload, dict) and len(payload) == 1:
        inner = next(iter(payload.values()))
        if isinstance(inner, dict) and "walls" in inner:
            return inner
    return payload

# ---------------------------------------------------------------------------
# Wall mask rasterization + IoU
# ---------------------------------------------------------------------------

def _polys_bbox(polys):
    pts = [p for poly in polys for p in poly]
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _normalize_to_canvas(polys, src_bbox, canvas):
    """Affine-fit polygons from src_bbox into (W,H), preserving aspect ratio."""
    if src_bbox is None:
        return []
    W, H = canvas
    x0, y0, x1, y1 = src_bbox
    sw = max(x1 - x0, 1e-9)
    sh = max(y1 - y0, 1e-9)
    s = min((W - 4) / sw, (H - 4) / sh)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return [
        [((x - cx) * s + W / 2, (y - cy) * s + H / 2) for x, y in poly]
        for poly in polys
    ]


def rasterize_polys(polys, canvas):
    W, H = canvas
    img = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(img)
    for poly in polys:
        if len(poly) >= 3:
            draw.polygon([tuple(p) for p in poly], fill=255)
    return np.array(img) > 0


def iou_mask(a, b):
    inter = int(np.logical_and(a, b).sum())
    union = int(np.logical_or(a, b).sum())
    return inter / union if union else 0.0


def iou_max_symmetry(gt_mask, pr_mask):
    """Max IoU under the dihedral group D4 (4 rotations x 2 reflections).
    Both masks must be square and the same shape — np.rot90 swaps dims otherwise.
    Recovers from parser outputs that have correct topology but are rotated or
    mirrored vs ground truth (the bbox-normalization step strips that signal)."""
    best = 0.0
    best_idx = -1
    for k in range(4):
        rot = np.rot90(pr_mask, k)
        for flip_idx, cand in enumerate((rot, np.fliplr(rot))):
            score = iou_mask(gt_mask, cand)
            if score > best:
                best, best_idx = score, k * 2 + flip_idx
    return best, best_idx


def _polygon_centroid(poly):
    if not poly:
        return (0.0, 0.0)
    return (sum(p[0] for p in poly) / len(poly),
            sum(p[1] for p in poly) / len(poly))


def _apply_sym(pt, idx, W):
    """Mirror np.rot90 (k times CCW) + optional np.fliplr on a square WxW canvas."""
    x, y = pt
    k, flip = idx // 2, idx % 2
    for _ in range(k):
        x, y = y, W - 1 - x
    if flip:
        x = W - 1 - x
    return (x, y)


def wall_centroid_pr(gt_polys, pr_polys, sym_idx, canvas, threshold_frac=0.05):
    """Greedy 1:1 centroid matching after applying sym_idx to parser walls.
    Returns (precision, recall, n_matched). Centroids must already be in
    canvas-pixel coords (i.e. bbox-normalized)."""
    if not gt_polys and not pr_polys:
        return 1.0, 1.0, 0
    if not gt_polys or not pr_polys:
        return 0.0, 0.0, 0
    W = canvas[0]
    threshold = threshold_frac * W
    gt_c = [_polygon_centroid(p) for p in gt_polys]
    pr_c = [_apply_sym(_polygon_centroid(p), sym_idx, W) for p in pr_polys]
    pairs = []
    for i, pc in enumerate(pr_c):
        for j, gc in enumerate(gt_c):
            d = math.hypot(pc[0] - gc[0], pc[1] - gc[1])
            if d <= threshold:
                pairs.append((d, i, j))
    pairs.sort()
    used_p, used_g = set(), set()
    matched = 0
    for _d, i, j in pairs:
        if i in used_p or j in used_g:
            continue
        used_p.add(i); used_g.add(j); matched += 1
    return matched / len(pr_c), matched / len(gt_c), matched


def _rel_count_err(gt_n, pr_n):
    if gt_n == 0:
        return 0.0 if pr_n == 0 else 1.0
    return abs(gt_n - pr_n) / gt_n


def wall_metrics(gt_walls, pr_polys, canvas):
    """Bundle: max-symmetry IoU + centroid-based precision/recall.
    Returns (iou, iou_align, precision, recall, matched) — NaN/-1 if either side empty."""
    if not gt_walls or not pr_polys:
        return float("nan"), -1, float("nan"), float("nan"), 0
    gt_norm = _normalize_to_canvas(gt_walls, _polys_bbox(gt_walls), canvas)
    pr_norm = _normalize_to_canvas(pr_polys, _polys_bbox(pr_polys), canvas)
    iou, idx = iou_max_symmetry(rasterize_polys(gt_norm, canvas),
                                rasterize_polys(pr_norm, canvas))
    p, r, m = wall_centroid_pr(gt_norm, pr_norm, idx, canvas)
    return iou, idx, p, r, m


def parser_walls_to_polys(simple):
    """Parser stores walls as line segments + thickness. Inflate each into a
    rectangle (4 corners) in the X-Z plane for rasterization."""
    polys = []
    for w in simple.get("walls", []):
        sx, sy = w["start"]
        ex, ey = w["end"]
        t = w.get("thickness_m", 0.2)
        dx, dy = ex - sx, ey - sy
        L = math.hypot(dx, dy) or 1e-9
        nx, ny = -dy / L, dx / L  # 2D perpendicular
        h = t / 2
        polys.append([
            (sx + nx * h, sy + ny * h),
            (ex + nx * h, ey + ny * h),
            (ex - nx * h, ey - ny * h),
            (sx - nx * h, sy - ny * h),
        ])
    return polys

# ---------------------------------------------------------------------------
# Side-by-side comparison PNG
# ---------------------------------------------------------------------------

ROOM_FILL  = (245, 235, 200)
WALL_FILL  = (40, 40, 40)
DOOR_FILL  = (220, 80, 80)
WIN_FILL   = (60, 130, 200)


def _draw_overlay(img, polys_by_kind, canvas):
    bbox = _polys_bbox(polys_by_kind.get("rooms", []) + polys_by_kind.get("walls", []))
    d = ImageDraw.Draw(img)
    for kind, fill in (("rooms", ROOM_FILL), ("walls", WALL_FILL),
                       ("doors", DOOR_FILL), ("windows", WIN_FILL)):
        polys = polys_by_kind.get(kind, [])
        if not polys:
            continue
        for poly in _normalize_to_canvas(polys, bbox, canvas):
            if len(poly) >= 3:
                d.polygon([tuple(p) for p in poly], fill=fill, outline=(0, 0, 0))


def render_panel(canvas, gt, parser_simple, raster_path):
    W, H = canvas
    panel = Image.new("RGB", (W * 3, H), "white")

    raster = Image.open(raster_path).convert("RGB")
    raster.thumbnail((W, H))
    panel.paste(raster, ((W - raster.width) // 2, (H - raster.height) // 2))

    gt_img = Image.new("RGB", (W, H), "white")
    _draw_overlay(gt_img, gt, canvas)
    panel.paste(gt_img, (W, 0))

    pr_img = Image.new("RGB", (W, H), "white")
    if parser_simple is not None:
        pr_polys = {"walls": parser_walls_to_polys(parser_simple)}
        _draw_overlay(pr_img, pr_polys, canvas)
    panel.paste(pr_img, (W * 2, 0))
    return panel

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def load_samples(samples_file, root, limit):
    samples = []
    with open(samples_file) as f:
        for line in f:
            rel = line.strip().strip("/")
            if not rel:
                continue
            d = Path(root) / rel
            if d.is_dir() and (d / "model.svg").exists() and (d / "F1_scaled.png").exists():
                samples.append(d)
                if limit and len(samples) >= limit:
                    break
    return samples


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--samples-file", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--limit", type=int, default=0, help="0 = all samples")
    ap.add_argument("--dry-run", action="store_true",
                    help="Skip parser; emit GT-only stats and panels.")
    ap.add_argument("--skip-multifloor", action="store_true",
                    help="Skip samples whose SVG declares more than one floor.")
    ap.add_argument("--canvas", type=int, default=512)
    args = ap.parse_args()

    samples = load_samples(args.samples_file, args.root, args.limit)
    if not samples:
        sys.exit(f"No usable samples found under {args.root}")

    out_dir = Path(args.out_dir)
    parser_dir = out_dir / "parser"
    panel_dir = out_dir / "panels"
    parser_dir.mkdir(parents=True, exist_ok=True)
    panel_dir.mkdir(parents=True, exist_ok=True)

    canvas = (args.canvas, args.canvas)
    rows = []
    skipped = 0
    for i, sample in enumerate(samples):
        sample_id = "_".join(sample.parts[-2:])  # e.g. "colorful_10052"
        gt = parse_svg_groundtruth(sample / "model.svg")
        if args.skip_multifloor and gt["n_floors"] > 1:
            print(f"[{i+1}/{len(samples)}] {sample_id} — skipping ({gt['n_floors']} floors)",
                  file=sys.stderr)
            skipped += 1
            continue
        print(f"[{i+1}/{len(samples)}] {sample_id}", file=sys.stderr)
        gt_walls_indoor = filter_indoor_walls(gt["walls"], gt["rooms"])
        raster = sample / "F1_scaled.png"

        parser_simple = None
        if not args.dry_run:
            try:
                parser_simple = run_parser(raster, parser_dir / sample_id, args.model)
            except Exception as e:
                print(f"  parser failed: {e}", file=sys.stderr)
                parser_simple = {"walls": [], "doors": [], "windows": [],
                                 "openings": [], "rooms": [], "objects": []}

        pr_polys = parser_walls_to_polys(parser_simple) if parser_simple else []
        iou, iou_align, wp, wr, wm = wall_metrics(gt["walls"],     pr_polys, canvas)
        iou_in, _, wp_in, wr_in, wm_in = wall_metrics(gt_walls_indoor, pr_polys, canvas)

        try:
            render_panel(canvas, gt, parser_simple, raster).save(panel_dir / f"{sample_id}.png")
        except Exception as e:
            print(f"  panel failed: {e}", file=sys.stderr)

        rows.append({
            "sample_id": sample_id,
            "n_floors":  gt["n_floors"],
            "gt_walls":         len(gt["walls"]),
            "gt_walls_indoor":  len(gt_walls_indoor),
            "gt_doors":      len(gt["doors"]),
            "gt_windows":    len(gt["windows"]),
            "gt_rooms":      len(gt["rooms"]),
            "parser_walls":   len(parser_simple["walls"])   if parser_simple else 0,
            "parser_doors":   len(parser_simple["doors"])   if parser_simple else 0,
            "parser_windows": len(parser_simple["windows"]) if parser_simple else 0,
            "parser_rooms":   len(parser_simple.get("rooms", [])) if parser_simple else 0,
            "wall_iou":       f"{iou:.4f}" if iou == iou else "",
            "wall_iou_align": iou_align if iou_align >= 0 else "",
            "wall_iou_indoor":     f"{iou_in:.4f}" if iou_in == iou_in else "",
            "wall_count_err":   f"{_rel_count_err(len(gt['walls']),   len(parser_simple['walls'])):.3f}"             if parser_simple else "",
            "door_count_err":   f"{_rel_count_err(len(gt['doors']),   len(parser_simple['doors'])):.3f}"             if parser_simple else "",
            "window_count_err": f"{_rel_count_err(len(gt['windows']), len(parser_simple['windows'])):.3f}"           if parser_simple else "",
            "room_count_err":   f"{_rel_count_err(len(gt['rooms']),   len(parser_simple.get('rooms', []))):.3f}"     if parser_simple else "",
            "wall_precision":   f"{wp:.3f}" if wp == wp else "",
            "wall_recall":      f"{wr:.3f}" if wr == wr else "",
            "wall_matched":     wm,
            "wall_precision_indoor": f"{wp_in:.3f}" if wp_in == wp_in else "",
            "wall_recall_indoor":    f"{wr_in:.3f}" if wr_in == wr_in else "",
            "wall_matched_indoor":   wm_in,
        })

    csv_path = out_dir / "eval.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"\nWrote {csv_path} ({len(rows)} rows; {skipped} skipped)", file=sys.stderr)
    print(f"Panels:  {panel_dir}/", file=sys.stderr)


if __name__ == "__main__":
    main()
