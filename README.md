# Inverse-CAD: Raster Floor Plan → RoomPlan JSON

Three pieces:

1. `parse_floorplan.py` — calls Claude vision with a JSON schema (structured
   outputs), then converts the response into a CapturedRoom-shaped JSON envelope
   (walls/doors/windows/openings/objects, with 4×4 transforms, dimensions,
   identifiers, parent IDs, confidence).
2. `viewer/index.html` — Three.js viewer that reads the JSON and renders
   walls, doors, windows, openings, and furniture as oriented boxes.
3. `server.py` — local web app that serves the viewer and runs the parser on
   floor plan images uploaded from the browser.
4. `worker/` — the same web app as a Cloudflare Worker, for running it online
   behind a password.

This is the cheapest end-to-end stub: the LLM does all the perception, the
Python code does the geometry math, the viewer does the rendering. Quality
will be mediocre on geometric precision; the useful demo property is that
the full pipe runs and produces a valid CapturedRoom envelope.

## Setup

Once, after cloning:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

In every new terminal, before running anything below:

```bash
source .venv/bin/activate          # prompt shows (.venv) when active
export ANTHROPIC_API_KEY=sk-ant-...   # skip if your shell profile already sets it
```

The dependencies live in `.venv`, not in your system Python. If a script exits
with `Install dependencies first: pip install -r requirements.txt` and you have
already installed them, the venv is not active in that terminal: run
`source .venv/bin/activate` and try again. To skip activation, call the venv's
interpreter directly, e.g. `.venv/bin/python server.py`.

## Run the web app

With the venv active:

```bash
python server.py            # then open http://127.0.0.1:8000
# options: --port 8000  --host 127.0.0.1  --model claude-opus-5-5
```

Stop the server with Ctrl+C.

Drop a floor plan image onto the window, click the dropzone to pick one, or
paste one from the clipboard. The server sends it to Claude (one API call per
upload, about 15 s for a simple plan and 1–2 minutes for a dense one) and the
3D model appears when it returns. Use
**View RoomPlan JSON** to read or copy the result in the page, and
**Download RoomPlan JSON** to keep it. Drag to orbit, right-drag to
pan, scroll to zoom.

- Accepts PNG, JPEG, WebP and GIF. Images over 3.5 MB or 2576 px on the long
  edge, and other formats the browser can decode, are converted to JPEG in the
  browser before upload.
- The API key stays on the server; the browser only talks to `POST /api/parse`.
- The server binds to localhost only by default. It has no authentication, so
  don't expose it with `--host 0.0.0.0` on a network you don't trust.

## Deploy to Cloudflare

`worker/` is a TypeScript port of `server.py` for Cloudflare Workers. It serves
`viewer/` as static assets and answers the same `/api/health` and `/api/parse`
routes, so the viewer is unchanged. `worker/roomplan.ts` repeats the schema,
prompt and geometry from `parse_floorplan.py`; change both together.

Unlike the local server, the deployed site is reachable by anyone, and every
parse spends API credits, so the whole site sits behind one shared password
(the browser's built-in sign-in prompt). The username is `SITE_USER` in
`wrangler.jsonc`; the password is the `SITE_PASSWORD` secret.

```bash
npm install
npx wrangler login                          # once per machine
npx wrangler secret put ANTHROPIC_API_KEY   # once; the Worker's own copy of the key
npx wrangler secret put SITE_PASSWORD       # once; pick a long random password
npm run deploy                              # prints the https://….workers.dev URL
```

To run the Worker locally, put both secrets in `.dev.vars` (gitignored) as
`NAME=value` lines and run `npm run dev`. Change the model with `MODEL` in
`wrangler.jsonc`. `npx wrangler tail` streams live logs, including token usage
per parse.

A parse uses tens of milliseconds of CPU time, more for dense plans. The
Workers Free plan allows 10 ms per request with some slack, so if dense plans
fail there with "exceeded CPU time limit", the Worker needs the Workers Paid plan.

## Run from the command line

```bash
python parse_floorplan.py path/to/plan.png out/plan
# writes:  out/plan.simple.json   (intermediate, for debugging)
#          out/plan.roomplan.json (RoomPlan-shaped output)
```

Drop the `.roomplan.json` onto the web app to view it. For JSON files the
viewer also works without the server: open `viewer/index.html` directly.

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

## Model

Default is `claude-opus-5-5` at `high` effort (`DEFAULT_MODEL` and `EFFORT` in
`parse_floorplan.py`). On CubiCasa5K plans a parse averages about 5k input and
6k output tokens, roughly $0.13. For a cheaper run:

```bash
python parse_floorplan.py plan.png out/plan --model claude-sonnet-5-5
python server.py --model claude-sonnet-5-5
```

The parser relies on structured outputs, so `--model` must name a model that
supports them. Opus 5.5 can decline a request (`stop_reason: "refusal"`); the
parser reports that as an error rather than retrying on another model, so
every result comes from the model you asked for.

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

Saved scores and parser outputs from past runs are in [`results/`](results/README.md).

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
