import hashlib
import json

import pytest

from app import versioning


def _create_one_chunk_version(tmp_path, monkeypatch, content=b"original chunk"):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "test-user"
    project_id = "test-project"
    version_id = 1
    chunk_hash = hashlib.sha256(content).hexdigest()

    versioning._save_registry(
        user_id,
        [{"id": project_id, "name": "Test Project"}],
    )

    chunk_path = versioning._chunk_path(user_id, project_id, chunk_hash)
    chunk_path.parent.mkdir(parents=True, exist_ok=True)
    chunk_path.write_bytes(content)

    versioning._save_dedup_manifest(
        user_id,
        project_id,
        [
            {
                "id": version_id,
                "files": {
                    "example.txt": {
                        "chunk_hashes": [chunk_hash],
                        "size_bytes": len(content),
                    }
                },
            }
        ],
    )

    return user_id, project_id, version_id, chunk_path


def test_read_json_returns_empty_list_when_file_is_missing(tmp_path):
    assert versioning._read_json(tmp_path / "missing.json") == []


def test_read_json_returns_empty_list_when_file_is_empty(tmp_path):
    path = tmp_path / "projects.json"
    path.write_text("", encoding="utf-8")

    assert versioning._read_json(path) == []


def test_read_json_returns_empty_list_when_file_contains_only_whitespace(tmp_path):
    path = tmp_path / "projects.json"
    path.write_text(" \n\t ", encoding="utf-8")

    assert versioning._read_json(path) == []


def test_read_json_rejects_non_empty_corrupt_json_without_changing_it(tmp_path):
    path = tmp_path / "projects.json"
    corrupt_content = '[{"id": "project-1"'
    path.write_text(corrupt_content, encoding="utf-8")

    with pytest.raises(versioning.StorageError, match="projects.json.*corrupted"):
        versioning._read_json(path)

    assert path.read_text(encoding="utf-8") == corrupt_content


def test_read_json_rejects_valid_json_with_wrong_top_level_type(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text('{"not": "a list"}', encoding="utf-8")

    with pytest.raises(versioning.StorageError, match="manifest.json.*invalid format"):
        versioning._read_json(path)


def test_write_json_creates_valid_json_and_replaces_old_contents(tmp_path):
    path = tmp_path / "projects.json"
    expected = [{"id": "new-project", "name": "New Project"}]
    path.write_text('[{"id": "old-project"}]', encoding="utf-8")

    versioning._write_json(path, expected)

    assert json.loads(path.read_text(encoding="utf-8")) == expected
    assert versioning._read_json(path) == expected


def test_write_json_leaves_no_temporary_file_after_success(tmp_path):
    path = tmp_path / "dedup_manifest.json"

    versioning._write_json(path, [])

    assert path.exists()
    assert list(tmp_path.glob(".dedup_manifest.json.*.tmp")) == []


def test_reconstruct_version_returns_original_chunk_when_hash_matches(
    tmp_path,
    monkeypatch,
):
    user_id, project_id, version_id, _ = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )

    files = versioning.reconstruct_version_files(
        user_id,
        project_id,
        version_id,
    )

    assert files == {"example.txt": b"original chunk"}


def test_reconstruct_version_fails_safely_when_chunk_is_missing(
    tmp_path,
    monkeypatch,
):
    user_id, project_id, version_id, chunk_path = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )
    chunk_path.unlink()

    with pytest.raises(versioning.ChunkIntegrityError, match="Chunk is missing"):
        versioning.reconstruct_version_files(
            user_id,
            project_id,
            version_id,
        )


def test_reconstruct_version_fails_safely_when_chunk_is_corrupted(
    tmp_path,
    monkeypatch,
):
    user_id, project_id, version_id, chunk_path = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )
    chunk_path.write_bytes(b"damaged chunk")

    with pytest.raises(
        versioning.ChunkIntegrityError,
        match="failed SHA-256 verification",
    ):
        versioning.reconstruct_version_files(
            user_id,
            project_id,
            version_id,
        )


