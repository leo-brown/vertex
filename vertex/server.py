"""Vertex HTTP service. Run with python3 -m vertex."""
from __future__ import annotations

import argparse
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import shutil
import sys
from typing import Any
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
import webbrowser

from .catalog import Catalog, CatalogError, ID_RE, MAX_JSON_BYTES, safe_relative
from .uploads import MAX_UPLOAD_BYTES, import_project


APP_NAME = "vertex"
APP_VERSION = 1
MIME_TYPES = {".stl": "model/stl", ".step": "model/step", ".stp": "model/step",
              ".md": "text/plain; charset=utf-8", ".json": "application/json; charset=utf-8",
              ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
              ".py": "text/plain; charset=utf-8", ".scad": "text/plain; charset=utf-8"}


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], catalog: Catalog, static_root: Path | None = None,
                 public_origin: str | None = None):
        self.catalog = catalog
        self.static_root = (static_root or Path(__file__).resolve().parent / "static").resolve()
        self.public_origin = public_origin.rstrip("/") if public_origin else None
        super().__init__(address, ViewerHandler)


class ViewerHandler(BaseHTTPRequestHandler):
    server: ViewerServer

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[viewer] {self.address_string()} {format % args}\n")

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; worker-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        super().end_headers()

    def json_response(self, value: Any, status: int = 200, *, head: bool = False) -> None:
        body = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _allowed_host(self) -> bool:
        try:
            host = urlsplit("//" + self.headers.get("Host", ""))
            return (host.hostname in ("127.0.0.1", "localhost") and host.username is None
                    and host.port == self.server.server_port)
        except ValueError:
            return False

    def serve_file(self, path: Path, *, head: bool, asset: bool = False) -> None:
        try:
            handle = path.open("rb")
        except OSError as exc:
            raise CatalogError("Cannot open local file", 404) from exc
        with handle:
            info = path.stat()
            etag = f'"{info.st_mtime_ns:x}-{info.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            content_type = MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            if asset and content_type.split(";")[0] not in (
                    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
                    "application/pdf", "application/json", "text/plain", "model/stl", "model/step"):
                self.send_header("Content-Disposition", "attachment")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(info.st_size))
            self.send_header("Last-Modified", formatdate(info.st_mtime, usegmt=True))
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if not head:
                shutil.copyfileobj(handle, self.wfile)

    def dispatch(self, *, head: bool = False) -> None:
        try:
            if not self._allowed_host():
                raise CatalogError("Use this viewer through its localhost address", 403)
            path = unquote(urlsplit(self.path).path)
            if path == "/api/health":
                self.json_response({"app": APP_NAME, "version": APP_VERSION,
                                    "root": str(self.server.catalog.root)}, head=head)
            elif path == "/api/library":
                self.json_response(self.server.catalog.library(), head=head)
            elif path.startswith("/api/projects/"):
                remainder = path[len("/api/projects/"):]
                project_id, slash, relative = remainder.partition("/")
                if not ID_RE.fullmatch(project_id):
                    raise CatalogError("Project not found", 404)
                if not slash:
                    self.json_response(self.server.catalog.detail(project_id), head=head)
                elif relative == "metadata":
                    self.json_response(self.server.catalog.metadata(project_id), head=head)
                elif relative == "assets/project.json":
                    self.json_response(self.server.catalog.metadata(project_id)["manifest"], head=head)
                elif relative.startswith("assets/"):
                    asset = self.server.catalog.asset(project_id, relative[len("assets/"):])
                    self.serve_file(asset, head=head, asset=True)
                else:
                    raise CatalogError("Endpoint not found", 404)
            elif path.startswith("/api/"):
                raise CatalogError("Endpoint not found", 404)
            else:
                relative = "index.html" if path in ("", "/") else path.lstrip("/")
                static = safe_relative(self.server.static_root, relative)
                if not static.is_file():
                    raise CatalogError("Viewer file not found", 404)
                self.serve_file(static, head=head)
        except CatalogError as exc:
            self.json_response({"error": str(exc)}, exc.status, head=head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            self.log_error("Request failed: %s", exc)
            self.json_response({"error": "Vertex could not read this request"}, 500, head=head)

    def do_GET(self) -> None:
        self.dispatch()

    def do_HEAD(self) -> None:
        self.dispatch(head=True)

    def write_request(self, limit):
        if not self._allowed_host():
            raise CatalogError("Invalid viewer host", 403)
        expected = self.server.public_origin or "http://" + self.headers.get("Host", "")
        if self.headers.get("Origin") != expected:
            raise CatalogError("Changes must come from this website", 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise CatalogError("Invalid request length")
        if not 0 < length <= limit or self.headers.get("Transfer-Encoding"):
            raise CatalogError("Invalid request size or upload limit exceeded", 413)
        return length

    def read_json_request(self, limit):
        length = self.write_request(limit)
        if self.headers.get_content_type() != "application/json":
            raise CatalogError("Expected JSON", 415)
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise CatalogError("Incomplete request body.")
            data = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            raise CatalogError("Invalid JSON")
        if not isinstance(data, dict):
            raise CatalogError("Expected a JSON object")
        return data

    def do_POST(self):
        if self.path != "/api/projects":
            return self._not_allowed()
        try:
            size = self.write_request(MAX_UPLOAD_BYTES)
            kind = self.headers.get_content_type()
            name = unquote(self.headers.get("X-Project-Name", ""))
            project_id = import_project(self.server.catalog, self.rfile, size, kind, name)
            self.json_response({"id": project_id}, 201)
        except CatalogError as exc:
            self.json_response({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self.log_error("Upload failed: %s", exc)
            self.json_response({"error": "Could not store the project."}, 500)

    def do_PUT(self):
        match = re.fullmatch(r"/api/projects/([A-Za-z0-9_-]+)/metadata", self.path)
        if not match:
            return self._not_allowed()
        try:
            data = self.read_json_request(MAX_JSON_BYTES)
            self.json_response(self.server.catalog.save_metadata(match.group(1), data))
        except CatalogError as exc:
            self.json_response({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self.log_error("Metadata save failed: %s", exc)
            self.json_response({"error": "Could not save project metadata."}, 500)

    def do_PATCH(self) -> None:
        try:
            if not self._allowed_host():
                raise CatalogError("Invalid viewer host", 403)
            path = unquote(urlsplit(self.path).path)
            match = re.fullmatch(r"/api/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,79})/purchases", path)
            if not match:
                self._not_allowed()
                return
            data = self.read_json_request(16384)
            if set(data) != {"purchased"}:
                raise CatalogError("Expected a purchased object")
            self.json_response(self.server.catalog.set_purchases(match.group(1), data["purchased"]))
        except CatalogError as exc:
            self.json_response({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self.log_error("Cannot save purchases: %s", exc)
            self.json_response({"error": "The purchase status could not be saved; please try again"}, 500)

    def _not_allowed(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_DELETE = _not_allowed
    do_OPTIONS = _not_allowed


def same_library_is_running(port: int, root: Path) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as response:
            data = json.load(response)
        return data.get("app") == APP_NAME and data.get("root") == str(root.resolve())
    except (OSError, URLError, ValueError, AttributeError):
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--state-dir", type=Path, help="Writable directory for uploads, metadata and purchase status")
    parser.add_argument("--public-origin", help="Public HTTPS origin when running behind a reverse proxy")
    parser.add_argument("--open", action="store_true", help="Open the viewer in your browser")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.public_origin:
        origin = urlsplit(args.public_origin)
        if origin.scheme not in ("http", "https") or not origin.hostname or origin.path not in ("", "/") or origin.query or origin.fragment:
            parser.error("--public-origin must be an HTTP(S) origin with no path")
    if args.root == Path("data"):
        args.root.mkdir(exist_ok=True)
    catalog = Catalog(args.root, args.state_dir)
    if not catalog.root.is_dir():
        parser.error("--root must be an existing directory")
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = ViewerServer(("127.0.0.1", args.port), catalog, public_origin=args.public_origin)
    except OSError as exc:
        if same_library_is_running(args.port, catalog.root):
            print(f"This library is already open at {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            return 0
        print(f"Cannot start the viewer on port {args.port}: {exc}. Choose another port with --port.", file=sys.stderr)
        return 1
    print(f"Vertex: {url}\nLibrary: {catalog.root}\nPress Control-C to stop.", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nViewer stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
