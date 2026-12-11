import { tr } from "./language";
import { extractTemplateDiffs } from "./subtitleGroups";

/* Adding several episodes at once: the server pairs the files in the folders by episode number
   (batch.py), and the page names each episode, separates already-imported/unfinished episodes
   first, and resolves multi-file conflicts cleanly. */

export interface PairedEpisode {
  number: number;
  videos: string[];
  subtitles: string[];
  display_subtitles?: string[];
  vocals?: string[];
}

export interface Pairs {
  episodes: PairedEpisode[];
  no_number: string[];
}

export type Kind = "videos" | "subtitles" | "display_subtitles" | "vocals";

export type RowStatus =
  | "ready"
  | "imported"
  | "unfinished"
  | "queued"
  | "missing_video"
  | "missing_subtitles"
  | "missing_vocals"
  | "conflict"
  | "invalid";

export interface Row {
  number: number;
  name: string;
  video: string | null;
  subtitles: string | null;
  display: string | null;
  vocals: string | null;
  status: RowStatus;
  /* Why it cannot be added, or null when ready. */
  problem: string | null;
  conflictKind?: Kind;
  conflictCandidates?: string[];
}

export interface ExistingEpisodes {
  imported: Set<string>;
  unfinished: Set<string>;
  queued: Set<string>;
}

export interface BatchOptions {
  hasSubtitlesFolder?: boolean;
  requireVocals?: boolean;
}

export const fileName = (path: string) => path.split(/[\\/]/).pop() ?? path;

/* Only the files whose name holds `filter`, such as "[CHS, JPN]" or "x265". If a multi-token
   filter (such as a conflict chip) has no literal substring match, match files containing every
   whitespace-separated token. */
export const narrow = (paths: string[], filter: string) => {
  const part = filter.trim().toLowerCase();
  if (!part) return paths;
  const exact = paths.filter((p) => fileName(p).toLowerCase().includes(part));
  if (exact.length > 0) return exact;
  const tokens = part.split(/\s+/).filter(Boolean);
  return tokens.length > 1
    ? paths.filter((p) => {
        const lower = fileName(p).toLowerCase();
        return tokens.every((t) => lower.includes(t));
      })
    : exact;
};

export const batchName = (prefix: string, number: number) =>
  `${prefix}${String(number).padStart(2, "0")}`;

/* The part before the number of the latest episode name, such as "usagi-s2-ep" from "usagi-s2-ep12", so the next
   season is named the same way. "ep" when there is none. */
export const namePrefix = (names: string[]) => {
  for (const name of [...names].reverse()) {
    const found = /^(.*?)\d+$/.exec(name);
    if (found?.[1]) return found[1];
  }
  return "ep";
};

const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;

export const isExistingStatus = (status: RowStatus) =>
  status === "imported" || status === "unfinished" || status === "queued";

function toExisting(existing: Set<string> | ExistingEpisodes): ExistingEpisodes {
  if (existing instanceof Set) {
    return { imported: existing, unfinished: new Set(), queued: new Set() };
  }
  return existing;
}

/* Whether any non-existing episode has more than one candidate of this kind (before filtering). */
export function hasRepeats(
  pairs: Pairs,
  kind: Kind,
  prefix: string,
  existing: Set<string> | ExistingEpisodes,
): boolean {
  const known = toExisting(existing);
  const trimmed = prefix.trim();
  return pairs.episodes.some((e) => {
    const name = batchName(trimmed, e.number);
    if (known.imported.has(name) || known.unfinished.has(name) || known.queued.has(name)) {
      return false;
    }
    return (e[kind]?.length ?? 0) > 1;
  });
}

/* Backwards-compatible check across all episodes. */
export const repeats = (pairs: Pairs, kind: Kind) =>
  pairs.episodes.some((e) => (e[kind]?.length ?? 0) > 1);

/* Extract short clickable difference tokens (e.g. "[CHS, JPN]", "[CHS]", "x265") from conflicting
   files on the same episode so the user can pick one version in one click instead of typing. */
