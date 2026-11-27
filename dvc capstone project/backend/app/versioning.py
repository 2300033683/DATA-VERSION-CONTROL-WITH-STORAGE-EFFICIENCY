"""
Local-disk versioning engine, scoped per Supabase Auth user.
Supabase is authentication only; all project/version/chunk data is local.
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from git import Actor, Repo

from .chunking import iter_file_chunks

BASE_DIR = Path(__file__).parent.parent / "data"
USERS_DIR = BASE_DIR / "users"
GIT_AUTHOR = Actor("DVC Capstone Prototype", "prototype@dvc-capstone.local")


class StorageError(RuntimeError):
    """Raised when persistent local storage cannot be safely read or written."""


class ChunkIntegrityError(StorageError):
    """Raised when a stored chunk is missing or does not match its SHA-256."""


def _user_dir(user_id: str) -> Path:
    return USERS_DIR / user_id


def _projects_registry_path(user_id: str) -> Path:
    return _user_dir(user_id) / "projects.json"


def _projects_dir(user_id: str) -> Path:
    return _user_dir(user_id) / "projects"


def _project_dir(user_id: str, project_id: str) -> Path:
    return _projects_dir(user_id) / project_id


def _working_dir(user_id: str, project_id: str) -> Path:
    return _project_dir(user_id, project_id) / "working"


def _versions_dir(user_id: str, project_id: str) -> Path:
    return _project_dir(user_id, project_id) / "versions"


def _manifest_path(user_id: str, project_id: str) -> Path:
    return _project_dir(user_id, project_id) / "manifest.json"


def _chunk_store_dir(user_id: str, project_id: str) -> Path:
    return _project_dir(user_id, project_id) / "chunk_store"


def _dedup_manifest_path(user_id: str, project_id: str) -> Path:
    return _project_dir(user_id, project_id) / "dedup_manifest.json"


def _chunk_path(user_id: str, project_id: str, chunk_hash: str) -> Path:
    return _chunk_store_dir(user_id, project_id) / chunk_hash[:2] / chunk_hash


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "project"


def _read_json(path: Path) -> List[Dict]:
    if not path.exists():
        return []

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StorageError(f"Could not read storage file '{path.name}'.") from exc

    if not raw.strip():
        return []

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StorageError(
            f"Storage file '{path.name}' is corrupted and was not changed."
        ) from exc

    if not isinstance(data, list):
        raise StorageError(
            f"Storage file '{path.name}' has an invalid format and was not changed."
        )

    return data


def _write_json(path: Path, data: List[Dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")

    try:
        with open(temporary_path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except OSError as exc:
        raise StorageError(f"Could not safely write storage file '{path.name}'.") from exc
    finally:
        try:
            if temporary_path.exists():
                temporary_path.unlink()
        except OSError:
            pass


def _load_registry(user_id: str) -> List[Dict]:
    return _read_json(_projects_registry_path(user_id))


def _save_registry(user_id: str, registry: List[Dict]) -> None:
    _write_json(_projects_registry_path(user_id), registry)


def list_projects(user_id: str) -> List[Dict]:
    registry = _load_registry(user_id)

    for project in registry:
        project_id = project["id"]
        manifest = _load_manifest(user_id, project_id)
        dedup_manifest = _load_dedup_manifest(user_id, project_id)

        project["version_count"] = len(manifest)
        project["total_bytes"] = (
            manifest[-1]["cumulative_naive_bytes"] if manifest else 0
        )
        project["total_dedup_bytes"] = (
            dedup_manifest[-1]["cumulative_dedup_bytes"]
            if dedup_manifest
            else 0
        )

    return registry


def create_project(user_id: str, name: str) -> Dict:
    name = name.strip()
    if not name:
        raise ValueError("Project name cannot be empty")

    registry = _load_registry(user_id)
    base_slug = _slugify(name)
    slug = base_slug
    existing_ids = {project["id"] for project in registry}
    suffix = 2

    while slug in existing_ids:
        slug = f"{base_slug}-{suffix}"
        suffix += 1

    entry = {
        "id": slug,
        "name": name,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    registry.append(entry)
    _save_registry(user_id, registry)

    _working_dir(user_id, slug).mkdir(parents=True, exist_ok=True)
    _versions_dir(user_id, slug).mkdir(parents=True, exist_ok=True)

    repo = _ensure_repo(user_id, slug)
    try:
        _save_manifest(user_id, slug, [])
        _save_dedup_manifest(user_id, slug, [])
    finally:
        repo.close()

    return {
        **entry,
        "version_count": 0,
        "total_bytes": 0,
        "total_dedup_bytes": 0,
    }


def delete_project(user_id: str, project_id: str) -> None:
    registry = _load_registry(user_id)
    new_registry = [project for project in registry if project["id"] != project_id]

    if len(new_registry) == len(registry):
        raise KeyError(f"project {project_id} not found")

    _save_registry(user_id, new_registry)

    project_dir = _project_dir(user_id, project_id)
    if project_dir.exists():
        shutil.rmtree(project_dir)


def _assert_project_exists(user_id: str, project_id: str) -> None:
    if not any(project["id"] == project_id for project in _load_registry(user_id)):
        raise KeyError(f"project {project_id} not found")


def _ensure_dirs(user_id: str, project_id: str) -> None:
    _working_dir(user_id, project_id).mkdir(parents=True, exist_ok=True)
    _versions_dir(user_id, project_id).mkdir(parents=True, exist_ok=True)


def _ensure_repo(user_id: str, project_id: str) -> Repo:
    _ensure_dirs(user_id, project_id)
    working = _working_dir(user_id, project_id)

    if not (working / ".git").exists():
        repo = Repo.init(working)
        repo.index.commit(
            "Initialize repository",
            author=GIT_AUTHOR,
            committer=GIT_AUTHOR,
        )
        return repo

    return Repo(working)


def _load_manifest(user_id: str, project_id: str) -> List[Dict]:
    return _read_json(_manifest_path(user_id, project_id))


def _save_manifest(user_id: str, project_id: str, manifest: List[Dict]) -> None:
    _write_json(_manifest_path(user_id, project_id), manifest)


def _load_dedup_manifest(user_id: str, project_id: str) -> List[Dict]:
    return _read_json(_dedup_manifest_path(user_id, project_id))


def _save_dedup_manifest(
    user_id: str,
    project_id: str,
    manifest: List[Dict],
) -> None:
    _write_json(_dedup_manifest_path(user_id, project_id), manifest)


def _write_chunk_if_new(
    user_id: str,
    project_id: str,
    chunk_bytes: bytes,
) -> tuple[str, int]:
    chunk_hash = hashlib.sha256(chunk_bytes).hexdigest()
    path = _chunk_path(user_id, project_id, chunk_hash)

    if path.exists():
        return chunk_hash, 0

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(chunk_bytes)

    return chunk_hash, len(chunk_bytes)

def _copy_upload_to_working_file(source, destination: Path) -> None:
    """
    Copy bytes or an uploaded temporary file to disk in bounded buffers.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)

    with open(destination, "wb") as target:
        if isinstance(source, bytes):
            target.write(source)
            return

        source.seek(0)
        shutil.copyfileobj(source, target, length=1024 * 1024)

