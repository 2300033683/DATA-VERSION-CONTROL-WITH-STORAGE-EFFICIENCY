"""
CLOUD-119 API. Supabase is authentication only; project data remains local.
"""
import io
import zipfile
from fastapi.concurrency import run_in_threadpool
from typing import List

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from . import versioning
from .auth import get_current_user_id
from .schemas import (
    CreateProjectRequest,
    DedupStoragePoint,
    DiffResponse,
    ProjectSummary,
    SaveVersionResponse,
    StoragePoint,
    VersionDetail,
    VersionSummary,
)

app = FastAPI(
    title="DVC Capstone Prototype API",
    description="CLOUD-119 -- multi-project, multi-user local-disk versioning",
    version="0.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(versioning.StorageError)
async def storage_error_handler(
    _request: Request,
    _exc: versioning.StorageError,
) -> JSONResponse:
    """
    Never expose an empty/corrupt JSON file as a false client validation error.
    The CORS header lets the frontend display this controlled 500 response.
    """
    return JSONResponse(
        status_code=500,
        content={
            "detail": (
                "Local storage is unavailable or corrupted. "
                "No storage data was changed."
            )
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/projects", response_model=List[ProjectSummary])
def get_projects(user_id: str = Depends(get_current_user_id)):
    return versioning.list_projects(user_id)


@app.post("/api/projects", response_model=ProjectSummary)
def post_project(
    body: CreateProjectRequest,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.create_project(user_id, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/projects/{project_id}")
def remove_project(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        versioning.delete_project(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc

    return {"status": "deleted"}


@app.post(
    "/api/projects/{project_id}/versions",
    response_model=SaveVersionResponse,
)
async def create_version(
    project_id: str,
    message: str = Form(...),
    files: List[UploadFile] = File(...),
    user_id: str = Depends(get_current_user_id),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    uploaded = {}
    for file in files:
        uploaded[file.filename.replace("\\", "/")] = file.file

    try:
        entry = await run_in_threadpool(
            versioning.save_version,
            user_id,
            project_id,
            uploaded,
            message,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"version": entry}


@app.get(
    "/api/projects/{project_id}/versions",
    response_model=List[VersionSummary],
)
def get_versions(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.list_versions(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


@app.delete("/api/projects/{project_id}/versions/{version_id}")
def remove_version(
    project_id: str,
    version_id: int,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.delete_version(user_id, project_id, version_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Version not found") from exc

@app.get(
    "/api/projects/{project_id}/versions/{version_id}",
    response_model=VersionDetail,
)
def get_version_detail(
    project_id: str,
    version_id: int,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.get_version(user_id, project_id, version_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Version not found") from exc


@app.get("/api/projects/{project_id}/versions/{version_id}/download")
def download_version(
    project_id: str,
    version_id: int,
    user_id: str = Depends(get_current_user_id),
):
    try:
        snapshot_dir = versioning.download_naive_zip(
            user_id,
            project_id,
            version_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Version not found") from exc

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in snapshot_dir.rglob("*"):
            if path.is_file():
                archive.write(
                    path,
                    arcname=path.relative_to(snapshot_dir).as_posix(),
                )

    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{project_id}-version-{version_id}.zip"'
            )
        },
    )


@app.get("/api/projects/{project_id}/versions/{version_id}/download-dedup")
def download_version_from_dedup(
    project_id: str,
    version_id: int,
    user_id: str = Depends(get_current_user_id),
):
    try:
        files = versioning.reconstruct_version_files(
            user_id,
            project_id,
            version_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Version not found") from exc

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative_path, content in files.items():
            archive.writestr(relative_path, content)

    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{project_id}-v{version_id}-dedup.zip"'
            )
        },
    )


@app.get(
    "/api/projects/{project_id}/stats/storage-growth",
    response_model=List[StoragePoint],
)
def storage_growth(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.storage_growth(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


@app.get(
    "/api/projects/{project_id}/stats/dedup-growth",
    response_model=List[DedupStoragePoint],
)
def dedup_growth(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.dedup_storage_growth(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


@app.get("/api/projects/{project_id}/integrity/scrub")
def scrub_project_integrity(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.scrub_project_chunks(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc

@app.post("/api/projects/{project_id}/integrity/repair/{chunk_hash}")
def repair_project_chunk(
    project_id: str,
    chunk_hash: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.repair_chunk_from_git(
            user_id,
            project_id,
            chunk_hash,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


@app.get("/api/projects/{project_id}/diff", response_model=DiffResponse)
def diff(
    project_id: str,
    from_version: int,
    to_version: int,
    user_id: str = Depends(get_current_user_id),
):
    try:
        files = versioning.diff_versions(
            user_id,
            project_id,
            from_version,
            to_version,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Project or version not found",
        ) from exc

    return {
        "from_version": from_version,
        "to_version": to_version,
        "files": files,
    }


@app.get("/api/projects/{project_id}/git-log")
def get_git_log(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
):
    try:
        return versioning.git_log(user_id, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc