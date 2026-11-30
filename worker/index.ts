// Cloudflare Worker for the inverse-CAD web app: the deployed counterpart of
// server.py. It serves viewer/ from static assets and handles /api/*, all
// behind one shared password, because every parse spends API credits.

import Anthropic from "@anthropic-ai/sdk";
import { Buffer } from "node:buffer";
import { FLOOR_PLAN_SCHEMA, SYSTEM_PROMPT, toRoomplan, type SimplePlan } from "./roomplan";

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024; // Claude API per-image limit
// Opus 5.5 always thinks and defaults to medium effort. Floor plans are dense
// technical drawings, which it reads more accurately at higher effort.
const EFFORT = "high";
// Thinking counts toward max_tokens even though its text is not returned.
const MAX_TOKENS = 64000;

type ImageMediaType = "image/png" | "image/jpeg" | "image/gif" | "image/webp";

/** A parse failure whose message is safe to show in the UI. */
class ParseError extends Error {}

function json(status: number, payload: unknown): Response {
  return Response.json(payload, { status, headers: { "Cache-Control": "no-store" } });
}

/** Identify the image by its magic bytes; the client's Content-Type is not trusted. */
function sniffMediaType(data: Uint8Array): ImageMediaType | null {
  const startsWith = (bytes: number[], offset = 0) => bytes.every((b, i) => data[offset + i] === b);
  if (startsWith([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return "image/png";
  if (startsWith([0xff, 0xd8, 0xff])) return "image/jpeg";
  if (startsWith([0x47, 0x49, 0x46, 0x38, 0x37, 0x61]) || startsWith([0x47, 0x49, 0x46, 0x38, 0x39, 0x61])) return "image/gif";
  if (startsWith([0x52, 0x49, 0x46, 0x46]) && startsWith([0x57, 0x45, 0x42, 0x50], 8)) return "image/webp";
  return null;
}

/** Map a parse failure to the HTTP status and message shown in the UI. */
function describeFailure(err: unknown): { status: number; message: string } {
  if (err instanceof Anthropic.AuthenticationError) {
    return { status: 502, message: "The Anthropic API rejected the credentials. Check the ANTHROPIC_API_KEY secret." };
  }
  if (err instanceof Anthropic.RateLimitError) {
    return { status: 429, message: "Rate limited by the Anthropic API. Wait a moment and try again." };
  }
  // In the TypeScript SDK APIConnectionError extends APIError, so it is checked first.
  if (err instanceof Anthropic.APIConnectionError) {
    return { status: 502, message: "Could not reach the Anthropic API. Try again in a moment." };
  }
  if (err instanceof Anthropic.APIError) {
    return { status: 502, message: `Anthropic API error (${err.status}): ${err.message}` };
  }
  if (err instanceof ParseError) {
    return { status: 500, message: `Could not parse the floor plan: ${err.message}` };
  }
  return { status: 500, message: "Could not parse the floor plan: unexpected server error." };
}

async function callClaude(env: Env, mediaType: ImageMediaType, b64: string): Promise<SimplePlan> {
  const client = new Anthropic({ apiKey: env.ANTHROPIC_API_KEY });
  // Streamed so a long thinking phase cannot run into an HTTP timeout.
  const msg = await client.messages
    .stream({
      model: env.MODEL,
      max_tokens: MAX_TOKENS,
      system: SYSTEM_PROMPT,
      output_config: {
        effort: EFFORT,
        format: { type: "json_schema", schema: FLOOR_PLAN_SCHEMA },
      },
      messages: [{
        role: "user",
        content: [
          { type: "image", source: { type: "base64", media_type: mediaType, data: b64 } },
          { type: "text", text: "Parse this floor plan." },
        ],
      }],
    })
    .finalMessage();

  console.log(JSON.stringify({
    event: "parse",
    model: msg.model,
    stop_reason: msg.stop_reason,
    input_tokens: msg.usage.input_tokens,
    output_tokens: msg.usage.output_tokens,
  }));

  // A refusal is reported rather than retried on another model, so every
  // result comes from the model that was asked for.
  if (msg.stop_reason === "refusal") {
    throw new ParseError(`${env.MODEL} declined to parse this image (category: ${msg.stop_details?.category ?? "unspecified"}).`);
  }
  if (msg.stop_reason === "max_tokens") {
    throw new ParseError(`The response was cut off at ${MAX_TOKENS} tokens before the floor plan was complete.`);
  }
  const text = msg.content.find((block) => block.type === "text")?.text;
  if (text === undefined) {
    throw new ParseError(`Claude returned no floor plan. stop_reason=${msg.stop_reason}`);
  }
  return JSON.parse(text) as SimplePlan;
}

async function handleParse(request: Request, env: Env): Promise<Response> {
  // Each parse spends API credits, so refuse requests made by other sites
  // the user happens to have open.
  const origin = request.headers.get("Origin");
  if (origin && origin.split("://").pop() !== new URL(request.url).host) {
    return json(403, { error: "Cross-origin requests are not allowed" });
  }

  const length = Number.parseInt(request.headers.get("Content-Length") ?? "", 10);
  if (Number.isNaN(length)) return json(411, { error: "Content-Length is required" });
  if (length > MAX_UPLOAD_BYTES) return json(413, { error: "Image is larger than 5 MB" });

  const data = new Uint8Array(await request.arrayBuffer());
  if (data.byteLength > MAX_UPLOAD_BYTES) return json(413, { error: "Image is larger than 5 MB" });
  const mediaType = sniffMediaType(data);
  if (mediaType === null) {
    return json(415, { error: "Unsupported image. Use PNG, JPEG, WebP or GIF." });
  }

  try {
    const b64 = Buffer.from(data.buffer, data.byteOffset, data.byteLength).toString("base64");
    return json(200, toRoomplan(await callClaude(env, mediaType, b64)));
  } catch (err) {
    console.error(JSON.stringify({
      event: "parse_failed",
      error: err instanceof Error ? `${err.name}: ${err.message}` : String(err),
    }));
    const { status, message } = describeFailure(err);
    return json(status, { error: message });
  }
}

/** HTTP Basic check against SITE_USER and the SITE_PASSWORD secret. */
async function isAuthorized(request: Request, env: Env): Promise<boolean> {
  const [scheme, encoded] = (request.headers.get("Authorization") ?? "").split(" ");
  if (scheme !== "Basic" || !encoded) return false;
  const given = Buffer.from(encoded, "base64").toString("utf8");
  // Hashing gives both sides the same length, which timingSafeEqual requires.
  const encoder = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(given)),
    crypto.subtle.digest("SHA-256", encoder.encode(`${env.SITE_USER}:${env.SITE_PASSWORD}`)),
  ]);
  return crypto.subtle.timingSafeEqual(a, b);
}

export default {
  async fetch(request, env): Promise<Response> {
    if (!env.SITE_PASSWORD) {
      return json(503, { error: "The SITE_PASSWORD secret is not set, so the site is locked." });
    }
    if (!(await isAuthorized(request, env))) {
      return new Response("Sign in to use the Floor Plan 3D Engine.", {
        status: 401,
        headers: {
          "WWW-Authenticate": 'Basic realm="Floor Plan 3D Engine", charset="UTF-8"',
          "Cache-Control": "no-store",
        },
      });
    }

    const { pathname } = new URL(request.url);
    if (!pathname.startsWith("/api/")) return env.ASSETS.fetch(request);
    if (pathname === "/api/health" && request.method === "GET") {
      return json(200, { ok: true, model: env.MODEL });
    }
    if (pathname === "/api/parse" && request.method === "POST") {
      return handleParse(request, env);
    }
    return json(404, { error: "Not found" });
  },
} satisfies ExportedHandler<Env>;