def _read_verified_chunk(
    user_id: str,
    project_id: str,
    version_id: int,
    expected_hash: str,
) -> bytes:
    path = _chunk_path(user_id, project_id, expected_hash)

    try:
        chunk_bytes = path.read_bytes()
    except FileNotFoundError as exc:
        raise ChunkIntegrityError(
            f"Chunk is missing while reconstructing version {version_id}: "
            f"{expected_hash}."
        ) from exc
    except OSError as exc:
        raise ChunkIntegrityError(
            f"Chunk could not be read while reconstructing version {version_id}: "
            f"{expected_hash}."
        ) from exc

    if hashlib.sha256(chunk_bytes).hexdigest() != expected_hash:
        raise ChunkIntegrityError(
            f"Chunk failed SHA-256 verification while reconstructing version "
            f"{version_id}: {expected_hash}."
        )

    return chunk_bytes


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0

    total = 0
    for root, _directories, files in os.walk(path):
        for name in files:
            total += (Path(root) / name).stat().st_size

    return total


def _list_files(path: Path) -> List[Dict]:
    entries = []

    for root, _directories, files in os.walk(path):
        for name in files:
            file_path = Path(root) / name
            entries.append(
                {
                    "path": file_path.relative_to(path).as_posix(),
                    "size_bytes": file_path.stat().st_size,
                }
            )

    return sorted(entries, key=lambda entry: entry["path"])


