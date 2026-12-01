# Inverse-CAD: Raster Floor Plan → RoomPlan JSON

Four pieces:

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

## For SCG: run it with a coding agent

You do not have to follow the rest of this README by hand. Open a coding agent
that can run commands on your computer (Claude Code or a similar tool), copy
one of the prompts below into it, and the agent reads this README and does the
steps for you. Start with prompt 1; after that, use whichever prompt matches
the job. Replace the parts in `<ANGLE BRACKETS>` before sending.

### Before the first prompt

- **An Anthropic API key from SCG's own account.** Set it in the terminal
  before you start the agent, so the key never has to be typed into the chat:

  ```bash
  export ANTHROPIC_API_KEY=sk-ant-...
  ```

- **Python 3** (the project was developed on 3.12). **Node.js** is needed only
  for prompt 3 (developed on Node 24).
- The commands in this README are written for macOS and Linux. On Windows,
  tell the agent so in the prompt, or run it inside WSL.

Three things to know before you rely on it:

- **Cost.** Each floor plan is one API call, about $0.13 on the default model
  (see [Model](#model)).
- **Where the images go.** Every floor plan you parse is sent to the Anthropic
  API. Check that this is allowed for the plans you use.
- **Accuracy.** On the 37 benchmark plans in [`results/`](results/README.md),
  the walls the default model drew overlapped the true walls with a mean IoU of
  0.447. Treat the output as a first draft for a person to correct, not as a
  measured drawing. The known gaps are listed under
  [What this prototype does NOT do](#what-this-prototype-does-not-do).

This repository contains no credentials. Use SCG's own API key and, for
prompt 3, SCG's own Cloudflare account.

### Prompt 1: set it up and open the web app

```text
Clone https://github.com/supachaidev/inverse-cad and read its README.md.
Set the project up following the "Setup" section, then start the web app
from "Run the web app" and leave it running in the background.

Before you tell me it works, check two things: that
http://127.0.0.1:8000/api/health answers, and that ANTHROPIC_API_KEY is set
in the environment the server runs in. Check only whether the key is set;
do not print it. If it is missing, stop and tell me how to set it. Do not
ask me to paste the key into this chat and do not write it into any file.

Do not parse a floor plan yourself: each parse spends API credits. When the
server is running, give me the URL to open and tell me how to stop it.
```

Then open the URL and drop a floor plan image onto the page. To see the viewer
without spending anything, drop `tests/fixtures/synthetic.roomplan.json` on it
instead.

If you already have the folder, start the agent inside it and replace the
first line of the prompt with `Read README.md in this repository.`

### Prompt 2: convert a folder of floor plans

```text
Read README.md in this repository. I have floor plan images in <FOLDER>.
Convert each one to RoomPlan JSON with parse_floorplan.py, writing the
results into out/ under the same name as the image.

Each image is one paid API call, about $0.13 on the default model. Run one
image first, show me the token counts it printed and how many walls, doors,
windows and objects it found, and wait for my go-ahead before running the
rest. Skip any image that already has a .roomplan.json in out/, so that
running this again does not pay twice.

The command-line parser accepts PNG, JPEG, WebP and GIF, and unlike the web
app it does not shrink large images. If an image is over 3.5 MB or 2576 px
on its long edge, make a smaller copy and parse the copy. List files in
other formats (PDF, DWG) instead of converting them.

When you finish, give me a table with one row per file: the file name,
whether it succeeded or the error, and the counts.
```

Drop any of the resulting `.roomplan.json` files onto the web app to check it
in 3D.

### Prompt 3: put the web app online for the team

```text
Read README.md in this repository, then deploy the web app to our
Cloudflare account following the "Deploy to Cloudflare" section.

I will run the sign-in and secret steps myself. Tell me when to run
`npx wrangler login` and each `npx wrangler secret put` command, and wait
until I say it is done. Never ask me for the API key or the site password
in this chat.

Run `npm run typecheck` before deploying. After deploying, request the
site without a password and confirm it answers 401. Then give me the URL,
the username from wrangler.jsonc, and a reminder of the CPU-time note in
the README about the Workers Free plan.
```

Anyone with the URL, the username and the password can then use the web app,
and every parse they run is billed to the API key you stored.

### Prompt 4: change what it extracts or produces

```text
Read README.md, parse_floorplan.py and worker/roomplan.ts in this
repository. I want this change: <DESCRIBE THE CHANGE, for example "also
report each room's area in square metres" or "add columns as a new kind of
element">.

The schema, prompt and geometry exist twice, in parse_floorplan.py and in
worker/roomplan.ts. Change both so they behave the same. If the shape of
the output changes, update viewer/index.html and the "Output schema"
section of README.md to match.

Before editing, tell me your plan and which files it touches. Check what
you can without an API call, using tests/fixtures/synthetic.roomplan.json
and the viewer, and ask me before running a real parse.
```

### Prompt 5: try a newer or cheaper model

```text
Read README.md and results/README.md in this repository. I want to know
how <MODEL ID> compares with the saved results.

1. Download the CubiCasa5K dataset as the README describes (about 5.5 GB).
2. Re-score results/claude-opus-5-5 as described under "Re-scoring" and
   confirm eval.csv comes out unchanged. This costs nothing.
3. Tell me the expected cost of running the same plans (the first 50 of
   the test split with --skip-multifloor, 37 scored plans) on <MODEL ID>,
   and wait for my go-ahead.
4. Run it with --model <MODEL ID> into a new folder under out/, then show
   me mean wall IoU, precision and recall next to the table in
   results/README.md.

Do not change the default model. If the model is better, tell me which
lines to change (DEFAULT_MODEL in parse_floorplan.py and MODEL in
wrangler.jsonc) and let me decide.
```

The model must support structured outputs (see [Model](#model)).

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
