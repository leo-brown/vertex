"""Import a single mesh or a complete Vertex project without executing its contents."""
import json
from pathlib import Path
import re
import shutil
import stat
import struct
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
import zlib

from .catalog import MAX_JSON_BYTES, Catalog, CatalogError, read_json, safe_relative, validate_manifest

MAX_UPLOAD_BYTES = 100 * 1024**2
MAX_EXPANDED_BYTES = 256 * 1024**2
MAX_FILES = 1024


def check_mesh(path):
    """Check the STL envelope and reject empty meshes before publishing."""
    with path.open("rb") as stream:
        header = stream.read(84)
        if len(header) == 84:
            triangles = struct.unpack_from("<I", header, 80)[0]
            if triangles and 84 + 50 * triangles == path.stat().st_size:
                return
        stream.seek(0)
        if b"solid" in header[:9]:
            vertices = 0
            for line in stream:
                if line.lstrip().startswith(b"vertex "):
                    vertices += 1
                if line.lstrip().startswith(b"endsolid") and vertices and vertices % 3 == 0:
                    return
    raise CatalogError(f"{path.name} must contain a binary or ASCII STL mesh.")


def unpack_project(archive, folder):
    """Accept a manifest at the archive root or inside a single wrapper folder."""
    with ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if len(entries) > MAX_FILES or sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
            raise CatalogError("ZIP exceeds 1,024 entries or 256 MiB unpacked.", 413)
        files = {}
        for entry in entries:
            name = entry.filename.rstrip("/")
            if name == "__MACOSX" or name.startswith("__MACOSX/") or Path(name).name == ".DS_Store" or Path(name).name.startswith("._"):
                continue
            safe_relative(folder, name)
            if stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1:
                raise CatalogError("ZIP contains a symbolic link or encrypted file.")
            if entry.is_dir():
                continue
            if name in files:
                raise CatalogError("ZIP contains duplicate filenames.")
            files[name] = entry
        manifests = [name for name in files if Path(name).name == "project.json"]
        if len(manifests) != 1 or manifests[0].count("/") > 1:
            raise CatalogError("Include one project.json at the ZIP root or in one enclosing folder.")
        prefix = manifests[0].removesuffix("project.json")

        def extract(relative):
            target = safe_relative(folder, relative)
            entry = files.get(prefix + relative)
            if not entry:
                raise CatalogError(f"Missing file: {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, length=1024**2)

        if files[manifests[0]].file_size > MAX_JSON_BYTES:
            raise CatalogError("Project metadata exceeds 2 MiB.", 413)
        extract("project.json")
        manifest = read_json(folder / "project.json")
        validate_manifest(manifest, strict=True)
        for relative in sorted(Catalog._references(manifest) - {"project.json"}):
            extract(relative)
        meshes = {part[field] for part in manifest["parts"] for field in ("assembly", "print") if field in part}
        for mesh in meshes:
            check_mesh(folder / mesh)
        for field in ("parameters", "dimensions", "validation", "appearance"):
            if field in manifest:
                read_json(folder / manifest[field])
        return manifest["id"]


def import_project(catalog, stream, size, kind, name, category=""):
    if kind not in ("application/zip", "model/stl"):
        raise CatalogError("Choose a ZIP project or an STL file.", 415)
    if catalog.uploads.is_symlink():
        raise CatalogError("The upload directory must be a real directory.", 500)
    catalog.uploads.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=catalog.uploads) as directory:
        staging = Path(directory)
        folder = staging / "project"
        folder.mkdir()
        payload = staging / "upload"
        with payload.open("wb") as output:
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, 1024**2))
                if not chunk:
                    raise CatalogError("Upload was interrupted.")
                output.write(chunk)
                remaining -= len(chunk)
        if kind == "application/zip":
            try:
                project_id = unpack_project(payload, folder)
            except (BadZipFile, zlib.error, EOFError, NotImplementedError, FileExistsError,
                    NotADirectoryError, IsADirectoryError, UnicodeError, ValueError) as exc:
                raise CatalogError("Invalid ZIP or conflicting file paths.") from exc
        else:
            name = name.strip()
            if not name or len(name) > 160:
                raise CatalogError("Enter a project name of up to 160 characters.")
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "project"
            project_id = f"{slug}-{uuid4().hex[:10]}"
            check_mesh(payload)
            payload.rename(folder / "model.stl")
            manifest = {
                "schema_version": 1, "id": project_id, "name": name, "units": "mm",
                "parts": [{"id": "model", "name": name, "assembly": "model.stl", "print": "model.stl"}]
            }
            (folder / "project.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        if category:
            manifest = read_json(folder / "project.json")
            manifest["category"] = category
            validate_manifest(manifest, strict=True)
            (folder / "project.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        with catalog.write_lock:
            library, projects, _ = catalog.registry()
            target = safe_relative(catalog.uploads, project_id)
            if project_id in projects or project_id in library["project_aliases"] or target.exists():
                raise CatalogError("This project ID already exists. Edit the project or choose another ID.", 409)
            folder.rename(target)
        return project_id
