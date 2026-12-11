import { currentLanguage, tr } from "./language";

import type { Clip } from "./generated";
import type { Job } from "./generated";
export type {
  Status,
  Guess,
  Clip,
  Counts,
  Role,
  Roles,
  Episode,
  Spoken,
  Model,
  Summary,
  ChangeResult,
  Job,
  UpdateRelease,
  UpdateStatus,
} from "./generated";

export interface WorkspaceInfo {
  path: string;
  name: string;
  missing: boolean;
  active: boolean;
  last_opened: string | null;
  episodes: number;
  clips: number;
  targets: { name: string; confirmed: number }[];
}

export interface AudioTracks {
  tracks: {
    number: number;
    tag: string;
    language: string | null;
    default: boolean;
    title: string;
  }[];
  number: number | null;
  language: string | null;
  from: "track" | "assumed" | null;
}

/* One step in the history list: /api/history. */
export interface HistoryEntry {
  batch: number;
  time: string;
  /* "human", "undo" (Z), "revert" (taken back from this list), or "import:…". */
  source: string;
  /* The steps this one takes back; empty for an ordinary step. */
  undo_of: number[];
  lines: number;
  /* The first line ID touched by this step, so clicking it can jump to that line in Scenes. */
  first?: string | null;
  /* The first line's text and episode, so the step can be recognized. */
  text: string | null;
  episode: string | null;
  /* Who the lines were labeled as, most first; null is "label cleared". */
  to: { name: string | null; count: number }[];
  low: number;
  not_low: number;
  rejects: number;
  edits?: number;
  renamed: { from: string; to: string } | null;
  merged: { from: string; into: string } | null;
  created: string[];
  /* The step in effect now that takes this one back. */
  undone_by: number | null;
  /* Why it cannot be taken back; null when it can. */
  why_not: string | null;
}

export interface HistoryPage {
  entries: HistoryEntry[];
  more: boolean;
}

export interface Group {
  size: number;
  seconds: number;
  hint: { name: string; share: number } | null;
  representatives?: string[];
  clips: Clip[];
}

/* One machine check, the same as a line of `avoc doctor`. */
export interface Check {
  ok: boolean;
  text: string;
  fix: string;
  required: boolean;
  /* "system": a question mark rather than a cross. "token" or "ffmpeg": checks the page shows its own steps for,
     instead of `fix`. */
  topic: string;
  /* The page can fix it with one click: FFmpeg on Windows. */
  can_install: boolean;
}

export interface SubtitleStyle {
  name: string;
  lines: number;
  first: number;
  last: number;
  samples: string[];
}

export interface VideoClues {
  raw_name: string;
  primary_query: string;
  queries: string[];
  season: number | null;
  episode: number | null;
}

export interface SiblingSubtitle {
  path: string;
  name: string;
  format: string;
  language: string;
  exact: boolean;
}

export interface EmbeddedSubtitleTrack {
  number: number;
  codec: string;
  tag: string;
  language: string;
  title: string;
  default: boolean;
  extractable: boolean;
}

export interface WorkCandidate {
  key: string;
  title: string;
  native: string;
  romaji: string;
  english: string;
  aliases: string[];
  year: number | null;
  episodes: number | null;
  kind: "anime" | "live";
  anilist_id: number | null;
  bangumi_id: number | null;
}

export interface SubtitleKeyStatus {
  jimaku: boolean;
  assrt: boolean;
}

export interface LocalSubtitleFolder {
  path: string;
  name: string;
  count: number;
  languages: string[];
  same_as_videos: boolean;
}

export interface LocalSubtitlesResult {
  clues: VideoClues;
  siblings: SiblingSubtitle[];
  folders?: LocalSubtitleFolder[];
  embedded: EmbeddedSubtitleTrack[];
  video_count?: number;
  remembered_work: WorkCandidate | null;
  keys: SubtitleKeyStatus;
}

export interface OnlineSubtitleItem {
  id: string;
  source: string;
  name: string;
  url: string;
  format: string;
  language: string;
  size: number | null;
  episode: number | null;
  note: string;
}