def _normalize_upload_path(raw: str) -> str | None:
    if not raw or "\x00" in raw:
        raise ValueError("Invalid file name")

    path = raw.replace("\\", "/")

    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ValueError(f"Absolute paths are not allowed: {raw!r}")

    parts = [part for part in path.split("/") if part not in ("", ".")]

    if not parts:
        raise ValueError("Invalid file name")

    if any(part == ".." for part in parts):
        raise ValueError(f"'..' is not allowed in file paths: {raw!r}")

    if any(part.lower() == ".git" for part in parts):
        return None

    return "/".join(parts)


def _clean_upload(uploaded_files: Dict[str, bytes]) -> Dict[str, bytes]:
    clean: Dict[str, bytes] = {}

    for raw_path, content in uploaded_files.items():
        path = _normalize_upload_path(raw_path)
        if path is not None:
            clean[path] = content

    if not clean:
        raise ValueError("No files to save")

    directories = {
        "/".join(path.split("/")[:index])
        for path in clean
        for index in range(1, len(path.split("/")))
    }

    conflict = directories & set(clean)
    if conflict:
        raise ValueError(
            "Conflicting paths (file and folder share a name): "
            f"{sorted(conflict)[0]!r}"
        )

    return clean


def save_version(
    user_id: str,
    project_id: str,
    uploaded_files: Dict[str, bytes],
    message: str,
) -> Dict:
    _assert_project_exists(user_id, project_id)
    uploaded_files = _clean_upload(uploaded_files)

    manifest = _load_manifest(user_id, project_id)
    dedup_manifest = _load_dedup_manifest(user_id, project_id)

    if len(manifest) != len(dedup_manifest):
        raise StorageError(
            "Version metadata is inconsistent. No new version was saved; "
            "reconciliation is required before continuing."
        )

    _ensure_dirs(user_id, project_id)
    repo = _ensure_repo(user_id, project_id)
    working = _working_dir(user_id, project_id)
    versions_dir = _versions_dir(user_id, project_id)
    version_id = max((entry["id"] for entry in manifest), default=0) + 1

    for item in working.iterdir():
        if item.name == ".git":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()

    for relative_path, source in uploaded_files.items():
        _copy_upload_to_working_file(
        source,
        working / relative_path,
        )

    commit_message = message.strip() or "Unnamed version"

    try:
        repo.git.add(A=True)

        if repo.is_dirty(untracked_files=True) or not repo.head.is_valid():
            commit = repo.index.commit(
                commit_message,
                author=GIT_AUTHOR,
                committer=GIT_AUTHOR,
            )
            commit_hash = commit.hexsha
        else:
            commit_hash = repo.head.commit.hexsha
    finally:
        repo.close()

    dedup_files = {}
    new_bytes_written = 0

    for relative_path in uploaded_files:
        working_file = working / relative_path
        chunk_hashes = []

        with open(working_file, "rb") as handle:
            for chunk in iter_file_chunks(handle):
                chunk_hash, written = _write_chunk_if_new(
                    user_id,
                    project_id,
                    chunk,
                )
                chunk_hashes.append(chunk_hash)
                new_bytes_written += written

        dedup_files[relative_path] = {
            "chunk_hashes": chunk_hashes,
            "size_bytes": working_file.stat().st_size,
        }

    snapshot_dir = versions_dir / f"v{version_id}"
    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)

    shutil.copytree(
        working,
        snapshot_dir,
        ignore=shutil.ignore_patterns(".git"),
    )

    total_size = _dir_size_bytes(snapshot_dir)
    file_count = sum(len(files) for _, _, files in os.walk(snapshot_dir))
    created_at = datetime.now(timezone.utc).isoformat()

    entry = {
        "id": version_id,
        "message": commit_message,
        "commit_hash": commit_hash,
        "created_at": created_at,
        "file_count": file_count,
        "total_size_bytes": total_size,
        "cumulative_naive_bytes": (
            manifest[-1]["cumulative_naive_bytes"] if manifest else 0
        ) + total_size,
    }

    dedup_entry = {
        "id": version_id,
        "message": commit_message,
        "commit_hash": commit_hash,
        "created_at": created_at,
        "file_count": file_count,
        "total_logical_bytes": total_size,
        "new_bytes_written": new_bytes_written,
        "cumulative_dedup_bytes": _dir_size_bytes(
            _chunk_store_dir(user_id, project_id)
        ),
        "files": dedup_files,
    }

    dedup_manifest.append(dedup_entry)
    _save_dedup_manifest(user_id, project_id, dedup_manifest)

    manifest.append(entry)
    _save_manifest(user_id, project_id, manifest)

    return entry

