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
import socket
from socketserver import BaseServer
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
                 public_origin: str | None = None, sites: dict[str, Catalog] | None = None,
                 socket_fd: int | None = None, read_only_sites: set[str] | None = None):
        self.catalog = catalog
        self.read_only_sites = read_only_sites or set()
        self.static_root = (static_root or Path(__file__).resolve().parent / "static").resolve()
        self.public_origin = public_origin.rstrip("/") if public_origin else None
        self.sites = {urlsplit(origin).netloc.lower(): (library, origin) for origin, library in (sites or {}).items()}
        if socket_fd is None:
            super().__init__(address, ViewerHandler)
        else:
            # Systemd owns this listening socket and its filesystem permissions.
            self.socket = socket.socket(fileno=socket_fd)
            if self.socket.family != socket.AF_UNIX or self.socket.type != socket.SOCK_STREAM or not self.socket.getsockname():
                self.socket.close()
                raise ValueError("Expected a listening Unix socket")
            BaseServer.__init__(self, self.socket.getsockname(), ViewerHandler)
            self.server_port = None

    def site(self, host: str) -> tuple[Catalog, str]:
        """Select the library and write origin together, using the exact Host header."""
        if host.lower() in self.sites:
            return self.sites[host.lower()]
        if self.server_port is not None and host.lower() in (
                f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"):
            return self.catalog, self.public_origin or "http://" + host
        if self.public_origin and host.lower() == urlsplit(self.public_origin).netloc.lower():
            return self.catalog, self.public_origin
        raise CatalogError("Unknown Vertex host", 403)


class ViewerHandler(BaseHTTPRequestHandler):
    server: ViewerServer
    protocol_version = "HTTP/1.1"

    def address_string(self):
        return "unix" if self.server.server_port is None else super().address_string()

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[viewer] {self.address_string()} {format % args}\n")

    def end_headers(self) -> None:
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; worker-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        super().end_headers()

    def handle_expect_100(self):
        # Delay the interim response until the request passes the host, origin and size checks.
        return True

    def json_response(self, value: Any, status: int = 200, *, head: bool = False) -> None:
        body = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def select_site(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1:
            raise CatalogError("Expected a single Host header", 403)
        self.catalog, self.origin = self.server.site(hosts[0])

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
            self.select_site()
            path = unquote(urlsplit(self.path).path)
            read_only = self.origin in self.server.read_only_sites
            if path == "/api/health":
                info = {"app": APP_NAME, "version": APP_VERSION}
                if not read_only:
                    info["root"] = str(self.catalog.root)
                self.json_response(info, head=head)
            elif path == "/api/library":
                library = self.catalog.library()
                if read_only:
                    library["read_only"] = True
                self.json_response(library, head=head)
            elif path.startswith("/api/projects/"):
                remainder = path[len("/api/projects/"):]
                project_id, slash, relative = remainder.partition("/")
                if not ID_RE.fullmatch(project_id):
                    raise CatalogError("Project not found", 404)
                if not slash:
                    self.json_response(self.catalog.detail(project_id), head=head)
                elif relative == "metadata":
                    self.json_response(self.catalog.metadata(project_id), head=head)
                elif relative == "assets/project.json":
                    self.json_response(self.catalog.metadata(project_id)["manifest"], head=head)
                elif relative.startswith("assets/"):
                    asset = self.catalog.asset(project_id, relative[len("assets/"):])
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
        self.select_site()
        if self.origin in self.server.read_only_sites:
            raise CatalogError("This library is read-only.", 403)
        if self.headers.get("Origin") != self.origin:
            raise CatalogError("Changes must come from this website", 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise CatalogError("Invalid request length")
        if not 0 < length <= limit or self.headers.get("Transfer-Encoding"):
            raise CatalogError("Invalid request size or upload limit exceeded", 413)
        if self.headers.get("Expect", "").lower() == "100-continue":
            self.send_response_only(100)
            super().end_headers()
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
            category = unquote(self.headers.get("X-Project-Category", "")).strip()
            project_id = import_project(self.catalog, self.rfile, size, kind, name, category)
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
            self.json_response(self.catalog.save_metadata(match.group(1), data))
        except CatalogError as exc:
            self.json_response({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self.log_error("Metadata save failed: %s", exc)
            self.json_response({"error": "Could not save project metadata."}, 500)

    def do_PATCH(self) -> None:
        try:
            path = unquote(urlsplit(self.path).path)
            match = re.fullmatch(r"/api/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,79})/purchases", path)
            if not match:
                self._not_allowed()
                return
            data = self.read_json_request(16384)
            if set(data) != {"purchased"}:
                raise CatalogError("Expected a purchased object")
            self.json_response(self.catalog.set_purchases(match.group(1), data["purchased"]))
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


def parse_origin(value: str) -> str:
    try:
        origin = urlsplit(value)
        if (origin.scheme in ("http", "https") and origin.hostname and origin.username is None
                and origin.path in ("", "/") and not origin.query and not origin.fragment
                and (origin.port is None or origin.port > 0)):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("Expected an HTTP(S) origin with no path")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data"))
    listener = parser.add_mutually_exclusive_group()
    listener.add_argument("--port", type=int, default=8765)
    listener.add_argument("--socket-fd", type=int, help="Inherited listening Unix socket, e.g. 3 with systemd")
    parser.add_argument("--state-dir", type=Path, help="Writable directory for uploads, metadata and purchase status")
    parser.add_argument("--public-origin", help="Public HTTPS origin when running behind a reverse proxy")
    parser.add_argument("--site", action="append", nargs=3, default=[], metavar=("ORIGIN", "ROOT", "STATE_DIR"),
                        help="Additional library selected by its public hostname. May be repeated.")
    parser.add_argument("--read-only-site", action="append", default=[], metavar="ORIGIN",
                        help="Disable uploads, edits and purchases for a configured public origin.")
    parser.add_argument("--open", action="store_true", help="Open the viewer in your browser")
    args = parser.parse_args()
    if args.socket_fd is not None and (not args.public_origin or args.open or args.socket_fd < 3):
        parser.error("--socket-fd requires --public-origin, a descriptor of at least 3 and no --open")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        if args.public_origin:
            args.public_origin = parse_origin(args.public_origin)
        sites = {parse_origin(origin): Catalog(root, Path(state)) for origin, root, state in args.site}
        read_only_sites = {parse_origin(origin) for origin in args.read_only_site}
    except ValueError as exc:
        parser.error(str(exc))
    if read_only_sites - (set(sites) | {args.public_origin}):
        parser.error("--read-only-site must match a configured public origin")
    hosts = [urlsplit(origin).netloc.lower() for origin in sites]
    if args.public_origin:
        hosts.append(urlsplit(args.public_origin).netloc.lower())
    if len(sites) != len(args.site) or len(hosts) != len(set(hosts)):
        parser.error("Each site needs a unique hostname")
    if args.root == Path("data"):
        args.root.mkdir(exist_ok=True)
    catalog = Catalog(args.root, args.state_dir)
    if not catalog.root.is_dir():
        parser.error("--root must be an existing directory")
    roots = {catalog.root}
    states = {catalog.purchases.root}
    for library in sites.values():
        if not library.root.is_dir():
            parser.error("Each site root must be an existing directory")
        if library.root in roots or library.purchases.root in states:
            parser.error("Each site needs its own library and state directory")
        roots.add(library.root)
        states.add(library.purchases.root)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = ViewerServer(("127.0.0.1", args.port), catalog, public_origin=args.public_origin,
                              sites=sites, socket_fd=args.socket_fd, read_only_sites=read_only_sites)
    except (OSError, ValueError) as exc:
        if args.socket_fd is not None:
            print(f"Cannot use inherited Unix socket: {exc}", file=sys.stderr)
            return 1
        if same_library_is_running(args.port, catalog.root):
            print(f"This library is already open at {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            return 0
        print(f"Cannot start the viewer on port {args.port}: {exc}. Choose another port with --port.", file=sys.stderr)
        return 1
    endpoint = server.server_address if args.socket_fd is not None else url
    print(f"Vertex: {endpoint}\nLibrary: {catalog.root}\nPress Control-C to stop.", flush=True)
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