export interface ExternalSubtitleLink {
  site: string;
  language: string;
  url: string;
}

export interface OnlineSubtitlesResult {
  items: OnlineSubtitleItem[];
  links: ExternalSubtitleLink[];
  warnings: string[];
  keys: SubtitleKeyStatus;
}

/* What the server read from a subtitle file: /api/subtitle-styles. */
export interface SubtitleStyles {
  format: string;
  encoding: string;
  styles: SubtitleStyle[];
  picked: string[];
  marked: string | null;
  /* The languages of its lines, most first: two for a bilingual file. */
  languages: string[];
  /* The language most of each style's lines are in; a style with no letters is missing. */
  style_languages: Record<string, string>;
}

/* The server's job that adds an episode: /api/add. */
export interface Adding {
  state: "idle" | "running" | "done" | "failed" | "stopped";
  episode: string | null;
  /* Whether its clips are cut, the slowest step; what comes after can be carried on. */
  cut?: boolean;
  lines: string[];
  errors: string[];
  bar: string | null;
  seconds: number;
  /* Every episode of the latest queue, in order; empty when a single episode was added. */
  queue?: { episode: string; state: "waiting" | "running" | "done" | "failed" | "stopped" }[];
}

export interface ExportQaOutlier {
  id: string;
  role: string;
  episode: string;
  start: number;
  text: string;
  similarity: number;
  confirmed: boolean;
}

export interface ExportQa {
  short_under_1_5s: number;
  long_over_12s: number;
  median_seconds: number;
  min_seconds: number;
  max_seconds: number;
  missing_text: number;
  outliers: ExportQaOutlier[];
}

export interface ExportPreview {
  confirmed: number;
  confirmed_seconds: number;
  auto: number;
  auto_seconds: number;
  expected_fp: number;
  expected_purity: number;
  min_confidence: number | null;
  by_role: Record<
    string,
    { confirmed: number; auto: number; seconds: number; expected_fp: number }
  >;
  qa: ExportQa;
}

export interface ExportVizCandidate {
  r: number;
  p: number;
  d: number;
}

export interface ExportVizPoint {
  x: number;
  y: number;
  r: number;
  c: boolean;
  p: number;
  d: number;
  ep: string;
  t: string;
}

export interface ExportVizCentroid {
  r: number;
  name: string;
  x: number;
  y: number;
}

export interface ExportViz {
  auto_confidence: number;
  roles: { name: string; confirmed: number; confirmed_seconds: number }[];
  candidates: ExportVizCandidate[];
  confirmed_durations: number[];
  scatter: ExportVizPoint[];
  centroids: ExportVizCentroid[];
  projection: "centroid_pca" | "pca";
}

export interface ExportResult {
  out: string;
  files: number;
  total_sec: number;
  rejected: Record<string, number>;
  /* The next free default folder, so exporting again does not land in the one just written. */
  next: string;
}

/* ───────────── Talking to the server ───────────── */

export class ApiError extends Error {
  status?: number;
  jobState?: string;
  constructor(message: string, opts?: { status?: number; jobState?: string }) {
    super(message);
    this.status = opts?.status;
    this.jobState = opts?.jobState;
  }
}

/* Every request says which language the page is in, so the server's messages come back in it too. */
export async function call<T>(url: string, body?: unknown): Promise<T> {
  const lang = currentLanguage();
  let response: Response;
  try {
    response = await fetch(
      url,
      body === undefined
        ? { headers: { "X-Language": lang } }
        : {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Language": lang },
            body: JSON.stringify(body),
          },
    );
  } catch {
    throw new TypeError(
      tr(
        "无法连接本地服务，请确认 avoc app 仍在运行。",
        "Cannot reach the local server. Check that avoc app is still running.",
      ),
    );
  }
  if (!response.ok) {
    let detail = "";
    try {
      const error = (await response.json()) as { detail?: string | { msg: string }[] };
      detail =
        typeof error.detail === "string"
          ? error.detail
          : error.detail?.map((e) => e.msg).join("; ") || "";
    } catch {
      /* Not JSON: fall back to a plain status explanation. */
    }
    if (!detail) {
      if (response.status === 404)
        detail = tr(
          "请求的资源不存在，请刷新页面后重试。",
          "Requested resource was not found; refresh the page and retry.",
        );
      else if (response.status === 409)
        detail = tr(
          "工作区状态已发生变化，请刷新页面后重试。",
          "Workspace state changed; refresh the page and retry.",
        );
      else if (response.status >= 500)
        detail = tr(
          `本地服务处理请求时出错（HTTP ${response.status}），请查看终端日志获取详情。`,
          `Local server error (HTTP ${response.status}); check the terminal output for details.`,
        );
      else detail = response.statusText || `HTTP ${response.status}`;
    }
    throw new ApiError(sentence(detail), { status: response.status });
  }
  return response.json() as Promise<T>;
}