def _referenced_chunk_hashes(dedup_manifest: List[Dict]) -> set[str]:
    return {
        chunk_hash
        for version in dedup_manifest
        for file_info in version.get("files", {}).values()
        for chunk_hash in file_info["chunk_hashes"]
    }


def _recalculate_retained_totals(
    manifest: List[Dict],
    dedup_manifest: List[Dict],
    user_id: str,
    project_id: str,
) -> None:
    naive_total = 0

    for entry in manifest:
        naive_total += entry["total_size_bytes"]
        entry["cumulative_naive_bytes"] = naive_total

    seen_hashes = set()
    dedup_total = 0

    for entry in dedup_manifest:
        for file_info in entry.get("files", {}).values():
            for chunk_hash in file_info["chunk_hashes"]:
                if chunk_hash in seen_hashes:
                    continue

                path = _chunk_path(user_id, project_id, chunk_hash)
                if not path.exists():
                    raise StorageError(
                        "Cannot delete a version because retained chunk data is missing."
                    )

                seen_hashes.add(chunk_hash)
                dedup_total += path.stat().st_size

        entry["cumulative_dedup_bytes"] = dedup_total


def _garbage_collect_unreachable_chunks(
    user_id: str,
    project_id: str,
    reachable_hashes: set[str],
) -> tuple[int, int]:
    """
    Remove only chunks not referenced by retained versions.

    Returns (deleted_chunk_count, reclaimed_bytes).
    """
    chunk_store = _chunk_store_dir(user_id, project_id)

    if not chunk_store.exists():
        return 0, 0

    deleted_chunk_count = 0
    reclaimed_bytes = 0

    for path in chunk_store.rglob("*"):
        if not path.is_file() or path.name in reachable_hashes:
            continue

        reclaimed_bytes += path.stat().st_size
        path.unlink()
        deleted_chunk_count += 1

    for path in sorted(chunk_store.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()

    return deleted_chunk_count, reclaimed_bytes


def delete_version(user_id: str, project_id: str, version_id: int) -> Dict:
    """
    Delete one historical version without breaking retained versions.

    Version IDs are never reused. A future save uses max(existing ID) + 1.
    """
    _assert_project_exists(user_id, project_id)

    manifest = _load_manifest(user_id, project_id)
    dedup_manifest = _load_dedup_manifest(user_id, project_id)

    manifest_ids = {entry["id"] for entry in manifest}
    dedup_ids = {entry["id"] for entry in dedup_manifest}

    if manifest_ids != dedup_ids:
        raise StorageError(
            "Version metadata is inconsistent. No version was deleted; "
            "reconciliation is required before continuing."
        )

    if version_id not in manifest_ids:
        raise KeyError(f"version {version_id} not found")

    remaining_manifest = [
        entry for entry in manifest if entry["id"] != version_id
    ]
    remaining_dedup_manifest = [
        entry for entry in dedup_manifest if entry["id"] != version_id
    ]

    # Confirm every retained chunk exists before publishing deletion metadata.
    _recalculate_retained_totals(
        remaining_manifest,
        remaining_dedup_manifest,
        user_id,
        project_id,
    )

    reachable_hashes = _referenced_chunk_hashes(remaining_dedup_manifest)

    # Publish retained metadata first. If garbage collection later fails,
    # only unreachable leftovers remain; no retained version is harmed.
    _save_dedup_manifest(user_id, project_id, remaining_dedup_manifest)
    _save_manifest(user_id, project_id, remaining_manifest)

    snapshot_dir = _versions_dir(user_id, project_id) / f"v{version_id}"
    snapshot_deleted = False

    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)
        snapshot_deleted = True

    deleted_chunk_count, reclaimed_bytes = _garbage_collect_unreachable_chunks(
        user_id,
        project_id,
        reachable_hashes,
    )

    return {
        "deleted_version_id": version_id,
        "snapshot_deleted": snapshot_deleted,
        "deleted_chunk_count": deleted_chunk_count,
        "reclaimed_bytes": reclaimed_bytes,
        "remaining_version_ids": [
            entry["id"] for entry in remaining_manifest
        ],
    }