def test_save_version_stops_before_any_write_when_manifests_are_out_of_sync(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "test-user"
    project_id = "test-project"

    versioning.create_project(user_id, "Test Project")
    versioning._save_dedup_manifest(
        user_id,
        project_id,
        [{"id": 1, "files": {}}],
    )

    with pytest.raises(versioning.StorageError, match="metadata is inconsistent"):
        versioning.save_version(
            user_id,
            project_id,
            {"example.txt": b"new content"},
            "Version one",
        )

    assert versioning._load_manifest(user_id, project_id) == []
    assert len(versioning._load_dedup_manifest(user_id, project_id)) == 1
    assert not (versioning._working_dir(user_id, project_id) / "example.txt").exists()


def test_save_version_does_not_publish_normal_manifest_when_dedup_save_fails(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "test-user"
    project_id = "test-project"
    versioning.create_project(user_id, "Test Project")

    def fail_dedup_manifest_write(*_args, **_kwargs):
        raise versioning.StorageError("Simulated dedup-manifest write failure")

    monkeypatch.setattr(
        versioning,
        "_save_dedup_manifest",
        fail_dedup_manifest_write,
    )

    with pytest.raises(versioning.StorageError, match="Simulated"):
        versioning.save_version(
            user_id,
            project_id,
            {"example.txt": b"new content"},
            "Version one",
        )

    assert versioning._load_manifest(user_id, project_id) == []
    assert versioning._load_dedup_manifest(user_id, project_id) == []

    snapshot = versioning._versions_dir(user_id, project_id) / "v1" / "example.txt"
    assert snapshot.read_bytes() == b"new content"


def test_scrub_project_reports_healthy_referenced_chunk(tmp_path, monkeypatch):
    user_id, project_id, _version_id, _chunk_path = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )

    result = versioning.scrub_project_chunks(user_id, project_id)

    assert result["project_id"] == project_id
    assert result["versions_checked"] == 1
    assert result["unique_chunks_checked"] == 1
    assert result["ok"] is True
    assert result["issues"] == []


def test_scrub_project_reports_missing_chunk_without_changing_storage(
    tmp_path,
    monkeypatch,
):
    user_id, project_id, _version_id, chunk_path = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )
    chunk_path.unlink()

    result = versioning.scrub_project_chunks(user_id, project_id)

    assert result["ok"] is False
    assert result["issues"][0]["status"] == "missing"
    assert result["issues"][0]["references"] == [
        {"version_id": 1, "path": "example.txt"}
    ]


def test_scrub_project_reports_hash_mismatch_without_changing_storage(
    tmp_path,
    monkeypatch,
):
    user_id, project_id, _version_id, chunk_path = _create_one_chunk_version(
        tmp_path,
        monkeypatch,
    )
    chunk_path.write_bytes(b"damaged chunk")

    result = versioning.scrub_project_chunks(user_id, project_id)

    assert result["ok"] is False
    assert result["issues"][0]["status"] == "hash_mismatch"
    assert chunk_path.read_bytes() == b"damaged chunk"


def _create_saved_project_with_one_version(tmp_path, monkeypatch):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "repair-user"
    project = versioning.create_project(user_id, "Repair Project")
    project_id = project["id"]
    content = b"content that Git can use to repair the chunk"

    versioning.save_version(
        user_id,
        project_id,
        {"example.txt": content},
        "Save recoverable version",
    )

    dedup_version = versioning.get_dedup_version(user_id, project_id, 1)
    chunk_hash = dedup_version["files"]["example.txt"]["chunk_hashes"][0]
    chunk_path = versioning._chunk_path(user_id, project_id, chunk_hash)

    return user_id, project_id, chunk_hash, chunk_path, content


