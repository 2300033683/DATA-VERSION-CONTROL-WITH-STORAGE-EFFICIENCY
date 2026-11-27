import axios from "axios";
import { supabase } from "./supabaseClient";

const API_BASE = import.meta.env.VITE_API_BASE || "http://localhost:8000";

const client = axios.create({ baseURL: API_BASE });

client.interceptors.request.use(async (config) => {
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;

  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }

  return config;
});

export const api = {
  listProjects: () => client.get("/api/projects").then((r) => r.data),

  createProject: (name) =>
    client.post("/api/projects", { name }).then((r) => r.data),

  deleteProject: (projectId) =>
    client.delete(`/api/projects/${projectId}`).then((r) => r.data),

  listVersions: (projectId) =>
    client.get(`/api/projects/${projectId}/versions`).then((r) => r.data),

  getVersion: (projectId, id) =>
    client.get(`/api/projects/${projectId}/versions/${id}`).then((r) => r.data),

  deleteVersion: (projectId, id) =>
    client
      .delete(`/api/projects/${projectId}/versions/${id}`)
      .then((r) => r.data),

  saveVersion: (projectId, files, message) => {
    const form = new FormData();

    form.append("message", message);
    files.forEach((file) => {
      form.append("files", file, file.webkitRelativePath || file.name);
    });

    return client
      .post(`/api/projects/${projectId}/versions`, form, {
        headers: { "Content-Type": "multipart/form-data" },
      })
      .then((r) => r.data);
  },

  downloadVersion: (projectId, id) =>
    client
      .get(`/api/projects/${projectId}/versions/${id}/download`, {
        responseType: "blob",
      })
      .then((r) => r.data),

  downloadVersionDedup: (projectId, id) =>
    client
      .get(`/api/projects/${projectId}/versions/${id}/download-dedup`, {
        responseType: "blob",
      })
      .then((r) => r.data),

  storageGrowth: (projectId) =>
    client
      .get(`/api/projects/${projectId}/stats/storage-growth`)
      .then((r) => r.data),

  dedupGrowth: (projectId) =>
    client
      .get(`/api/projects/${projectId}/stats/dedup-growth`)
      .then((r) => r.data),
  
        scrubProject: (projectId) =>
    client
      .get(`/api/projects/${projectId}/integrity/scrub`)
      .then((r) => r.data),

  repairChunk: (projectId, chunkHash) =>
    client
      .post(`/api/projects/${projectId}/integrity/repair/${chunkHash}`)
      .then((r) => r.data),

  diff: (projectId, fromVersion, toVersion) =>
    client
      .get(`/api/projects/${projectId}/diff`, {
        params: {
          from_version: fromVersion,
          to_version: toVersion,
        },
      })
      .then((r) => r.data),

  gitLog: (projectId) =>
    client.get(`/api/projects/${projectId}/git-log`).then((r) => r.data),
};

export function formatBytes(bytes) {
  if (bytes === 0) return "0 B";

  const units = ["B", "KB", "MB", "GB"];
  const index = Math.floor(Math.log(bytes) / Math.log(1024));

  return `${(bytes / Math.pow(1024, index)).toFixed(1)} ${units[index]}`;
}

export function formatDate(iso) {
  const date = new Date(iso);

  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}