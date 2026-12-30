"""Project discovery, declared assets and persistent library state."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import threading
from typing import Any
from urllib.parse import quote, urlsplit

MAX_JSON_BYTES = 2 * 1024 * 1024
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


class CatalogError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def read_json(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            raise CatalogError(f"{path.name} exceeds the 2 MB metadata limit")
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise CatalogError(f"Cannot read {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise CatalogError(f"{path.name} must contain a JSON object")
    return value


def validate_vector(value, key):
    if not isinstance(value, list) or len(value) != 3 or not all(
            type(number) in (int, float) and abs(number) < 1e20 for number in value):
        raise CatalogError(f"{key} must contain three numbers.")


def validate_manifest(manifest, *, strict=False):
    if not isinstance(manifest, dict) or manifest.get("schema_version", 1) != 1:
        raise CatalogError("Expected a version 1 project manifest.")
    project_id = manifest.get("id")
    if not isinstance(project_id, str) or not ID_RE.fullmatch(project_id):
        raise CatalogError("Project id must use letters, digits, hyphens or underscores")
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        raise CatalogError("Project name is required")
    for key in ("parts", "images", "documents", "files", "tags", "hardware"):
        if not isinstance(manifest.get(key, []), list):
            raise CatalogError(f"Project {key} must be an array")
    category = manifest.get("category", "")
    if not isinstance(category, str) or len(category) > 80 or not category.isprintable():
        raise CatalogError("Project category must be a single line of up to 80 characters.")
    if not strict:
        return project_id

    try:
        json.dumps(manifest, allow_nan=False).encode()
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise CatalogError("Use finite numbers and valid Unicode in project metadata.") from exc
    if manifest.get("units", "mm") != "mm":
        raise CatalogError("Vertex uses millimetres (mm).")
    for key in ("description", "status", "version", "units", "thumbnail", "parameters",
                "dimensions", "validation", "appearance"):
        if not isinstance(manifest.get(key, ""), str):
            raise CatalogError(f"{key} must be text.")
    for key in ("tags", "notes", "assembly_notes"):
        values = manifest.get(key, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise CatalogError(f"{key} must be a list of text values.")
    if "attribution" in manifest:
        credit = manifest["attribution"]
        if not isinstance(credit, dict) or not all(isinstance(value, str) for value in credit.values()):
            raise CatalogError("Model credits must be text fields.")
        if not credit.get("creator", "").strip():
            raise CatalogError("Enter the original model creator.")
        for field in ("source", "license_url"):
            if field in credit:
                try:
                    url = urlsplit(credit[field])
                    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
                        raise ValueError
                except ValueError as exc:
                    raise CatalogError("Use a full HTTP or HTTPS link for the source and licence.") from exc
        if credit.get("license_url") and not credit.get("license", "").strip():
            raise CatalogError("Enter a licence name for the licence link.")
    if not isinstance(manifest.get("print_settings", {}), dict):
        raise CatalogError("print_settings must be an object.")
    if not manifest.get("parts"):
        raise CatalogError("Include at least one part.")
    for group in ("parts", "hardware"):
        ids = set()
        for item in manifest.get(group, []):
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
                raise CatalogError(f"Each entry in {group} needs a name.")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not ID_RE.fullmatch(item_id) or item_id in ids:
                raise CatalogError(f"Each entry in {group} needs a unique, valid id.")
            ids.add(item_id)
            quantity = item.get("quantity", 1)
            if type(quantity) is not int or quantity < 1:
                raise CatalogError("Quantities must be positive integers.")
    for part in manifest["parts"]:
        if not (part.get("assembly") or part.get("print")):
            raise CatalogError("Each part needs an assembly or print STL.")
        for key in ("assembly", "print", "cad", "thumbnail", "dimension_key"):
            if key in part and not isinstance(part[key], str):
                raise CatalogError(f"Part {key} must be text.")
        for key in ("assembly", "print"):
            if key in part and not part[key].lower().endswith(".stl"):
                raise CatalogError(f"Part {key} must point to an STL file.")
        if "color" in part and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(part["color"])):
            raise CatalogError("Use six-digit hex colours for parts.")
        for key in ("visible", "printable", "optional"):
            if key in part and not isinstance(part[key], bool):
                raise CatalogError(f"Part {key} must be true or false.")
        for key in ("explode", "dimensions_mm"):
            if key in part:
                validate_vector(part[key], key)
    if not isinstance(manifest.get("fixtures", []), list):
        raise CatalogError("fixtures must be a list.")
    for fixture in manifest.get("fixtures", []):
        if not isinstance(fixture, dict):
            raise CatalogError("Fixtures must be objects.")
        for key in ("size", "position", "rotation"):
            if key in fixture:
                validate_vector(fixture[key], key)
    for group in ("images", "documents", "files"):
        for item in manifest.get(group, []):
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise CatalogError(f"Each entry in {group} needs a path.")
    return project_id


def safe_relative(root: Path, value: str, *, allow_root: bool = False) -> Path:
    """Resolve a project path without traversal, hidden components or symlinks."""
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise CatalogError("Invalid relative file path", 403)
    if value == "." and allow_root:
        return root
    pure = PurePosixPath(value)
    # Inspect original components: PurePath otherwise normalises '.' silently.
    components = value.split("/")
    if pure.is_absolute() or any(not part or part in (".", "..") or part.startswith(".") for part in components):
        raise CatalogError("Only non-hidden paths inside the project are allowed", 403)
    candidate = root
    for part in components:
        candidate = candidate / part
        if candidate.is_symlink():
            raise CatalogError("Symbolic links are not exposed by the viewer", 403)
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise CatalogError("Path is outside the library", 403)
    return resolved


@dataclass
class ProjectRecord:
    root: Path
    manifest: dict[str, Any]


def hardware_items(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    seen = set()
    for item in manifest.get("hardware", []):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        item_id = item.get("id") or "item-" + hashlib.sha256(item["name"].encode()).hexdigest()[:12]
        if not isinstance(item_id, str) or not ID_RE.fullmatch(item_id) or item_id in seen:
            continue
        seen.add(item_id)
        items.append({**item, "id": item_id})
    return items


class PurchaseStore:
    """Persistent shopping lists keyed by canonical project ID."""
    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve()
        self.lock = threading.RLock()

    def read(self, project_id: str) -> dict[str, Any]:
        if not ID_RE.fullmatch(project_id):
            raise CatalogError("Invalid project id")
        with self.lock:
            path = safe_relative(self.root, project_id + ".json")
            if not path.exists():
                return {"purchased": {}, "updated_at": None}
            data = read_json(path)
            purchased = data.get("purchased")
            if not isinstance(purchased, dict) or any(not isinstance(v, bool) for v in purchased.values()):
                raise CatalogError("Saved purchase flags are invalid; the saved file was left unchanged", 500)
            return {"purchased": purchased, "updated_at": data.get("updated_at")}

    def update(self, project_id: str, changes: dict[str, bool], allowed: set[str]) -> dict[str, Any]:
        if not isinstance(changes, dict) or not changes or any(
                key not in allowed or not isinstance(value, bool) for key, value in changes.items()):
            raise CatalogError("Purchase changes must contain known hardware ids and true/false values")
        with self.lock:
            data = self.read(project_id)
            data["purchased"].update(changes)
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = safe_relative(self.root, project_id + ".json")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root,
                                                 prefix=".purchase-", suffix=".tmp", delete=False) as handle:
                    temporary = Path(handle.name)
                    json.dump({"schema_version": 1, **data}, handle, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            return data


class Catalog:
    def __init__(self, root: Path | str, state_dir: Path | None = None):
        self.root = Path(root).expanduser().resolve()
        self.purchases = PurchaseStore(state_dir or self.root / ".workshop-state")
        self.uploads = self.purchases.root / "projects"
        self.edits = self.purchases.root / "metadata"
        self.write_lock = threading.RLock()

    def registry(self) -> tuple[dict[str, Any], dict[str, ProjectRecord], list[str]]:
        """Re-read manifests, so adding or changing projects needs no restart."""
        errors: list[str] = []
        library_path = self.root / "library.json"
        if library_path.exists():
            if library_path.is_symlink():
                raise CatalogError("library.json must not be a symbolic link")
            library = read_json(library_path)
        else:
            library = {"schema_version": 1, "name": "3D Projects", "projects": ["."] if (self.root / "project.json").exists() else [],
                       "discover": ["projects"]}
        if library.get("schema_version", 1) != 1:
            raise CatalogError("Unsupported library schema_version; expected 1")
        explicit = library.get("projects", [])
        discover = library.get("discover", [])
        if not isinstance(explicit, list) or not isinstance(discover, list):
            raise CatalogError("library projects and discover must be arrays")

        roots: list[Path] = []
        for entry in explicit:
            relative = entry.get("path") if isinstance(entry, dict) else entry
            try:
                roots.append(safe_relative(self.root, relative, allow_root=True))
            except CatalogError as exc:
                errors.append(f"Project {relative!r}: {exc}")
        for relative in discover:
            try:
                directory = safe_relative(self.root, relative, allow_root=True)
                if not directory.is_dir():
                    continue
                for manifest_path in sorted(directory.rglob("project.json")):
                    # A recursive search must not expose hidden directories or symlink targets.
                    rel = manifest_path.relative_to(self.root).as_posix()
                    if any(part.startswith(".") for part in rel.split("/")):
                        continue
                    try:
                        safe_relative(self.root, rel)
                        roots.append(manifest_path.parent)
                    except CatalogError as exc:
                        errors.append(f"Discovery {rel!r}: {exc}")
            except (OSError, CatalogError) as exc:
                errors.append(f"Discovery {relative!r}: {exc}")

        if self.uploads.is_dir() and not self.uploads.is_symlink():
            for path in sorted(self.uploads.glob("*/project.json")):
                if not path.parent.name.startswith(".") and not path.parent.is_symlink():
                    roots.append(path.parent)

        projects: dict[str, ProjectRecord] = {}
        seen_roots: set[Path] = set()
        for project_root in roots:
            if project_root in seen_roots:
                continue
            seen_roots.add(project_root)
            try:
                manifest_path = safe_relative(project_root, "project.json")
                manifest = read_json(manifest_path)
                project_id = validate_manifest(manifest)
                if project_id in projects:
                    raise CatalogError(f"Duplicate project id {project_id!r}; ids must be unique")
                record = ProjectRecord(project_root, manifest)
                projects[project_id] = record
                patch = safe_relative(self.edits, project_id + ".json")
                if patch.exists():
                    changes = read_json(patch)
                    if not isinstance(changes.get("fields"), dict) or not isinstance(changes.get("removed"), list):
                        raise CatalogError("Invalid saved metadata.")
                    updated = {**manifest, **changes["fields"]}
                    for key in changes["removed"]:
                        updated.pop(key, None)
                    validate_manifest(updated, strict=True)
                    self.check_changes(manifest, updated)
                    record.manifest = updated
            except (CatalogError, TypeError) as exc:
                location = os.path.relpath(project_root, self.root)
                errors.append(f"{location}/project.json: {exc}")
        # Old project links can point to one canonical entry without creating
        # a second library card or a second set of purchase records.
        aliases = library.get("project_aliases", {})
        valid_aliases = {}
        if not isinstance(aliases, dict):
            errors.append("library project_aliases must be an object")
        else:
            for alias, target in aliases.items():
                if (not ID_RE.fullmatch(alias) or not isinstance(target, str)
                        or alias in projects or target not in projects):
                    errors.append(f"Invalid project alias {alias!r}: {target!r}")
                    continue
                valid_aliases[alias] = target
        library["project_aliases"] = valid_aliases
        return library, projects, errors

    def _project(self, project_id: str) -> ProjectRecord:
        library, projects, _ = self.registry()
        project_id = library["project_aliases"].get(project_id, project_id)
        if project_id not in projects:
            raise CatalogError("Project not found", 404)
        return projects[project_id]

    @classmethod
    def check_changes(cls, original, updated):
        if updated["id"] != original["id"]:
            raise CatalogError("Project IDs are permanent.")
        if cls._references(updated) - cls._references(original):
            raise CatalogError("Metadata may only reference files declared in the original project.")
        for field in ("parameters", "dimensions", "validation", "appearance"):
            if field in updated and updated[field] != original.get(field):
                raise CatalogError(f"Keep the original {field} file.")

    def metadata(self, project_id):
        manifest = self._project(project_id).manifest
        return {"manifest": manifest, "revision": self.revision(manifest)}

    @staticmethod
    def revision(manifest):
        content = json.dumps(manifest, sort_keys=True, allow_nan=False).encode()
        return hashlib.sha256(content).hexdigest()

    def save_metadata(self, project_id, data):
        with self.write_lock:
            record = self._project(project_id)
            if data.get("revision") != self.revision(record.manifest):
                raise CatalogError("This project changed. Reopen the editor to see the latest version.", 409)
            updated = data.get("manifest")
            validate_manifest(updated, strict=True)
            base = read_json(safe_relative(record.root, "project.json"))
            self.check_changes(base, updated)
            changes = {"fields": {key: value for key, value in updated.items() if base.get(key) != value},
                       "removed": sorted(base.keys() - updated.keys())}
            content = json.dumps(changes, ensure_ascii=False, indent=2, allow_nan=False).encode()
            if len(content) > MAX_JSON_BYTES:
                raise CatalogError("Project metadata exceeds 2 MiB.", 413)
            self.edits.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = safe_relative(self.edits, record.manifest["id"] + ".json")
            with tempfile.TemporaryDirectory(dir=self.edits) as directory:
                temporary = Path(directory) / "metadata.json"
                temporary.write_bytes(content)
                temporary.replace(target)
            return {"manifest": updated, "revision": self.revision(updated)}

    @staticmethod
    def _references(manifest: dict[str, Any]) -> set[str]:
        result = {"project.json"}
        for key in ("thumbnail", "parameters", "dimensions", "validation", "appearance"):
            if isinstance(manifest.get(key), str):
                result.add(manifest[key])
        for group in ("images", "documents", "files"):
            for item in manifest.get(group, []):
                if isinstance(item, dict) and isinstance(item.get("path"), str):
                    result.add(item["path"])
        for part in manifest.get("parts", []):
            if isinstance(part, dict):
                for key in ("assembly", "print", "cad", "thumbnail"):
                    if isinstance(part.get(key), str):
                        result.add(part[key])
        return result

    def asset(self, project_id: str, relative: str) -> Path:
        project = self._project(project_id)
        path = safe_relative(project.root, relative)
        if relative not in self._references(project.manifest):
            raise CatalogError("This file is not declared in the project manifest", 404)
        if not path.is_file():
            raise CatalogError("Project file not found", 404)
        return path

    @staticmethod
    def asset_url(project_id: str, relative: str) -> str:
        return f"/api/projects/{quote(project_id, safe='')}/assets/{quote(relative, safe='/')}"

    def detail(self, project_id: str, record: ProjectRecord | None = None) -> dict[str, Any]:
        record = record or self._project(project_id)
        manifest = record.manifest
        project_id = manifest["id"]
        errors: list[str] = []

        def url_for(relative: Any) -> str | None:
            if relative is None:
                return None
            try:
                path = safe_relative(record.root, relative)
                if not path.is_file():
                    raise CatalogError(f"Missing file: {relative}")
                return self.asset_url(project_id, relative)
            except CatalogError as exc:
                errors.append(str(exc))
                return None

        def metadata(key: str) -> dict[str, Any] | None:
            relative = manifest.get(key)
            if not relative:
                return None
            try:
                return read_json(safe_relative(record.root, relative))
            except CatalogError as exc:
                errors.append(f"{key}: {exc}")
                return None

        parameters = metadata("parameters")
        dimensions = metadata("dimensions")
        validation = metadata("validation")
        measured_parts = (dimensions or {}).get("parts", {})
        mesh_records = (validation or {}).get("meshes", {})
        if not isinstance(measured_parts, dict):
            errors.append("dimensions.parts must be a JSON object")
            measured_parts = {}
        if not isinstance(mesh_records, dict):
            errors.append("validation.meshes must be a JSON object")
            mesh_records = {}
        result = {key: value for key, value in manifest.items() if key not in ("parts", "images", "documents", "files")}
        result.update({"thumbnail_url": url_for(manifest.get("thumbnail")),
                       "manifest_url": self.asset_url(project_id, "project.json"),
                       "parameters_url": url_for(manifest.get("parameters")),
                       "dimensions_url": url_for(manifest.get("dimensions")),
                       "validation_url": url_for(manifest.get("validation")),
                       "appearance_url": url_for(manifest.get("appearance")),
                       "parameters_data": parameters, "dimensions_data": dimensions,
                       "validation_data": validation, "errors": errors, "parts": []})
        seen_parts: set[str] = set()
        for index, item in enumerate(manifest.get("parts", [])):
            if not isinstance(item, dict):
                errors.append(f"Part {index + 1} must be an object")
                continue
            part_id = item.get("id")
            if not isinstance(part_id, str) or not ID_RE.fullmatch(part_id) or part_id in seen_parts:
                errors.append(f"Part {index + 1} has a missing, invalid or duplicate id")
                continue
            seen_parts.add(part_id)
            part = dict(item)
            part.setdefault("name", part_id.replace("-", " ").replace("_", " ").title())
            part.setdefault("quantity", 1)
            part.setdefault("optional", False)
            part.setdefault("printable", True)
            part.setdefault("color", "#c9c1b3")
            for key in ("assembly", "print", "cad", "thumbnail"):
                relative = part.get(key)
                part[f"{key}_url"] = url_for(relative)
                part[f"{key}_filename"] = PurePosixPath(relative).name if isinstance(relative, str) else None
            if part["printable"] is False:
                part["print_url"] = None
                part["print_filename"] = None
            print_path = item.get("print")
            dimension_key = item.get("dimension_key") or (PurePosixPath(print_path).stem if isinstance(print_path, str) else part_id)
            measured = measured_parts.get(dimension_key, {}) if isinstance(dimension_key, str) else {}
            if not isinstance(measured, dict):
                measured = {}
            part["dimensions_mm"] = item.get("dimensions_mm") or measured.get("bounding_box")
            part["volume_mm3"] = item.get("volume_mm3") or measured.get("volume_mm3")
            part["solid_count"] = measured.get("solid_count")
            part["mesh_validation"] = mesh_records.get(part["print_filename"])
            result["parts"].append(part)
        for group in ("images", "documents", "files"):
            result[group] = []
            for item in manifest.get(group, []):
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    errors.append(f"A {group} entry needs a path")
                    continue
                result[group].append({**item, "url": url_for(item["path"]),
                                      "filename": PurePosixPath(item["path"]).name})
        result["part_count"] = len(result["parts"])
        result["printable_part_count"] = sum(not part.get("optional") and part.get("printable", True) for part in result["parts"])
        result["reference_part_count"] = sum(part.get("printable") is False for part in result["parts"])
        result["purchases_data"] = self.purchases.read(project_id)
        result["hardware"] = [{**item, "purchased": result["purchases_data"]["purchased"].get(item["id"], False)}
                              for item in hardware_items(manifest)]
        return result

    def set_purchases(self, project_id: str, changes: dict[str, bool]) -> dict[str, Any]:
        record = self._project(project_id)
        allowed = {item["id"] for item in hardware_items(record.manifest)}
        return self.purchases.update(record.manifest["id"], changes, allowed)

    def library(self) -> dict[str, Any]:
        library, records, errors = self.registry()
        summaries = []
        for project_id in records:
            detail = self.detail(project_id, records[project_id])
            summary = {key: detail.get(key) for key in (
                "id", "name", "description", "status", "category", "tags", "units", "thumbnail_url",
                "part_count", "printable_part_count", "reference_part_count", "errors")}
            if not summary["thumbnail_url"]:
                summary["thumbnail_url"] = next((image["url"] for image in detail["images"] if image.get("url")), None)
            summaries.append(summary)
        return {"name": library.get("name", "3D Projects"), "schema_version": 1,
                "projects": summaries, "project_aliases": library["project_aliases"], "errors": errors}