def test_repair_chunk_from_git_restores_missing_chunk(tmp_path, monkeypatch):
    user_id, project_id, chunk_hash, chunk_path, content = (
        _create_saved_project_with_one_version(tmp_path, monkeypatch)
    )
    chunk_path.unlink()

    result = versioning.repair_chunk_from_git(
        user_id,
        project_id,
        chunk_hash,
    )

    assert result["repaired"] is True
    assert result["source"] == "git"
    assert chunk_path.read_bytes() == content
    assert versioning.reconstruct_version_files(user_id, project_id, 1) == {
        "example.txt": content
    }


def test_repair_chunk_from_git_replaces_corrupted_chunk(tmp_path, monkeypatch):
    user_id, project_id, chunk_hash, chunk_path, content = (
        _create_saved_project_with_one_version(tmp_path, monkeypatch)
    )
    chunk_path.write_bytes(b"corrupted chunk")

    result = versioning.repair_chunk_from_git(
        user_id,
        project_id,
        chunk_hash,
    )

    assert result["repaired"] is True
    assert chunk_path.read_bytes() == content
    assert versioning.scrub_project_chunks(user_id, project_id)["ok"] is True


def test_repair_chunk_from_git_refuses_unreferenced_hash(tmp_path, monkeypatch):
    user_id, project_id, _chunk_hash, _chunk_path, _content = (
        _create_saved_project_with_one_version(tmp_path, monkeypatch)
    )

    result = versioning.repair_chunk_from_git(
        user_id,
        project_id,
        "0" * 64,
    )

    assert result == {
        "chunk_hash": "0" * 64,
        "repaired": False,
        "reason": "chunk_not_referenced",
    }

def test_delete_version_keeps_retained_version_reconstructable_and_collects_chunks(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "delete-user"
    project = versioning.create_project(user_id, "Delete Project")
    project_id = project["id"]

    version_one_content = b"first version content" * 40
    version_two_content = b"second version content" * 40

    versioning.save_version(
        user_id,
        project_id,
        {"example.txt": version_one_content},
        "Version one",
    )
    versioning.save_version(
        user_id,
        project_id,
        {"example.txt": version_two_content},
        "Version two",
    )

    version_one_hashes = set(
        versioning.get_dedup_version(user_id, project_id, 1)["files"]["example.txt"][
            "chunk_hashes"
        ]
    )

    result = versioning.delete_version(user_id, project_id, 1)

    assert result["deleted_version_id"] == 1
    assert result["snapshot_deleted"] is True
    assert result["remaining_version_ids"] == [2]
    assert not (versioning._versions_dir(user_id, project_id) / "v1").exists()
    assert [entry["id"] for entry in versioning.list_versions(user_id, project_id)] == [2]
    assert versioning.reconstruct_version_files(user_id, project_id, 2) == {
        "example.txt": version_two_content
    }

    retained_hashes = versioning._referenced_chunk_hashes(
        versioning._load_dedup_manifest(user_id, project_id)
    )

    for chunk_hash in version_one_hashes - retained_hashes:
        assert not versioning._chunk_path(
            user_id,
            project_id,
            chunk_hash,
        ).exists()


def test_delete_version_uses_next_unused_version_id(tmp_path, monkeypatch):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_id = "stable-id-user"
    project = versioning.create_project(user_id, "Stable IDs")
    project_id = project["id"]

    versioning.save_version(
        user_id,
        project_id,
        {"example.txt": b"version one"},
        "Version one",
    )
    versioning.save_version(
        user_id,
        project_id,
        {"example.txt": b"version two"},
        "Version two",
    )

    versioning.delete_version(user_id, project_id, 1)

    entry = versioning.save_version(
        user_id,
        project_id,
        {"example.txt": b"version three"},
        "Version three",
    )

    assert entry["id"] == 3
    assert [entry["id"] for entry in versioning.list_versions(user_id, project_id)] == [
        2,
        3,
    ]