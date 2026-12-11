import type { OnlineSubtitleItem } from "./api";

export interface SubtitleGroup {
  key: string;
  label: string;
  items: OnlineSubtitleItem[];
}

const LEADING_BRACKET = /^\s*(?:\[([^\]]{1,40})\]|【([^】]{1,40})】)/;

const NON_GROUP_TAG =
  /^(?:\d{1,4}(?:v\d)?|s\d{1,2}e?\d{0,3}|ep?\d{1,3}|ova|oad|sp|ncop|nced|2160p|1080p|720p|480p|4k|bd|bdrip|webrip|web-?dl|dvdrip|raw|hevc|avc|x264|x265|10bit|ma10p|flac|aac|jp|ja|jpn|jap|zh|chs|cht|sc|tc|gb|big5|en|eng|cc|ass|srt|ssa)$/i;

/** Pull a leading fansub/release group tag such as `[kamigami]` or `【澄空学园】` from a filename,
 * skipping leading technical or language tags such as `[1080p]` or `[JP]`. */
export function extractFansubGroup(name: string, note = ""): string | null {
  for (const text of [name, note]) {
    if (!text) continue;
    let rest = text;
    for (let i = 0; i < 4; i++) {
      const match = LEADING_BRACKET.exec(rest);
      if (!match) break;
      const raw = (match[1] ?? match[2] ?? "").trim();
      if (raw && !NON_GROUP_TAG.test(raw)) return raw;
      rest = rest.slice(match[0].length);
    }
  }
  return null;
}

