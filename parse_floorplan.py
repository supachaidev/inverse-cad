"""parse_floorplan.py — raster floor plan -> Apple-RoomPlan-shaped JSON

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    python parse_floorplan.py path/to/plan.png out/plan
    # writes out/plan.simple.json and out/plan.roomplan.json

The pipeline:
  1. Encode the image, call Claude vision with a JSON schema (structured
     outputs) asking for line-segment walls + parent-wall-keyed
     doors/windows + objects.
  2. Convert that simplified output into a CapturedRoom-shape JSON
     envelope (walls/doors/windows/openings/objects with 4x4 transforms,
     dimensions, identifiers, parent IDs, confidence).
"""

import argparse
import base64
import json
import math
import os
import sys
import uuid
from pathlib import Path

# anthropic is imported lazily inside call_claude() so the geometry converter
# can be unit-tested without the SDK installed.

# ----------------------------------------------------------------------------
# Schema we ask Claude to fill in. Simpler than RoomPlan's 4x4 transforms;
# the conversion step builds those.
# ----------------------------------------------------------------------------

ROOMPLAN_OBJECT_CATEGORIES = [
    "storage", "sofa", "table", "chair", "bed", "refrigerator",
    "oven", "stove", "dishwasher", "washer", "fireplace",
    "sink", "bathtub", "toilet", "stairs", "television",
]

# Structured outputs require additionalProperties: false on every object and do
# not support array length constraints, so [x, z] pairs are described in prose.
POINT_XZ = {"type": "array", "items": {"type": "number"}, "description": "[x, z] in meters"}

