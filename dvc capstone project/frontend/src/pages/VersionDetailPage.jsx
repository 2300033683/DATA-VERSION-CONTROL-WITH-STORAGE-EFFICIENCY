import { useEffect, useState } from "react";
import {
  Link,
  useNavigate,
  useOutletContext,
  useParams,
} from "react-router-dom";
import { api, formatBytes, formatDate } from "../api";
import DiffView from "../components/DiffView";

const STATUS_DOT = {
  added: "bg-added",
  modified: "bg-accent",
  removed: "bg-removed",
  unchanged: "bg-border",
};

export default function VersionDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { projectId, refresh } = useOutletContext();
  const versionId = Number(id);

  const [detail, setDetail] = useState(null);
  const [diff, setDiff] = useState(null);
  const [integrity, setIntegrity] = useState(null);
  const [error, setError] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [checkingIntegrity, setCheckingIntegrity] = useState(false);
  const [repairingHash, setRepairingHash] = useState(null);

  useEffect(() => {
    setDetail(null);
    setDiff(null);
    setIntegrity(null);
    setError(null);

    api
      .getVersion(projectId, versionId)
      .then(setDetail)
      .catch(() => setError("Version not found."));

    if (versionId > 1) {
      api.diff(projectId, versionId - 1, versionId)
        .then(setDiff)
        .catch(() => {});
    }
  }, [projectId, versionId]);

  const statusByPath = {};

  if (diff) {
    diff.files.forEach((file) => {
      if (file.status !== "removed") {
        statusByPath[file.path] = file.status;
      }
    });
  }

  async function download(blobPromise, filename) {
    const blob = await blobPromise;
    const url = window.URL.createObjectURL(blob);
    const anchor = document.createElement("a");

    anchor.href = url;
    anchor.download = filename;
    anchor.click();

    window.URL.revokeObjectURL(url);
  }

  async function handleDownload() {
    try {
      await download(
        api.downloadVersion(projectId, versionId),
        `version-${versionId}.zip`,
      );
    } catch {
      setError("Could not download this version.");
    }
  }

  async function handleDedupDownload() {
    try {
      await download(
        api.downloadVersionDedup(projectId, versionId),
        `version-${versionId}-dedup.zip`,
      );
    } catch {
      setError("Could not rebuild and download this version from chunk storage.");
    }
  }

  async function handleDelete() {
    const confirmed = window.confirm(
      `Delete Version ${versionId}?\n\n` +
        "The snapshot and chunks no longer needed by other versions will be removed. " +
        "This cannot be undone.",
    );

    if (!confirmed) {
      return;
    }

    setDeleting(true);
    setError(null);

    try {
      await api.deleteVersion(projectId, versionId);
      await refresh();
      navigate(`/p/${projectId}/history`, { replace: true });
    } catch (requestError) {
      const message = requestError.response?.data?.detail;
      setError(message || "Could not delete this version.");
      setDeleting(false);
    }
  }

  async function handleIntegrityCheck() {
    setCheckingIntegrity(true);
    setError(null);

    try {
      const result = await api.scrubProject(projectId);
      setIntegrity(result);
    } catch (requestError) {
      const message = requestError.response?.data?.detail;
      setError(message || "Could not check project integrity.");
    } finally {
      setCheckingIntegrity(false);
    }
  }

  async function handleRepair(chunkHash) {
    setRepairingHash(chunkHash);
    setError(null);

    try {
      const result = await api.repairChunk(projectId, chunkHash);

      if (!result.repaired) {
        setError("Git could not verify a safe repair for this chunk.");
      }

      const scrubResult = await api.scrubProject(projectId);
      setIntegrity(scrubResult);
    } catch (requestError) {
      const message = requestError.response?.data?.detail;
      setError(message || "Could not repair this chunk.");
    } finally {
      setRepairingHash(null);
    }
  }

  if (error && !detail) {
    return (
      <div className="text-sm text-muted">
        {error}{" "}
        <Link
          to={`/p/${projectId}/history`}
          className="text-accent hover:underline"
        >
          Back to history
        </Link>
      </div>
    );
  }

  if (!detail) {
    return <p className="text-sm text-muted">Loading…</p>;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-base font-semibold">
            v{detail.id}{" "}
            <span className="font-normal text-muted">— {detail.message}</span>
          </h1>
          <p className="text-xs text-muted font-mono mt-0.5">
            {detail.commit_hash.slice(0, 10)} · {formatDate(detail.created_at)} ·{" "}
            {detail.file_count} files · {formatBytes(detail.total_size_bytes)}
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={handleDownload}
            className="text-xs font-mono border border-border rounded px-2 py-1.5 hover:bg-bg transition-colors"
          >
            Download .zip
          </button>
          <button
            onClick={handleDedupDownload}
            className="text-xs font-mono border border-border rounded px-2 py-1.5 hover:bg-bg transition-colors"
          >
            Download dedup .zip
          </button>
          <button
            onClick={handleDelete}
            disabled={deleting}
            className="text-xs font-mono border border-removed/40 text-removed rounded px-2 py-1.5 hover:bg-removed/5 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {deleting ? "Deleting…" : "Delete version"}
          </button>
        </div>
      </div>

      {error && (
        <div className="border border-removed/30 bg-removed/5 text-removed text-sm rounded-md px-4 py-3">
          {error}
        </div>
      )}

      <div className="border border-border bg-surface rounded-md p-4">
        <div className="flex items-center justify-between gap-4">
          <div>
            <h2 className="text-sm font-medium">Storage integrity</h2>
            <p className="text-xs text-muted mt-0.5">
              Verify all retained chunks. Repairs use the matching Git commit
              and verify the chunk hash before writing.
            </p>
          </div>
          <button
            onClick={handleIntegrityCheck}
            disabled={checkingIntegrity}
            className="text-xs font-mono border border-border rounded px-2 py-1.5 hover:bg-bg transition-colors disabled:opacity-50"
          >
            {checkingIntegrity ? "Checking…" : "Check integrity"}
          </button>
        </div>

        {integrity && (
          <div className="mt-3 text-xs font-mono">
            {integrity.ok ? (
              <p className="text-added">
                Healthy: {integrity.unique_chunks_checked} unique chunks checked.
              </p>
            ) : (
              <div className="space-y-2">
                <p className="text-removed">
                  {integrity.issues.length} integrity issue(s) found.
                </p>
                {integrity.issues.map((issue) => (
                  <div
                    key={issue.chunk_hash}
                    className="border border-removed/30 rounded p-2 flex items-center justify-between gap-3"
                  >
                    <span className="min-w-0">
                      <span className="block text-removed">
                        {issue.status}
                      </span>
                      <span className="block text-muted truncate">
                        {issue.chunk_hash}
                      </span>
                    </span>
                    <button
                      onClick={() => handleRepair(issue.chunk_hash)}
                      disabled={repairingHash === issue.chunk_hash}
                      className="shrink-0 border border-border rounded px-2 py-1 hover:bg-bg disabled:opacity-50"
                    >
                      {repairingHash === issue.chunk_hash
                        ? "Repairing…"
                        : "Repair from Git"}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="border border-border bg-surface rounded-md">
        <div className="px-4 py-2.5 border-b border-border text-sm font-medium flex items-center justify-between">
          <span>Files in this version</span>
          {versionId > 1 && (
            <span className="text-xs text-muted font-normal flex items-center gap-3">
              <span className="flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-added inline-block" />
                added
              </span>
              <span className="flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-accent inline-block" />
                modified
              </span>
              <span className="flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-border inline-block" />
                unchanged
              </span>
            </span>
          )}
        </div>

        <ul className="divide-y divide-border max-h-56 overflow-y-auto">
          {detail.files.map((file) => {
            const status = statusByPath[file.path];

            return (
              <li
                key={file.path}
                className="px-4 py-2 flex items-center gap-2 text-sm font-mono"
              >
                {versionId > 1 && (
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      STATUS_DOT[status] || STATUS_DOT.unchanged
                    }`}
                    title={status || "unchanged"}
                  />
                )}
                <span className="truncate flex-1">{file.path}</span>
                <span className="text-muted shrink-0 ml-3">
                  {formatBytes(file.size_bytes)}
                </span>
              </li>
            );
          })}
        </ul>
      </div>

      {versionId > 1 ? (
        diff && <DiffView diff={diff} />
      ) : (
        <p className="text-sm text-muted">
          First version — no prior version to diff against.
        </p>
      )}
    </div>
  );
}