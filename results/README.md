# Evaluation results

Saved outputs behind the CubiCasa5K comparison. Each folder holds:

- `eval.csv` — per-plan scores written by `eval_cubicasa.py`
- `parser/<sample_id>.simple.json` — the model's raw output for each plan

| Folder | Model | Run | How the model was called |
|---|---|---|---|
| `claude-sonnet-4-6/` | `claude-sonnet-4-6` (the script default at the time; the run did not record it) | May 2026 | Forced tool call, no thinking |
| `claude-opus-5-5/` | `claude-opus-5-5` | 27 Nov 2026, commit `45501e2` | Structured outputs, thinking at `high` effort |

Both runs cover the same plans: the first 50 of the CubiCasa5K test split,
with the 13 multi-floor plans skipped, leaving 37 scored. The Sonnet folder
also holds parser output for those 13 skipped plans.

| Mean over 37 plans | Sonnet 4.6 | Opus 5.5 |
|---|---|---|
| Wall IoU | 0.159 | 0.447 |
| Wall precision | 0.298 | 0.648 |
| Wall recall | 0.263 | 0.469 |

The runs differ in more than the model (see the last column above), so the
gap cannot be attributed to the model alone.

## Re-scoring

Scores can be recomputed from the saved parser output without any API calls.
With the dataset in `data/cubicasa5k`:

```bash
python eval_cubicasa.py \
    --root data/cubicasa5k \
    --samples-file data/cubicasa5k/test.txt \
    --out-dir results/claude-opus-5-5 \
    --limit 50 --skip-multifloor
```

This rewrites `eval.csv` (identical to the saved one) and builds the
comparison images in `panels/`, which is git-ignored because the images
contain dataset floor plans.
