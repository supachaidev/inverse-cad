// Port of the schema, prompt and RoomPlan conversion in parse_floorplan.py.
// The Python file stays the reference (the eval pipeline uses it); keep the two
// in step when either changes.

export const ROOMPLAN_OBJECT_CATEGORIES = [
  "storage", "sofa", "table", "chair", "bed", "refrigerator",
  "oven", "stove", "dishwasher", "washer", "fireplace",
  "sink", "bathtub", "toilet", "stairs", "television",
];

// Structured outputs require additionalProperties: false on every object and do
// not support array length constraints, so [x, z] pairs are described in prose.
const POINT_XZ = { type: "array", items: { type: "number" }, description: "[x, z] in meters" };
const CONFIDENCE = { type: "string", enum: ["low", "medium", "high"] };

export const FLOOR_PLAN_SCHEMA = {
  type: "object",
  additionalProperties: false,
  required: ["walls", "doors", "windows", "openings", "objects", "rooms"],
  properties: {
    estimated_scale_note: {
      type: "string",
      description: "How scale was estimated (printed dimension, door-width assumption, etc.)",
    },
    walls: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "start", "end"],
        properties: {
          id: { type: "string" },
          start: POINT_XZ,
          end: POINT_XZ,
          height_m: { type: "number" },
          thickness_m: { type: "number" },
          confidence: CONFIDENCE,
        },
      },
    },
    doors: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "wall_id", "position_along_wall_m", "width_m"],
        properties: {
          id: { type: "string" },
          wall_id: { type: "string" },
          position_along_wall_m: { type: "number", description: "Distance from wall start to door center" },
          width_m: { type: "number" },
          height_m: { type: "number" },
          is_open: { type: "boolean" },
          confidence: CONFIDENCE,
        },
      },
    },
    windows: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "wall_id", "position_along_wall_m", "width_m"],
        properties: {
          id: { type: "string" },
          wall_id: { type: "string" },
          position_along_wall_m: { type: "number" },
          width_m: { type: "number" },
          height_m: { type: "number" },
          sill_height_m: { type: "number" },
          confidence: CONFIDENCE,
        },
      },
    },
    openings: {
      type: "array",
      description: "Doorless passages (cased openings).",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "wall_id", "position_along_wall_m", "width_m"],
        properties: {
          id: { type: "string" },
          wall_id: { type: "string" },
          position_along_wall_m: { type: "number" },
          width_m: { type: "number" },
          height_m: { type: "number" },
          confidence: CONFIDENCE,
        },
      },
    },
    objects: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "category", "center", "rotation_deg", "dimensions_m"],
        properties: {
          id: { type: "string" },
          category: { type: "string", enum: ROOMPLAN_OBJECT_CATEGORIES },
          center: POINT_XZ,
          rotation_deg: { type: "number", description: "Rotation around Y axis (deg). 0 = facing -Z." },
          dimensions_m: {
            type: "array", items: { type: "number" },
            description: "[width, height, depth] in meters",
          },
          room_id: { type: "string" },
          confidence: CONFIDENCE,
        },
      },
    },
    rooms: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["id", "label"],
        properties: {
          id: { type: "string" },
          label: { type: "string", description: "e.g., living_room, kitchen, bedroom, bathroom" },
        },
      },
    },
  },
};

export const SYSTEM_PROMPT = `You are an inverse-CAD parser. You receive a 2D raster floor plan image and return a structured JSON representation of it.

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
`;

// ----------------------------------------------------------------------------
// What the model returns (FLOOR_PLAN_SCHEMA) and what the viewer reads
// ----------------------------------------------------------------------------

type Confidence = "low" | "medium" | "high";
type Vec3 = [number, number, number];

interface SimpleWall {
  id: string;
  start: number[];
  end: number[];
  height_m?: number;
  thickness_m?: number;
  confidence?: Confidence;
}

interface SimpleOpening {
  id: string;
  wall_id: string;
  position_along_wall_m: number;
  width_m: number;
  height_m?: number;
  sill_height_m?: number;
  is_open?: boolean;
  confidence?: Confidence;
}

interface SimpleObject {
  id: string;
  category: string;
  center: number[];
  rotation_deg?: number;
  dimensions_m: number[];
  room_id?: string;
  confidence?: Confidence;
}

export interface SimplePlan {
  estimated_scale_note?: string;
  walls?: SimpleWall[];
  doors?: SimpleOpening[];
  windows?: SimpleOpening[];
  openings?: SimpleOpening[];
  objects?: SimpleObject[];
  rooms?: { id: string; label: string }[];
}

interface Entity {
  identifier: string;
  category: string | { type: "door"; isOpen: boolean };
  confidence: Confidence;
  transform: number[][];
  dimensions: number[];
  parentIdentifier: string | null;
  polygonCorners: null;
}

// ----------------------------------------------------------------------------
// RoomPlan envelope construction
// ----------------------------------------------------------------------------

