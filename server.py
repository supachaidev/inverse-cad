"""server.py — local web app for the inverse-CAD pipeline.

Serves viewer/index.html and exposes POST /api/parse, which runs an uploaded
floor plan image through parse_floorplan (Claude vision -> RoomPlan JSON).

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    python server.py                 # then open http://127.0.0.1:8000
"""

import argparse
import base64
import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import anthropic
except ImportError:
    sys.exit("Install dependencies first: pip install -r requirements.txt")

import parse_floorplan as pf

VIEWER = Path(__file__).parent / "viewer" / "index.html"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # Claude API per-image limit


def sniff_media_type(data):
    """Identify the image by its magic bytes; the client's Content-Type is not trusted."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def describe_failure(exc):
    """Map a parse failure to (http_status, message shown in the UI)."""
    if isinstance(exc, anthropic.AuthenticationError):
        return 502, "The Anthropic API rejected the credentials. Check ANTHROPIC_API_KEY and restart the server."
    if isinstance(exc, anthropic.RateLimitError):
        return 429, "Rate limited by the Anthropic API. Wait a moment and try again."
    if isinstance(exc, anthropic.APIStatusError):
        return 502, f"Anthropic API error ({exc.status_code}): {exc.message}"
    if isinstance(exc, anthropic.APIConnectionError):
        return 502, "Could not reach the Anthropic API. Check your network connection."
    return 500, f"Could not parse the floor plan: {exc}"


class Handler(BaseHTTPRequestHandler):
    model = pf.DEFAULT_MODEL

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, VIEWER.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/health":
            self._send_json(200, {"ok": True, "model": self.model})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/parse":
            return self._send_json(404, {"error": "Not found"})

        # Each parse spends API credits, so refuse requests made by other sites
        # the user happens to have open.
        origin = self.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
            return self._send_json(403, {"error": "Cross-origin requests are not allowed"})

        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._send_json(411, {"error": "Content-Length is required"})
        if length > MAX_UPLOAD_BYTES:
            return self._send_json(413, {"error": "Image is larger than 5 MB"})

        data = self.rfile.read(length)
        media_type = sniff_media_type(data)
        if media_type is None:
            return self._send_json(415, {"error": "Unsupported image. Use PNG, JPEG, WebP or GIF."})

        try:
            b64 = base64.standard_b64encode(data).decode("ascii")
            roomplan = pf.to_roomplan(pf.call_claude_b64(media_type, b64, self.model))
        except Exception as exc:
            traceback.print_exc()
            status, message = describe_failure(exc)
            return self._send_json(status, {"error": message})
        self._send_json(200, roomplan)


def main():
    ap = argparse.ArgumentParser(description="Serve the viewer and parse uploaded floor plan images.")
    ap.add_argument("--host", default="127.0.0.1", help="Interface to bind (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    ap.add_argument("--model", default=pf.DEFAULT_MODEL, help=f"Claude model (default: {pf.DEFAULT_MODEL})")
    args = ap.parse_args()

    Handler.model = args.model
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Floor Plan 3D Engine: http://{args.host}:{args.port}  (model: {args.model})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