def list_versions(user_id: str, project_id: str) -> List[Dict]:
    _assert_project_exists(user_id, project_id)
    return _load_manifest(user_id, project_id)


def get_version(user_id: str, project_id: str, version_id: int) -> Dict:
    _assert_project_exists(user_id, project_id)

    for entry in _load_manifest(user_id, project_id):
        if entry["id"] == version_id:
            files = _list_files(
                _versions_dir(user_id, project_id) / f"v{version_id}"
            )
            return {**entry, "files": files}

    raise KeyError(f"version {version_id} not found")


def get_version_dir(user_id: str, project_id: str, version_id: int) -> Path:
    _assert_project_exists(user_id, project_id)
    snapshot_dir = _versions_dir(user_id, project_id) / f"v{version_id}"

    if not snapshot_dir.exists():
        raise KeyError(f"version {version_id} not found")

    return snapshot_dir


def download_naive_zip(user_id: str, project_id: str, version_id: int) -> Path:
    return get_version_dir(user_id, project_id, version_id)


def storage_growth(user_id: str, project_id: str) -> List[Dict]:
    _assert_project_exists(user_id, project_id)
    return [
        {
            "version": entry["id"],
            "cumulative_naive_bytes": entry["cumulative_naive_bytes"],
        }
        for entry in _load_manifest(user_id, project_id)
    ]


def dedup_storage_growth(user_id: str, project_id: str) -> List[Dict]:
    _assert_project_exists(user_id, project_id)
    return [
        {
            "version": entry["id"],
            "cumulative_dedup_bytes": entry["cumulative_dedup_bytes"],
        }
        for entry in _load_dedup_manifest(user_id, project_id)
    ]


def get_dedup_version(user_id: str, project_id: str, version_id: int) -> Dict:
    _assert_project_exists(user_id, project_id)

    for entry in _load_dedup_manifest(user_id, project_id):
        if entry["id"] == version_id:
            return entry

    raise KeyError(f"dedup version {version_id} not found")


def reconstruct_version_files(
    user_id: str,
    project_id: str,
    version_id: int,
) -> Dict[str, bytes]:
    entry = get_dedup_version(user_id, project_id, version_id)

    return {
        relative_path: b"".join(
            _read_verified_chunk(
                user_id,
                project_id,
                version_id,
                chunk_hash,
            )
            for chunk_hash in file_info["chunk_hashes"]
        )
        for relative_path, file_info in entry["files"].items()
    }


def scrub_project_chunks(user_id: str, project_id: str) -> Dict:
    _assert_project_exists(user_id, project_id)
    dedup_manifest = _load_dedup_manifest(user_id, project_id)
    references: Dict[str, List[Dict]] = {}

    for version in dedup_manifest:
        for relative_path, file_info in version.get("files", {}).items():
            for chunk_hash in file_info["chunk_hashes"]:
                references.setdefault(chunk_hash, []).append(
                    {"version_id": version["id"], "path": relative_path}
                )

    issues = []

    for chunk_hash, chunk_references in references.items():
        path = _chunk_path(user_id, project_id, chunk_hash)

        try:
            chunk_bytes = path.read_bytes()
        except FileNotFoundError:
            issues.append(
                {
                    "chunk_hash": chunk_hash,
                    "status": "missing",
                    "references": chunk_references,
                }
            )
            continue
        except OSError:
            issues.append(
                {
                    "chunk_hash": chunk_hash,
                    "status": "unreadable",
                    "references": chunk_references,
                }
            )
            continue

        if hashlib.sha256(chunk_bytes).hexdigest() != chunk_hash:
            issues.append(
                {
                    "chunk_hash": chunk_hash,
                    "status": "hash_mismatch",
                    "references": chunk_references,
                }
            )

    return {
        "project_id": project_id,
        "versions_checked": len(dedup_manifest),
        "unique_chunks_checked": len(references),
        "ok": not issues,
        "issues": issues,
    }