/** Build a readable release label for unbracketed files so multi-episode packs stay together. */
function releaseTemplateLabel(name: string): string {
  let s = name.replace(/\.(?:ass|ssa|srt|zip)$/i, "");
  s = s.replace(/\[(?:cc|jpn|ja|jp|chs|cht|sc|tc|eng|en)\]/gi, " ");
  s = s.replace(/\.(?:ja|jp|jpn|zh|chs|cht|sc|tc|en|eng)\s*$/i, "");
  s = s.replace(/\bS\d{1,2}\s*E\d{1,3}(?:v\d)?\b/gi, " ");
  s = s.replace(/\[\s*\d{1,3}(?:v\d)?\s*\]/g, " ");
  s = s.replace(/第\s*\d{1,3}\s*[話话集回]/g, " ");
  s = s.replace(/\b(?:EP?|#)\s?\d{1,3}(?:v\d)?\b/gi, " ");
  s = s.replace(/(?:\s+-\s+|\s+)\d{1,3}(?:v\d)?(?=\s|$)/g, " ");
  s = s.replace(/[._]+/g, " ");
  s = s.replace(/\s*[-–—]\s*$/g, "");
  s = s.replace(/\s+/g, " ").trim();
  return s;
}

function sortGroupItems(items: OnlineSubtitleItem[]): OnlineSubtitleItem[] {
  return [...items].sort((a, b) => {
    const epA = a.episode ?? Number.POSITIVE_INFINITY;
    const epB = b.episode ?? Number.POSITIVE_INFINITY;
    if (epA !== epB) return epA - epB;
    return a.name.localeCompare(b.name);
  });
}

/** Replace only the episode number so different language/version variants inside the same fansub
 * group keep distinct templates (e.g. `[CHS, JPN].ass` vs `[CHS].ass`). */
function variantTemplate(name: string): string {
  return name
    .replace(/\bS(\d{1,2})\s*E\d{1,3}(?:v\d)?\b/gi, "S$1E##")
    .replace(/\[\s*\d{1,3}(?:v\d)?\s*\]/g, "[##]")
    .replace(/第\s*\d{1,3}\s*[話话集回]/g, "第##集")
    .replace(/\b(?:EP?|#)\s?\d{1,3}(?:v\d)?\b/gi, "EP##")
    .replace(/(?:\s+-\s+|\s+)\d{1,3}(?:v\d)?(?=\s|$|\.|\[)/g, " - ##");
}

function tokenizeTemplate(text: string): string[] {
  return text
    .split(/(\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）|\.[^.\s[\]()【】（）]+)/g)
    .map((p) => p.trim())
    .filter(Boolean);
}

/** Extract the short differing part across sibling variant templates (e.g. `[CHS, JPN]` vs `[CHS]`). */
export function extractTemplateDiffs(templates: string[]): string[] {
  if (templates.length <= 1) return templates;
  const tokenized = templates.map(tokenizeTemplate);
  let prefix = 0;
  const minLen = Math.min(...tokenized.map((t) => t.length));
  while (prefix < minLen && tokenized.every((t) => t[prefix] === tokenized[0][prefix])) {
    prefix += 1;
  }
  let suffix = 0;
  while (
    suffix < minLen - prefix &&
    tokenized.every(
      (t) => t[t.length - 1 - suffix] === tokenized[0][tokenized[0].length - 1 - suffix],
    )
  ) {
    suffix += 1;
  }
  return tokenized.map((tokens, idx) => {
    const mid = tokens
      .slice(prefix, tokens.length - suffix)
      .join(" ")
      .trim();
    if (mid) return mid.replace(/^\.+|\.+$/g, "");
    return templates[idx];
  });
}

const HAS_JA = /\b(?:jp|jpn|ja|japanese)\b|日/i;
const HAS_ZH = /\b(?:zh|chs|cht|sc|tc|gb|big5|chinese)\b|[中简繁簡]/i;

function variantRank(label: string, items: OnlineSubtitleItem[], role: "main" | "display"): number {
  const sample = `${label} ${items[0]?.name ?? ""}`;
  const isJa = HAS_JA.test(sample) || items.some((i) => i.language.includes("ja"));
  const isZh = HAS_ZH.test(sample) || items.some((i) => i.language.includes("zh"));
  if (role === "main") return isJa ? 0 : 1;
  return isZh ? 0 : 1;
}

function splitGroupVariants(
  baseKey: string,
  baseLabel: string,
  items: OnlineSubtitleItem[],
  role: "main" | "display",
): SubtitleGroup[] {
  const singleFiles = items.filter((i) => i.format !== "zip");
  const epCounts = new Map<number, number>();
  for (const item of singleFiles) {
    if (item.episode !== null) epCounts.set(item.episode, (epCounts.get(item.episode) ?? 0) + 1);
  }
  const hasDuplicateEpisodes = [...epCounts.values()].some((count) => count >= 2);
  if (!hasDuplicateEpisodes) {
    return [{ key: baseKey, label: baseLabel, items: sortGroupItems(items) }];
  }

  const buckets = new Map<string, { template: string; items: OnlineSubtitleItem[] }>();
  const extras: OnlineSubtitleItem[] = [];
  for (const item of items) {
    if (item.format === "zip") {
      extras.push(item);
      continue;
    }
    const tpl = variantTemplate(item.name);
    const key = tpl.toLowerCase();
    const existing = buckets.get(key);
    if (existing) existing.items.push(item);
    else buckets.set(key, { template: tpl, items: [item] });
  }

  const entries = [...buckets.values()];
  if (entries.length <= 1) {
    return [{ key: baseKey, label: baseLabel, items: sortGroupItems(items) }];
  }

  const diffs = extractTemplateDiffs(entries.map((e) => e.template));
  const subGroups: SubtitleGroup[] = entries.map((entry, idx) => {
    const tag = diffs[idx];
    const label = tag && tag !== entry.template ? `${baseLabel} · ${tag}` : baseLabel;
    return {
      key: `${baseKey}:v${idx}`,
      label,
      items: sortGroupItems(entry.items),
    };
  });
  subGroups.sort(
    (a, b) =>
      variantRank(a.label, a.items, role) - variantRank(b.label, b.items, role) ||
      b.items.length - a.items.length ||
      a.label.localeCompare(b.label),
  );
  if (extras.length > 0) {
    subGroups.push({
      key: `${baseKey}:zip`,
      label: `${baseLabel} · ZIP`,
      items: sortGroupItems(extras),
    });
  }
  return subGroups;
}

/** Group online subtitle results by fansub group (or shared unbracketed release pattern),
 * splitting groups that contain multiple language/version variants per episode. */
export function groupOnlineSubtitles(
  items: OnlineSubtitleItem[],
  ungroupedLabel: string,
  role: "main" | "display" = "main",
): SubtitleGroup[] {
  if (items.length === 0) return [];

  const tagged = new Map<string, { label: string; items: OnlineSubtitleItem[] }>();
  const untagged: OnlineSubtitleItem[] = [];

  for (const item of items) {
    const group = extractFansubGroup(item.name, item.note);
    if (group) {
      const key = `tag:${group.toLowerCase()}`;
      const existing = tagged.get(key);
      if (existing) existing.items.push(item);
      else tagged.set(key, { label: group, items: [item] });
    } else {
      untagged.push(item);
    }
  }

  const byTemplate = new Map<string, { label: string; items: OnlineSubtitleItem[] }>();
  const stray: OnlineSubtitleItem[] = [];
  for (const item of untagged) {
    const label = releaseTemplateLabel(item.name);
    if (!label) {
      stray.push(item);
      continue;
    }
    const key = `tpl:${label.toLowerCase()}`;
    const existing = byTemplate.get(key);
    if (existing) existing.items.push(item);
    else byTemplate.set(key, { label, items: [item] });
  }

  const groups: SubtitleGroup[] = [];
  for (const [key, entry] of tagged) {
    groups.push(...splitGroupVariants(key, entry.label, entry.items, role));
  }
  for (const [key, entry] of byTemplate) {
    if (entry.items.length >= 2) {
      groups.push(...splitGroupVariants(key, entry.label, entry.items, role));
    } else {
      stray.push(...entry.items);
    }
  }
  if (stray.length > 0) {
    groups.push({
      key: "other",
      label: ungroupedLabel,
      items: sortGroupItems(stray),
    });
  }

  return groups;
}