FLOOR_PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["walls", "doors", "windows", "openings", "objects", "rooms"],
    "properties": {
        "estimated_scale_note": {
            "type": "string",
            "description": "How scale was estimated (printed dimension, door-width assumption, etc.)",
        },
        "walls": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "start", "end"],
                "properties": {
                    "id": {"type": "string"},
                    "start": POINT_XZ,
                    "end":   POINT_XZ,
                    "height_m":    {"type": "number"},
                    "thickness_m": {"type": "number"},
                    "confidence":  {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "doors": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "wall_id", "position_along_wall_m", "width_m"],
                "properties": {
                    "id":      {"type": "string"},
                    "wall_id": {"type": "string"},
                    "position_along_wall_m": {"type": "number", "description": "Distance from wall start to door center"},
                    "width_m":   {"type": "number"},
                    "height_m":  {"type": "number"},
                    "is_open":   {"type": "boolean"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "windows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "wall_id", "position_along_wall_m", "width_m"],
                "properties": {
                    "id":      {"type": "string"},
                    "wall_id": {"type": "string"},
                    "position_along_wall_m": {"type": "number"},
                    "width_m":      {"type": "number"},
                    "height_m":     {"type": "number"},
                    "sill_height_m": {"type": "number"},
                    "confidence":   {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "openings": {
            "type": "array",
            "description": "Doorless passages (cased openings).",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "wall_id", "position_along_wall_m", "width_m"],
                "properties": {
                    "id":      {"type": "string"},
                    "wall_id": {"type": "string"},
                    "position_along_wall_m": {"type": "number"},
                    "width_m":  {"type": "number"},
                    "height_m": {"type": "number"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "objects": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "category", "center", "rotation_deg", "dimensions_m"],
                "properties": {
                    "id":       {"type": "string"},
                    "category": {"type": "string", "enum": ROOMPLAN_OBJECT_CATEGORIES},
                    "center":       POINT_XZ,
                    "rotation_deg": {"type": "number", "description": "Rotation around Y axis (deg). 0 = facing -Z."},
                    "dimensions_m": {
                        "type": "array", "items": {"type": "number"},
                        "description": "[width, height, depth] in meters"
                    },
                    "room_id":    {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "rooms": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "label"],
                "properties": {
                    "id":    {"type": "string"},
                    "label": {"type": "string", "description": "e.g., living_room, kitchen, bedroom, bathroom"},
                },
            },
        },
    },
}

SYSTEM_PROMPT = """You are an inverse-CAD parser. You receive a 2D raster floor plan image and return a structured JSON representation of it.

Coordinate system:
- Right-handed, Y is up. The floor plan lies in the X-Z plane (Y is wall height).
- Origin (0,0) is the top-left of the visible floor plan area.
- X increases to the right, Z increases downward in the image.
- All coordinates are in meters.

Scale:
- If the plan has printed dimensions, use them.
- Otherwise assume an interior door is 0.9 m wide and back-solve the meters-per-pixel scale from a clearly visible door.
- Always note your scale assumption in estimated_scale_note.

Walls:
- Each wall is one straight line segment from start to end.
- Do not split a single straight wall into multiple segments. Split only at corners.
- Default height 2.5 m, default thickness 0.2 m.

Doors / windows / openings:
- Always reference a parent wall by wall_id.
- position_along_wall_m is the distance from the wall's start point to the door's CENTER.
- Defaults: door height 2.1 m, window height 1.2 m with sill_height 0.9 m, opening height 2.1 m.

Objects (furniture / fixtures):
- Use only the 16 RoomPlan categories the schema permits.
- center is [x, z] in meters; rotation_deg is rotation around the Y axis (0 = facing -Z).
- dimensions_m is the object's local [width, height, depth] bounding box.

Be thorough but conservative: only emit what you can actually see. Use confidence "low" for anything you are uncertain about. Do not invent rooms, doors, or furniture.
"""

# ----------------------------------------------------------------------------
# RoomPlan envelope construction
# ----------------------------------------------------------------------------

def _cross(a, b):
    return [a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0]]

def _transform_from_basis(right, up, forward, position):
    # 4x4 column-major; outer list = columns, inner list = column entries (xyzw).
    return [
        [right[0],   right[1],   right[2],   0.0],
        [up[0],      up[1],      up[2],      0.0],
        [forward[0], forward[1], forward[2], 0.0],
        [position[0], position[1], position[2], 1.0],
    ]

def wall_transform(start, end, height, thickness):
    cx = (start[0] + end[0]) / 2.0
    cz = (start[1] + end[1]) / 2.0
    cy = height / 2.0
    dx = end[0] - start[0]
    dz = end[1] - start[1]
    length = math.hypot(dx, dz) or 1e-6
    right   = [dx / length, 0.0, dz / length]
    up      = [0.0, 1.0, 0.0]
    forward = _cross(right, up)
    return _transform_from_basis(right, up, forward, [cx, cy, cz]), [length, height, thickness]

def opening_transform(parent_start, parent_end, position_along_wall_m, height, width, thickness, vertical_offset_m=0.0):
    dx = parent_end[0] - parent_start[0]
    dz = parent_end[1] - parent_start[1]
    L = math.hypot(dx, dz) or 1e-6
    rx, rz = dx / L, dz / L
    right   = [rx, 0.0, rz]
    up      = [0.0, 1.0, 0.0]
    forward = _cross(right, up)
    cx = parent_start[0] + rx * position_along_wall_m
    cz = parent_start[1] + rz * position_along_wall_m
    cy = vertical_offset_m + height / 2.0
    return _transform_from_basis(right, up, forward, [cx, cy, cz]), [width, height, thickness]

def object_transform(center, rotation_deg, dims):
    cx, cz = center
    cy = dims[1] / 2.0
    theta = math.radians(rotation_deg)
    # Rotate the local frame around Y. Right-handed.
    right   = [ math.cos(theta), 0.0, -math.sin(theta)]
    up      = [0.0, 1.0, 0.0]
    forward = [ math.sin(theta), 0.0,  math.cos(theta)]
    return _transform_from_basis(right, up, forward, [cx, cy, cz]), list(dims)

def _new_uuid():
    return str(uuid.uuid4())

def to_roomplan(simple):
    wall_uuid = {w["id"]: _new_uuid() for w in simple.get("walls", [])}
    wall_geom = {}  # local_id -> (start, end, height, thickness)

    walls_out = []
    for w in simple.get("walls", []):
        h = w.get("height_m", 2.5)
        t = w.get("thickness_m", 0.2)
        T, dims = wall_transform(w["start"], w["end"], h, t)
        wall_geom[w["id"]] = (w["start"], w["end"], h, t)
        walls_out.append({
            "identifier": wall_uuid[w["id"]],
            "category": "wall",
            "confidence": w.get("confidence", "medium"),
            "transform": T,
            "dimensions": dims,
            "parentIdentifier": None,
            "polygonCorners": None,
        })

    def emit_opening(o, kind, default_height=2.1, default_sill=0.0):
        wall_id = o["wall_id"]
        if wall_id not in wall_geom:
            sys.stderr.write(f"  warn: {kind} {o.get('id')} references unknown wall {wall_id}; skipping\n")
            return None
        ps, pe, ph, pt = wall_geom[wall_id]
        h = o.get("height_m", default_height)
        w = o["width_m"]
        sill = o.get("sill_height_m", default_sill)
        T, dims = opening_transform(ps, pe, o["position_along_wall_m"], h, w, pt, sill)
        ent = {
            "identifier": _new_uuid(),
            "confidence": o.get("confidence", "medium"),
            "transform": T,
            "dimensions": dims,
            "parentIdentifier": wall_uuid[wall_id],
            "polygonCorners": None,
        }
        if kind == "door":
            ent["category"] = {"type": "door", "isOpen": o.get("is_open", False)}
        else:
            ent["category"] = kind
        return ent

    doors_out    = [d for d in (emit_opening(o, "door") for o in simple.get("doors", [])) if d]
    windows_out  = [d for d in (emit_opening(o, "window", default_height=1.2, default_sill=0.9) for o in simple.get("windows", [])) if d]
    openings_out = [d for d in (emit_opening(o, "opening") for o in simple.get("openings", [])) if d]

    objects_out = []
    for ob in simple.get("objects", []):
        T, dims = object_transform(ob["center"], ob.get("rotation_deg", 0.0), ob["dimensions_m"])
        objects_out.append({
            "identifier": _new_uuid(),
            "category": ob["category"],
            "confidence": ob.get("confidence", "medium"),
            "transform": T,
            "dimensions": dims,
            "parentIdentifier": None,
            "polygonCorners": None,
        })

    return {
        "walls": walls_out,
        "doors": doors_out,
        "windows": windows_out,
        "openings": openings_out,
        "objects": objects_out,
        "floors": [],
        "_meta": {
            "scale_note": simple.get("estimated_scale_note", ""),
            "rooms": simple.get("rooms", []),
        },
    }

# ----------------------------------------------------------------------------
# Claude vision call
# ----------------------------------------------------------------------------

DEFAULT_MODEL = "claude-opus-5-5"
# Opus 5.5 always thinks and defaults to medium effort. Floor plans are dense
# technical drawings, which it reads more accurately at higher effort.
EFFORT = "high"
# Thinking counts toward max_tokens even though its text is not returned.
MAX_TOKENS = 64000

def _encode_image(path):
    ext = Path(path).suffix.lower().lstrip(".")
    if ext == "jpg":
        ext = "jpeg"
    if ext not in ("jpeg", "png", "gif", "webp"):
        raise ValueError(f"Unsupported image extension: .{ext}")
    with open(path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("ascii")
    return f"image/{ext}", data

def call_claude(image_path, model=DEFAULT_MODEL):
    media_type, b64 = _encode_image(image_path)
    return call_claude_b64(media_type, b64, model)

def call_claude_b64(media_type, b64, model=DEFAULT_MODEL):
    """Parse an already-encoded image (used by server.py for browser uploads)."""
    try:
        import anthropic
    except ImportError:
        sys.stderr.write("Install dependencies first: pip install -r requirements.txt\n")
        sys.exit(1)
    client = anthropic.Anthropic()
    # Streamed so a long thinking phase cannot run into the SDK's HTTP timeout.
    with client.messages.stream(
        model=model,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        output_config={
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": FLOOR_PLAN_SCHEMA},
        },
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}},
                {"type": "text", "text": "Parse this floor plan."},
            ],
        }],
    ) as stream:
        msg = stream.get_final_message()

    usage = msg.usage
    sys.stderr.write(f"  {msg.model}: {usage.input_tokens} input / {usage.output_tokens} output tokens\n")

    if msg.stop_reason == "refusal":
        details = getattr(msg, "stop_details", None)
        category = getattr(details, "category", None) or "unspecified"
        raise RuntimeError(f"{model} declined to parse this image (category: {category}).")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError(f"The response was cut off at {MAX_TOKENS} tokens before the floor plan was complete.")
    text = next((block.text for block in msg.content if block.type == "text"), None)
    if text is None:
        raise RuntimeError(f"Claude returned no floor plan. stop_reason={msg.stop_reason}")
    return json.loads(text)

# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", help="Path to floor plan image (PNG/JPEG)")
    ap.add_argument("output", help="Output base path; .simple.json and .roomplan.json are written")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    args = ap.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.stderr.write("ANTHROPIC_API_KEY env var is required.\n")
        sys.exit(2)

    print(f"[1/3] Calling {args.model} on {args.image} ...", file=sys.stderr)
    simple = call_claude(args.image, args.model)

    out_base = Path(args.output)
    if out_base.suffix.lower() == ".json":
        out_base = out_base.with_suffix("")
    out_base.parent.mkdir(parents=True, exist_ok=True)
    simple_path = str(out_base) + ".simple.json"
    rp_path     = str(out_base) + ".roomplan.json"

    print(f"[2/3] Writing simplified output -> {simple_path}", file=sys.stderr)
    with open(simple_path, "w") as f:
        json.dump(simple, f, indent=2)

    print(f"[3/3] Building RoomPlan envelope -> {rp_path}", file=sys.stderr)
    rp = to_roomplan(simple)
    with open(rp_path, "w") as f:
        json.dump(rp, f, indent=2)

    print(
        f"\nDone. walls={len(rp['walls'])} doors={len(rp['doors'])} "
        f"windows={len(rp['windows'])} openings={len(rp['openings'])} "
        f"objects={len(rp['objects'])}",
        file=sys.stderr,
    )

if __name__ == "__main__":
    main()