const UP: Vec3 = [0, 1, 0];

function cross(a: Vec3, b: Vec3): Vec3 {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}

// 4x4 column-major; outer array = columns, inner array = column entries (xyzw).
function transformFromBasis(right: Vec3, up: Vec3, forward: Vec3, position: Vec3): number[][] {
  return [[...right, 0], [...up, 0], [...forward, 0], [...position, 1]];
}

function wallTransform(start: number[], end: number[], height: number, thickness: number) {
  const dx = end[0] - start[0];
  const dz = end[1] - start[1];
  const length = Math.hypot(dx, dz) || 1e-6;
  const right: Vec3 = [dx / length, 0, dz / length];
  const center: Vec3 = [(start[0] + end[0]) / 2, height / 2, (start[1] + end[1]) / 2];
  return {
    transform: transformFromBasis(right, UP, cross(right, UP), center),
    dimensions: [length, height, thickness],
  };
}

function openingTransform(
  parentStart: number[], parentEnd: number[], positionAlongWall: number,
  height: number, width: number, thickness: number, verticalOffset: number,
) {
  const dx = parentEnd[0] - parentStart[0];
  const dz = parentEnd[1] - parentStart[1];
  const length = Math.hypot(dx, dz) || 1e-6;
  const rx = dx / length;
  const rz = dz / length;
  const right: Vec3 = [rx, 0, rz];
  const center: Vec3 = [
    parentStart[0] + rx * positionAlongWall,
    verticalOffset + height / 2,
    parentStart[1] + rz * positionAlongWall,
  ];
  return {
    transform: transformFromBasis(right, UP, cross(right, UP), center),
    dimensions: [width, height, thickness],
  };
}

function objectTransform(center: number[], rotationDeg: number, dims: number[]) {
  const theta = (rotationDeg * Math.PI) / 180;
  // Rotate the local frame around Y. Right-handed.
  const right: Vec3 = [Math.cos(theta), 0, -Math.sin(theta)];
  const forward: Vec3 = [Math.sin(theta), 0, Math.cos(theta)];
  return {
    transform: transformFromBasis(right, UP, forward, [center[0], dims[1] / 2, center[1]]),
    dimensions: [...dims],
  };
}

export function toRoomplan(simple: SimplePlan) {
  const wallUuid = new Map<string, string>();
  const wallGeom = new Map<string, { start: number[]; end: number[]; thickness: number }>();

  // A repeated wall id keeps one identifier, and openings attach to the last
  // wall that used it, as in the Python dicts.
  for (const w of simple.walls ?? []) wallUuid.set(w.id, crypto.randomUUID());

  const walls: Entity[] = (simple.walls ?? []).map((w) => {
    const height = w.height_m ?? 2.5;
    const thickness = w.thickness_m ?? 0.2;
    wallGeom.set(w.id, { start: w.start, end: w.end, thickness });
    return {
      identifier: wallUuid.get(w.id)!,
      category: "wall",
      confidence: w.confidence ?? "medium",
      ...wallTransform(w.start, w.end, height, thickness),
      parentIdentifier: null,
      polygonCorners: null,
    };
  });

  function emitOpenings(
    items: SimpleOpening[] | undefined, kind: "door" | "window" | "opening",
    defaultHeight: number, defaultSill: number,
  ): Entity[] {
    const out: Entity[] = [];
    for (const o of items ?? []) {
      const parent = wallGeom.get(o.wall_id);
      if (!parent) {
        console.warn(`${kind} ${o.id} references unknown wall ${o.wall_id}; skipping`);
        continue;
      }
      out.push({
        identifier: crypto.randomUUID(),
        category: kind === "door" ? { type: "door", isOpen: o.is_open ?? false } : kind,
        confidence: o.confidence ?? "medium",
        ...openingTransform(
          parent.start, parent.end, o.position_along_wall_m,
          o.height_m ?? defaultHeight, o.width_m, parent.thickness, o.sill_height_m ?? defaultSill,
        ),
        parentIdentifier: wallUuid.get(o.wall_id)!,
        polygonCorners: null,
      });
    }
    return out;
  }

  const objects: Entity[] = (simple.objects ?? []).map((ob) => ({
    identifier: crypto.randomUUID(),
    category: ob.category,
    confidence: ob.confidence ?? "medium",
    ...objectTransform(ob.center, ob.rotation_deg ?? 0, ob.dimensions_m),
    parentIdentifier: null,
    polygonCorners: null,
  }));

  return {
    walls,
    doors: emitOpenings(simple.doors, "door", 2.1, 0),
    windows: emitOpenings(simple.windows, "window", 1.2, 0.9),
    openings: emitOpenings(simple.openings, "opening", 2.1, 0),
    objects,
    floors: [],
    _meta: {
      scale_note: simple.estimated_scale_note ?? "",
      rooms: simple.rooms ?? [],
    },
  };
}
