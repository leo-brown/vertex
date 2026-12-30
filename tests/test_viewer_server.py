"""Focused tests for local file boundaries, metadata refresh and HTTP behavior."""
from __future__ import annotations

import http.client
import io
import struct
import socket
from zipfile import ZipFile
import json
from pathlib import Path
import tempfile
import threading
import unittest

from vertex.catalog import Catalog, CatalogError, safe_relative
from vertex.server import ViewerServer, same_library_is_running


class ViewerServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "print").mkdir()
        (self.root / "cad").mkdir()
        (self.root / "print" / "body.stl").write_bytes(b"solid example\nendsolid example\n")
        (self.root / "cad" / "body.step").write_text("STEP fixture")
        (self.root / "private.txt").write_text("not declared")
        (self.root / ".hidden").write_text("not exposed")
        self.manifest = {"schema_version": 1, "id": "test-project", "name": "Test project",
                         "units": "mm", "parts": [{"id": "body", "name": "Body", "print": "print/body.stl", "cad": "cad/body.step"}],
                         "parameters": "params.json", "dimensions": "dimensions.json", "validation": "validation.json"}
        self.write_json("library.json", {"schema_version": 1, "name": "My library", "projects": ["."], "discover": ["projects"]})
        self.write_json("project.json", self.manifest)
        self.write_json("params.json", {"shape": {"width": 180}})
        self.write_json("dimensions.json", {"parts": {"body": {"bounding_box": [10, 20, 30], "volume_mm3": 200}}})
        self.write_json("validation.json", {"meshes": {"body.stl": {"watertight": True}}, "passed": True})
        self.static = self.root / "static"
        self.static.mkdir()
        (self.static / "index.html").write_text("<!doctype html><title>Viewer</title>")
        self.catalog = Catalog(self.root)
        self.server = ViewerServer(("127.0.0.1", 0), self.catalog, self.static)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def write_json(self, relative, data):
        (self.root / relative).write_text(json.dumps(data))

    def request(self, path, method="GET", headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        connection.request(method, path, headers=headers or {}, body=body)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def write_headers(self, kind):
        return {"Origin": f"http://127.0.0.1:{self.server.server_port}", "Content-Type": kind}

    def test_stl_upload_and_metadata_edit(self):
        mesh = bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
        headers = self.write_headers("model/stl")
        headers["X-Project-Name"] = "Test%20mesh"
        headers["X-Project-Category"] = "Sensors%2FBoards"
        status, _, response = self.request("/api/projects", "POST", headers, mesh)
        self.assertEqual(status, 201)
        project_id = json.loads(response)["id"]
        url = f"/api/projects/{project_id}"
        self.assertEqual(self.request(url + "/assets/model.stl")[2], mesh)
        metadata = json.loads(self.request(url + "/metadata")[2])
        self.assertEqual(metadata["manifest"]["category"], "Sensors/Boards")
        metadata["manifest"]["category"] = "Tools"
        metadata["manifest"]["name"] = "New name"
        metadata["manifest"]["parts"][0]["quantity"] = 2
        headers = self.write_headers("application/json")
        self.assertEqual(self.request(url + "/metadata", "PUT", headers, json.dumps(metadata))[0], 200)
        self.assertEqual(self.request(url + "/metadata", "PUT", headers, json.dumps(metadata))[0], 409)
        restored = Catalog(self.root).detail(project_id)
        self.assertEqual(restored["name"], "New name")
        self.assertEqual(restored["category"], "Tools")
        summary = next(item for item in self.catalog.library()["projects"] if item["id"] == project_id)
        self.assertEqual(summary["category"], "Tools")
        self.assertEqual(restored["parts"][0]["quantity"], 2)
        self.assertEqual(json.loads(self.request(url + "/assets/project.json")[2]), metadata["manifest"])

    def test_category_validation_and_removal(self):
        url = "/api/projects/test-project/metadata"
        headers = self.write_headers("application/json")
        data = json.loads(self.request(url)[2])
        for invalid in ([], "a" * 81, "a\nb"):
            data["manifest"]["category"] = invalid
            self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 400)
        data["manifest"]["category"] = "Design"
        status, _, body = self.request(url, "PUT", headers, json.dumps(data))
        self.assertEqual(status, 200)
        data = json.loads(body)
        del data["manifest"]["category"]
        self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 200)
        self.assertIsNone(self.catalog.library()["projects"][0]["category"])

    def test_model_credits_round_trip_and_reject_unsafe_links(self):
        url = "/api/projects/test-project/metadata"
        headers = self.write_headers("application/json")
        data = json.loads(self.request(url)[2])
        credit = {"creator": "Example artist", "source": "https://models.example/part",
                  "license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                  "changes": "Separated into parts."}
        data["manifest"]["attribution"] = credit
        self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 200)
        self.assertEqual(Catalog(self.root).detail("test-project")["attribution"], credit)
        data = json.loads(self.request(url)[2])
        data["manifest"]["attribution"]["source"] = "javascript:void(0)"
        self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 400)

    def test_metadata_restricts_files_and_preserves_existing_manifests(self):
        url = "/api/projects/test-project/metadata"
        headers = self.write_headers("application/json")
        data = json.loads(self.request(url)[2])
        data["manifest"]["description"] = "Edited"
        self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 200)
        self.assertEqual(json.loads((self.root / "project.json").read_text()), self.manifest)
        data = json.loads(self.request(url)[2])
        data["manifest"]["files"] = [{"label": "Unexpected", "path": "private.txt"}]
        self.assertEqual(self.request(url, "PUT", headers, json.dumps(data))[0], 400)
        self.assertEqual(self.request(url, "PUT", {}, json.dumps(data))[0], 403)
        self.assertEqual(self.catalog.detail("test-project")["description"], "Edited")

    def test_zip_import_is_atomic_and_only_keeps_referenced_files(self):
        manifest = {"schema_version": 1, "id": "imported", "name": "Imported",
                    "parts": [{"name": "Body", "id": "body", "print": "part.stl"}]}
        mesh = b"solid example\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid example\n"
        headers = self.write_headers("application/zip")

        def upload(extra):
            archive = io.BytesIO()
            with ZipFile(archive, "w") as bundle:
                bundle.writestr("folder/project.json", json.dumps(manifest))
                for name, content in extra.items():
                    bundle.writestr(name, content)
            return self.request("/api/projects", "POST", headers, archive.getvalue())[0]

        self.assertEqual(upload({"../escape": "blocked"}), 403)
        self.assertEqual(upload({}), 400)
        self.assertEqual(upload({"folder/part.stl": b"invalid"}), 400)
        self.assertEqual(list(self.catalog.uploads.iterdir()), [])
        files = {"folder/part.stl": mesh, "folder/extra.txt": "unused"}
        self.assertEqual(upload(files), 201)
        self.assertEqual(upload(files), 409)
        self.assertFalse((self.catalog.uploads / "imported/extra.txt").exists())
        self.assertEqual(self.request("/api/projects/imported/assets/part.stl")[2], mesh)

    def test_upload_checks_origin_and_size(self):
        self.assertEqual(self.request("/api/projects", "POST", {}, b"zip")[0], 403)
        headers = self.write_headers("application/zip")
        headers["Content-Length"] = str(101 * 1024**2)
        self.assertEqual(self.request("/api/projects", "POST", headers, b"zip")[0], 413)

    def test_upload_acknowledges_expect_before_reading_body(self):
        host = f"127.0.0.1:{self.server.server_port}"
        mesh = bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2) as client:
            client.sendall((f"POST /api/projects HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n"
                            f"Content-Type: model/stl\r\nX-Project-Name: Example\r\n"
                            f"Content-Length: {len(mesh)}\r\nExpect: 100-continue\r\n\r\n").encode())
            with client.makefile("rb") as stream:
                self.assertEqual(stream.readline(), b"HTTP/1.1 100 Continue\r\n")
                self.assertEqual(stream.readline(), b"\r\n")
                client.sendall(mesh)
                self.assertEqual(stream.readline(), b"HTTP/1.1 201 Created\r\n")
                stream.read()

    def test_library_and_expanded_part(self):
        status, _, body = self.request("/api/library")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["name"], "My library")
        self.assertEqual(data["projects"][0]["part_count"], 1)
        status, _, body = self.request("/api/projects/test-project")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["parts"][0]["dimensions_mm"], [10, 20, 30])
        self.assertEqual(data["parts"][0]["volume_mm3"], 200)
        self.assertTrue(data["parts"][0]["mesh_validation"]["watertight"])
        self.assertEqual(data["parameters_data"]["shape"]["width"], 180)

    def test_assets_head_and_cache_headers(self):
        url = "/api/projects/test-project/assets/print/body.stl"
        status, headers, body = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "model/stl")
        self.assertTrue(body.startswith(b"solid"))
        status, head_headers, body = self.request(url, method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(head_headers["Content-Length"], headers["Content-Length"])
        status, _, body = self.request(url, headers={"If-None-Match": headers["ETag"]})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")

    def test_optional_appearance_asset_is_declared_and_served(self):
        detail = self.catalog.detail("test-project")
        self.assertIsNone(detail["appearance_url"])
        paint = {"schema_version": 1, "palette": [{"name": "Matte", "color": "#f3f4f2"}], "meshes": {}}
        self.write_json("appearance.json", paint)
        self.assertEqual(self.request("/api/projects/test-project/assets/appearance.json")[0], 404)
        self.manifest["appearance"] = "appearance.json"
        self.write_json("project.json", self.manifest)
        detail = self.catalog.detail("test-project")
        url = detail["appearance_url"]
        self.assertEqual(url, "/api/projects/test-project/assets/appearance.json")
        status, _, content = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content), paint)

    def test_reference_parts_are_not_counted_or_offered_as_prints(self):
        self.manifest['parts'].append({'id':'block','name':'Reference block','assembly':'print/body.stl',
                                       'print':'print/body.stl','printable':False})
        self.write_json('project.json',self.manifest)
        detail=self.catalog.detail('test-project')
        ref=detail['parts'][1]
        self.assertFalse(ref['printable'])
        self.assertIsNotNone(ref['assembly_url'])
        self.assertIsNone(ref['print_url'])
        self.assertIsNone(ref['print_filename'])
        self.assertEqual(detail['printable_part_count'],1)
        self.assertEqual(detail['reference_part_count'],1)
        self.assertEqual(self.catalog.library()['projects'][0]['reference_part_count'],1)

    def test_no_arbitrary_hidden_traversal_or_symlink_files(self):
        for path in ("private.txt", ".hidden", "../private.txt", "%2e%2e/private.txt", "/etc/passwd"):
            status, _, _ = self.request("/api/projects/test-project/assets/" + path)
            self.assertIn(status, (403, 404), path)
        outside = self.root.parent / (self.root.name + "-outside.txt")
        outside.write_text("outside")
        try:
            (self.root / "linked.txt").symlink_to(outside)
            self.manifest["files"] = [{"label": "Link", "path": "linked.txt"}]
            self.write_json("project.json", self.manifest)
            self.assertEqual(self.request("/api/projects/test-project/assets/linked.txt")[0], 403)
        finally:
            outside.unlink()

    def test_metadata_changes_and_new_projects_are_discovered(self):
        self.write_json("params.json", {"shape": {"width": 200}})
        (self.root / "projects" / "second").mkdir(parents=True)
        self.write_json("projects/second/project.json", {"schema_version": 1, "id": "second", "name": "Second", "parts": []})
        library = self.catalog.library()
        self.assertEqual(len(library["projects"]), 2)
        self.assertEqual(self.catalog.detail("test-project")["parameters_data"]["shape"]["width"], 200)

    def test_project_alias_routes_to_canonical_project(self):
        self.write_json("library.json", {"schema_version": 1, "name": "My library", "projects": ["."],
                                          "project_aliases": {"old-project": "test-project"}})
        status, _, body = self.request("/api/library")
        self.assertEqual(status, 200)
        library = json.loads(body)
        self.assertEqual(len(library["projects"]), 1)
        self.assertEqual(library["project_aliases"], {"old-project": "test-project"})
        status, _, body = self.request("/api/projects/old-project")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["id"], "test-project")
        self.assertEqual(detail["parts"][0]["print_url"], "/api/projects/test-project/assets/print/body.stl")
        self.assertEqual(self.request("/api/projects/old-project/assets/print/body.stl")[0], 200)

    def test_bad_manifests_and_missing_files_are_visible_errors(self):
        (self.root / "projects" / "broken").mkdir(parents=True)
        (self.root / "projects" / "broken" / "project.json").write_text("not json")
        self.manifest["parts"].append({"id": "missing", "name": "Missing mesh", "print": "print/missing.stl"})
        self.write_json("project.json", self.manifest)
        data = self.catalog.library()
        self.assertEqual(len(data["projects"]), 1)
        self.assertTrue(data["errors"])
        detail = self.catalog.detail("test-project")
        self.assertIsNone(detail["parts"][1]["print_url"])
        self.assertTrue(any("Missing file" in item for item in detail["errors"]))

    def test_duplicate_ids_are_not_silently_overwritten(self):
        (self.root / "projects" / "duplicate").mkdir(parents=True)
        self.write_json("projects/duplicate/project.json", {**self.manifest, "name": "Duplicate"})
        data = self.catalog.library()
        self.assertEqual(len(data["projects"]), 1)
        self.assertTrue(any("Duplicate" in item for item in data["errors"]))
        self.assertEqual(data["projects"][0]["name"], "Test project")

    def test_discovery_skips_hidden_and_bad_links_without_losing_later_projects(self):
        (self.root / "projects" / ".hidden").mkdir(parents=True)
        self.write_json("projects/.hidden/project.json", {"id": "hidden", "name": "Hidden", "parts": []})
        (self.root / "projects" / "a-bad-link").mkdir()
        (self.root / "projects" / "a-bad-link" / "project.json").symlink_to(self.root / "project.json")
        (self.root / "projects" / "z-visible").mkdir()
        self.write_json("projects/z-visible/project.json", {"id": "visible", "name": "Visible", "parts": []})
        data = self.catalog.library()
        self.assertEqual([project["id"] for project in data["projects"]], ["test-project", "visible"])
        self.assertTrue(any("Symbolic links" in item for item in data["errors"]))

    def test_bad_optional_measurement_maps_do_not_break_the_project(self):
        self.write_json("dimensions.json", {"parts": []})
        self.write_json("validation.json", {"meshes": []})
        status, _, body = self.request("/api/projects/test-project")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIsNone(data["parts"][0]["dimensions_mm"])
        self.assertIsNone(data["parts"][0]["mesh_validation"])
        self.assertEqual(len(data["errors"]), 2)

    def test_unix_socket_accepts_only_configured_hosts(self):
        path = str(self.root / "vertex.sock")
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(path)
        listener.listen()
        server = ViewerServer(("127.0.0.1", 0), self.catalog, public_origin="https://library.example",
                              socket_fd=listener.detach())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for host, status in (("library.example", 200), ("localhost:8765", 403)):
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(path)
                    client.sendall(f"GET /api/library HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                    response = http.client.HTTPResponse(client)
                    response.begin()
                    self.assertEqual(response.status, status)
                    response.read()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_read_only_site_rejects_all_writes_even_from_its_own_origin(self):
        self.server.sites["demo.example"] = (self.catalog, "https://demo.example")
        self.server.read_only_sites.add("https://demo.example")
        headers = {"Host": "demo.example", "Origin": "https://demo.example", "Content-Type": "application/json"}
        library = json.loads(self.request("/api/library", headers=headers)[2])
        self.assertTrue(library["read_only"])
        self.assertNotIn("root", json.loads(self.request("/api/health", headers=headers)[2]))
        self.assertEqual(self.request("/api/projects/test-project", headers=headers)[0], 200)
        for method, path in (("POST", "/api/projects"), ("PUT", "/api/projects/test-project/metadata"),
                             ("PATCH", "/api/projects/test-project/purchases")):
            self.assertEqual(self.request(path, method, headers, "{}")[0], 403)
        self.assertNotIn("read_only", json.loads(self.request("/api/library")[2]))

    def test_sites_isolate_projects_and_write_origins(self):
        demo = self.root / "demo"
        demo.mkdir()
        self.server.public_origin = "https://library.example"
        self.server.sites["demo.example"] = (Catalog(demo), "https://demo.example")
        headers = {"Host": "demo.example", "Origin": "https://demo.example", "Content-Type": "model/stl",
                   "X-Project-Name": "Sample"}
        self.assertEqual(json.loads(self.request("/api/library", headers=headers)[2])["projects"], [])
        self.assertEqual(self.request("/api/projects/test-project", headers=headers)[0], 404)
        self.assertEqual(self.request("/api/library", headers={"Host": "other.example"})[0], 403)
        mesh = bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
        wrong_origin = {**headers, "Origin": "https://library.example"}
        self.assertEqual(self.request("/api/projects", "POST", wrong_origin, mesh)[0], 403)
        status, _, body = self.request("/api/projects", "POST", headers, mesh)
        self.assertEqual(status, 201)
        url = "/api/projects/" + json.loads(body)["id"]
        self.assertEqual(self.request(url, headers=headers)[0], 200)
        self.assertEqual(self.request(url, headers={"Host": "library.example"})[0], 404)

    def test_host_restriction_read_only_and_health(self):
        self.assertEqual(self.request("/api/library", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("/api/library", method="POST")[0], 405)
        status, _, body = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["root"], str(self.root))
        self.assertTrue(same_library_is_running(self.server.server_port, self.root))
        self.assertFalse(same_library_is_running(self.server.server_port, self.root / "different"))

    def test_static_boundary(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/../private.txt")[0], 403)
        self.assertEqual(self.request("/.hidden")[0], 403)
        self.assertEqual(self.request("/nonexistent")[0], 404)

    def test_purchase_flags_persist_and_patch_without_replacing_other_items(self):
        self.manifest["hardware"] = [{"id": "washer", "name": "Washer"}, {"id": "screws", "name": "Screws"}]
        self.write_json("project.json", self.manifest)
        url = "/api/projects/test-project/purchases"
        headers = {"Origin": f"http://127.0.0.1:{self.server.server_port}", "Content-Type": "application/json"}
        for item in ("washer", "screws"):
            status, _, body = self.request(url, method="PATCH", headers=headers,
                                           body=json.dumps({"purchased": {item: True}}))
            self.assertEqual(status, 200, body)
        restored = Catalog(self.root).detail("test-project")
        self.assertEqual([item["purchased"] for item in restored["hardware"]], [True, True])
        self.assertIsNotNone(restored["purchases_data"]["updated_at"])
        self.request(url, method="PATCH", headers=headers, body=json.dumps({"purchased": {"washer": False}}))
        self.assertEqual(self.catalog.purchases.read("test-project")["purchased"], {"washer": False, "screws": True})
        self.assertEqual(self.request("/api/projects/test-project/assets/.workshop-state/test-project.json")[0], 403)

    def test_purchase_updates_require_same_origin_and_known_boolean_items(self):
        self.manifest["hardware"] = [{"id": "washer", "name": "Washer"}]
        self.write_json("project.json", self.manifest)
        url = "/api/projects/test-project/purchases"
        headers = {"Origin": f"http://127.0.0.1:{self.server.server_port}", "Content-Type": "application/json"}
        for origin in (None, "https://evil.example"):
            bad = dict(headers)
            if origin:
                bad["Origin"] = origin
            else:
                bad.pop("Origin")
            self.assertEqual(self.request(url, method="PATCH", headers=bad, body='{"purchased":{"washer":true}}')[0], 403)
        for changes in ({"unknown": True}, {"washer": "true"}, {"washer": 1}, {}):
            self.assertEqual(self.request(url, method="PATCH", headers=headers, body=json.dumps({"purchased": changes}))[0], 400)
        self.assertEqual(self.catalog.purchases.read("test-project")["purchased"], {})
        self.server.public_origin = "https://vertex.example"
        self.assertEqual(self.request(url, method="PATCH", headers=headers, body='{"purchased":{"washer":true}}')[0], 403)
        headers["Origin"] = "https://vertex.example"
        self.assertEqual(self.request(url, method="PATCH", headers=headers, body='{"purchased":{"washer":true}}')[0], 200)


if __name__ == "__main__":
    unittest.main()
