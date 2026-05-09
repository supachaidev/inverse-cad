# Inverse-CAD: Raster Floor Plan → RoomPlan JSON

Two pieces:

1. `parse_floorplan.py` — calls Claude vision with a constrained tool schema,
   then converts the response into a CapturedRoom-shaped JSON envelope
   (walls/doors/windows/openings/objects, with 4×4 transforms, dimensions,
   identifiers, parent IDs, confidence).
2. `viewer/index.html` — Three.js viewer that reads the JSON and renders
   walls, doors, windows, openings, and furniture as oriented boxes.

This is the cheapest end-to-end stub: the LLM does all the perception, the
Python code does the geometry math, the viewer does the rendering. Quality
will be mediocre on geometric precision; the useful demo property is that
the full pipe runs and produces a valid CapturedRoom envelope.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
```

## Run

```bash
python parse_floorplan.py path/to/plan.png out/plan
# writes:  out/plan.simple.json   (intermediate, for debugging)
#          out/plan.roomplan.json (RoomPlan-shaped output)
```

Open `viewer/index.html` in any browser. Drop the `.roomplan.json` onto the
window or click the dropzone to pick a file. Drag to orbit, right-drag to pan,
scroll to zoom.

## Output schema

`*.roomplan.json` mirrors Apple's `CapturedRoom`:

```json
{
  "walls":    [ { "identifier", "category": "wall", "confidence", "transform", "dimensions", "parentIdentifier", "polygonCorners" } ],
  "doors":    [ { "identifier", "category": {"type":"door","isOpen":false}, "confidence", "transform", "dimensions", "parentIdentifier" } ],
  "windows":  [ ... ],
  "openings": [ ... ],
  "objects":  [ { "identifier", "category": "sofa|bed|...", "confidence", "transform", "dimensions", "parentIdentifier" } ],
  "floors":   [],
  "_meta":    { "scale_note", "rooms": [...] }
}
```

`transform` is a 4×4 column-major matrix encoded as `[[col0],[col1],[col2],[col3]]`.
`dimensions` is `[width, height, depth]` in meters.
Coordinate system: right-handed, Y-up, meters.

## Switching models

Default is `claude-sonnet-4-6` (fast, cheap enough). For better quality at
higher cost:

```bash
python parse_floorplan.py plan.png out/plan --model claude-opus-4-7
```

## Evaluation against CubiCasa5K

`eval_cubicasa.py` compares parser output against CubiCasa5K SVG ground truth
(walls/doors/windows/rooms), writes a CSV of per-plan counts + wall-mask IoU,
and renders a side-by-side comparison PNG (raster | GT overlay | parser overlay)
for each sample.

Download the dataset (~5.5 GB from Zenodo, [DOI 10.5281/zenodo.2613548](https://zenodo.org/records/2613548)):

```bash
mkdir -p data
curl -L -o data/cubicasa5k.zip 'https://zenodo.org/records/2613548/files/cubicasa5k.zip?download=1'
# Verify (optional): MD5 should be 0ce0b203d1e3c125b51087b219bd23b9
md5 data/cubicasa5k.zip   # macOS;  use md5sum on Linux
unzip -q data/cubicasa5k.zip -d data/
```

Resulting layout: `data/cubicasa5k/{colorful,high_quality,high_quality_architectural}/<id>/`,
each with `model.svg` + `F1_scaled.png`. Splits live in `data/cubicasa5k/{train,val,test}.txt`
(4199 / 399 / 399 samples).

Run the eval (start small — each sample is one Claude call):

```bash
python eval_cubicasa.py \
    --root data/cubicasa5k \
    --samples-file data/cubicasa5k/test.txt \
    --out-dir out/eval \
    --limit 5                     # smoke test before scaling up
# add --dry-run to skip the parser entirely (GT-only stats + panels, no API cost)
```

Per-sample parser outputs are cached at `out/eval/parser/<sample_id>.simple.json`,
so re-running with the same IDs won't re-invoke the API.

## What this prototype does NOT do

- Doesn't recover scale precisely without printed dimensions (Claude estimates from a 0.9 m door).
- Doesn't handle hand-drawn sketches reliably — Claude does its best, but expect errors.
- Doesn't handle multi-floor plans.
- Wall heights, door heights, window heights all use defaults (2.5 m / 2.1 m / 1.2 m + 0.9 m sill).
- Doesn't merge walls between adjacent rooms (no StructureBuilder equivalent).
- Doesn't currently render door/window cutouts in walls — they're shown as overlapping colored boxes for legibility.

For the senior thesis writeup, the limitations above are the most interesting
failure-mode content: where Claude vision succeeds, where it hallucinates
geometry, and where pure-VLM perception breaks down on metric tasks.