/* A lost response can be retried with the same request ID without applying the change twice. */
export async function command<T>(
  operation: string,
  payload: object,
  revision: number | null,
  requestId: string = crypto.randomUUID(),
): Promise<T> {
  const body = { operation, payload, expected_revision: revision, request_id: requestId };
  try {
    return await call<T>("/api/commands", body);
  } catch (error) {
    if (!(error instanceof TypeError)) throw error;
    return call<T>("/api/commands", body);
  }
}

export async function waitForJob<T>(id: string, signal?: AbortSignal): Promise<T> {
  while (!signal?.aborted) {
    const job = await call<Job>(`/api/jobs/${encodeURIComponent(id)}`);
    if (job.state === "done") return job.result as T;
    if (["failed", "stopped", "interrupted"].includes(job.state))
      throw new ApiError(job.error || sentence(job.state), { jobState: job.state });
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error("Stopped waiting");
}

/* The server's messages start in lower case, as on the command line; on the page they are sentences. */
export const sentence = (message: string) => message.charAt(0).toUpperCase() + message.slice(1);

export type MediaKind = "audio" | "video";

/* `fresh` throws away the saved cut and cuts again; a different number each time also keeps the browser from
   using its own saved copy. */
export function media(kind: MediaKind, id: string, context = 0, fresh = 0, version?: string) {
  const query = new URLSearchParams();
  if (context) query.set("context", String(context));
  if (fresh) query.set("fresh", String(fresh));
  if (version) query.set("v", version);
  const rest = query.size ? `?${query}` : "";
  return `/media/${kind}/${id}.${kind === "audio" ? "wav" : "mp4"}${rest}`;
}

/* A file of an episode's whole copy: the picture alone, or one of its two sounds. */
export const episodeMedia = (episode: string, kind: "video" | "vocals" | "original") =>
  `/episode-media/${encodeURIComponent(episode)}/${kind}`;

/* Why a clip would not play: the server's message when it could not cut it, or null when it was cut but the
   file itself is broken. */
export async function mediaProblem(url: string): Promise<string | null> {
  let response: Response;
  try {
    response = await fetch(url, { headers: { "X-Language": currentLanguage() } });
  } catch {
    return tr(
      "无法连接本地服务，请确认 avoc app 仍在运行。",
      "Cannot reach the local server. Check that avoc app is still running.",
    );
  }
  if (response.ok) return null;
  try {
    return sentence(((await response.json()) as { detail?: string }).detail || response.statusText);
  } catch {
    return response.status >= 500
      ? tr(
          `本地服务切片失败（HTTP ${response.status}），请查看终端日志。`,
          `Local server failed to cut media (HTTP ${response.status}); check the terminal log.`,
        )
      : response.statusText;
  }
}

/* Fetch the next few clips' media ahead of time: the server cuts it on demand, so asking early means it is
   already cut by the time you get there. */
const warmed = new Set<string>();
export function warm(clips: (Clip | undefined)[], kind: MediaKind, context = 0) {
  for (const clip of clips) {
    if (!clip) continue;
    const version = `${clip.start}-${clip.end}`;
    const url = media(kind, clip.id, context, 0, version);
    if (warmed.has(url)) continue;
    if (warmed.size > 400) warmed.clear();
    warmed.add(url);
    fetch(url, { priority: "low" }).catch(() => warmed.delete(url));
  }
}