def _replace_chunk_atomically(path: Path, chunk_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")

    try:
        with open(temporary_path, "wb") as handle:
            handle.write(chunk_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except OSError as exc:
        raise StorageError(f"Could not safely repair chunk '{path.name}'.") from exc
    finally:
        try:
            if temporary_path.exists():
                temporary_path.unlink()
        except OSError:
            pass


def repair_chunk_from_git(
    user_id: str,
    project_id: str,
    chunk_hash: str,
) -> Dict:
    _assert_project_exists(user_id, project_id)
    references = []

    for version in _load_dedup_manifest(user_id, project_id):
        for relative_path, file_info in version.get("files", {}).items():
            if chunk_hash in file_info["chunk_hashes"]:
                references.append(
                    {
                        "version_id": version["id"],
                        "commit_hash": version["commit_hash"],
                        "path": relative_path,
                    }
                )

    if not references:
        return {
            "chunk_hash": chunk_hash,
            "repaired": False,
            "reason": "chunk_not_referenced",
        }

    try:
        repo = Repo(_working_dir(user_id, project_id))
    except Exception as exc:
        raise StorageError(
            "Git recovery source is unavailable; no chunk was repaired."
        ) from exc

    attempted_references = []

    try:
        for reference in references:
            attempted_references.append(
                {
                    "version_id": reference["version_id"],
                    "path": reference["path"],
                }
            )

            try:
                commit = repo.commit(reference["commit_hash"])
                blob = commit.tree / reference["path"]
                source_file_bytes = blob.data_stream.read()
            except Exception:
                continue

            for candidate_chunk in chunk_content(source_file_bytes):
                if hashlib.sha256(candidate_chunk).hexdigest() != chunk_hash:
                    continue

                _replace_chunk_atomically(
                    _chunk_path(user_id, project_id, chunk_hash),
                    candidate_chunk,
                )

                return {
                    "chunk_hash": chunk_hash,
                    "repaired": True,
                    "source": "git",
                    "reference": {
                        "version_id": reference["version_id"],
                        "path": reference["path"],
                    },
                }

        return {
            "chunk_hash": chunk_hash,
            "repaired": False,
            "reason": "matching_chunk_not_found_in_git",
            "attempted_references": attempted_references,
        }
    finally:
        repo.close()


def _read_text_safe(path: Path) -> List[str] | None:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.readlines()
    except (UnicodeDecodeError, FileNotFoundError):
        return None


def diff_versions(
    user_id: str,
    project_id: str,
    from_id: int,
    to_id: int,
) -> List[Dict]:
    from_dir = get_version_dir(user_id, project_id, from_id)
    to_dir = get_version_dir(user_id, project_id, to_id)

    from_files = {entry["path"] for entry in _list_files(from_dir)}
    to_files = {entry["path"] for entry in _list_files(to_dir)}
    results = []

    for path in sorted(from_files | to_files):
        if path not in to_files:
            results.append({"path": path, "status": "removed", "diff": None})
            continue

        if path not in from_files:
            results.append({"path": path, "status": "added", "diff": None})
            continue

        old_lines = _read_text_safe(from_dir / path)
        new_lines = _read_text_safe(to_dir / path)

        if old_lines is None or new_lines is None:
            same = (from_dir / path).stat().st_size == (to_dir / path).stat().st_size
            results.append(
                {
                    "path": path,
                    "status": "unchanged" if same else "modified",
                    "diff": None,
                }
            )
            continue

        if old_lines == new_lines:
            results.append({"path": path, "status": "unchanged", "diff": None})
            continue

        diff_text = "".join(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"v{from_id}/{path}",
                tofile=f"v{to_id}/{path}",
            )
        )
        results.append({"path": path, "status": "modified", "diff": diff_text})

    return results


def git_log(user_id: str, project_id: str) -> List[Dict]:
    _assert_project_exists(user_id, project_id)
    repo = _ensure_repo(user_id, project_id)

    try:
        return [
            {
                "hash": commit.hexsha[:10],
                "message": commit.message.strip(),
                "author": commit.author.name,
                "date": datetime.fromtimestamp(
                    commit.committed_date,
                    tz=timezone.utc,
                ).isoformat(),
            }
            for commit in repo.iter_commits()
        ]
    finally:
        repo.close()