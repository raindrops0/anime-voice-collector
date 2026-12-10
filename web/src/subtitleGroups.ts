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

/** Group online subtitle results by fansub group (or shared unbracketed release pattern). */
export function groupOnlineSubtitles(
  items: OnlineSubtitleItem[],
  ungroupedLabel: string,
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
    groups.push({ key, label: entry.label, items: sortGroupItems(entry.items) });
  }
  for (const [key, entry] of byTemplate) {
    if (entry.items.length >= 2) {
      groups.push({ key, label: entry.label, items: sortGroupItems(entry.items) });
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