export function extractConflictChips(
  pairs: Pairs,
  kind: Kind,
  prefix: string,
  existing: Set<string> | ExistingEpisodes,
): string[] {
  const known = toExisting(existing);
  const trimmed = prefix.trim();
  const counts = new Map<string, { label: string; count: number }>();

  for (const e of pairs.episodes) {
    const name = batchName(trimmed, e.number);
    if (known.imported.has(name) || known.unfinished.has(name) || known.queued.has(name)) {
      continue;
    }
    const list = e[kind] ?? [];
    if (list.length <= 1) continue;
    const names = list.map(fileName);
    const diffs = extractTemplateDiffs(names);
    const seenInEpisode = new Set<string>();
    for (let i = 0; i < diffs.length; i++) {
      const chip = diffs[i].trim();
      if (!chip || chip === names[i] || chip.length > 40) continue;
      if (narrow(list, chip).length === 0) continue;
      const key = chip.toLowerCase();
      if (seenInEpisode.has(key)) continue;
      seenInEpisode.add(key);
      const prev = counts.get(key);
      if (prev) prev.count += 1;
      else counts.set(key, { label: chip, count: 1 });
    }
  }

  return [...counts.values()]
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
    .slice(0, 8)
    .map((entry) => entry.label);
}

export function batchRows(
  pairs: Pairs,
  prefix: string,
  filters: Record<Kind, string>,
  existing: Set<string> | ExistingEpisodes,
  options: BatchOptions = {},
): Row[] {
  const known = toExisting(existing);
  const hasSubtitlesFolder = options.hasSubtitlesFolder ?? true;
  const requireVocals = options.requireVocals ?? false;

  return pairs.episodes.map((e) => {
    const name = batchName(prefix.trim(), e.number);
    const videos = narrow(e.videos, filters.videos);
    const subtitles = narrow(e.subtitles, filters.subtitles);
    const display = narrow(e.display_subtitles ?? [], filters.display_subtitles);
    const vocals = narrow(e.vocals ?? [], filters.vocals);

    let status: RowStatus = "ready";
    let problem: string | null = null;
    let conflictKind: Kind | undefined;
    let conflictCandidates: string[] | undefined;

    if (!NAME.test(name)) {
      status = "invalid";
      problem = tr(
        "集名仅支持英文字母、数字、下划线和连字符",
        "use only letters, digits, _ and - in names",
      );
    } else if (known.imported.has(name)) {
      status = "imported";
      problem = tr("已导入", "already added");
    } else if (known.unfinished.has(name)) {
      status = "unfinished";
      problem = tr("未完成，请在上方继续处理", "unfinished; carry on above");
    } else if (known.queued.has(name)) {
      status = "queued";
      problem = tr("已在导入队列中", "already queued");
    } else if (!videos.length) {
      status = "missing_video";
      problem = tr("缺少视频", "no video");
    } else if (videos.length > 1) {
      status = "conflict";
      problem = tr(
        `匹配到 ${videos.length} 个视频，请在上方选择保留项`,
        `${videos.length} videos; narrow above`,
      );
      conflictKind = "videos";
      conflictCandidates = videos;
    } else if (!hasSubtitlesFolder) {
      status = "missing_subtitles";
      problem = tr("待选择主字幕文件夹", "pick a main subtitles folder");
    } else if (!subtitles.length) {
      status = "missing_subtitles";
      problem = tr("缺少主字幕", "no subtitles");
    } else if (subtitles.length > 1) {
      status = "conflict";
      problem = tr(
        `匹配到 ${subtitles.length} 个主字幕，请在上方选择保留项`,
        `${subtitles.length} subtitle files; narrow above`,
      );
      conflictKind = "subtitles";
      conflictCandidates = subtitles;
    } else if (requireVocals && !vocals.length) {
      status = "missing_vocals";
      problem = tr("缺少人声文件", "no vocal file");
    } else if (requireVocals && vocals.length > 1) {
      status = "conflict";
      problem = tr(
        `匹配到 ${vocals.length} 个人声文件，请在上方选择保留项`,
        `${vocals.length} vocal files; narrow above`,
      );
      conflictKind = "vocals";
      conflictCandidates = vocals;
    }

    return {
      number: e.number,
      name,
      video: videos.length === 1 ? videos[0] : null,
      subtitles: subtitles.length === 1 ? subtitles[0] : null,
      /* Secondary subtitles are optional: an episode without one, or with several, is added without. */
      display: display.length === 1 ? display[0] : null,
      vocals: vocals.length === 1 ? vocals[0] : null,
      status,
      problem,
      conflictKind,
      conflictCandidates,
    };
  });
}
