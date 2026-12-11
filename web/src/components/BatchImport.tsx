import { useState, type ReactNode } from "react";
import { cn } from "cn";
import { SearchIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  extractConflictChips,
  fileName,
  hasRepeats,
  isExistingStatus,
  type ExistingEpisodes,
  type Kind,
  type Pairs,
  type Row,
} from "../batch";
import { middleTruncate } from "../format";
import { many, tr } from "../language";
import type { Toast } from "../toast";
import { Note } from "./Notes";
import { PathInput } from "./PathInput";
import { Section } from "./Section";

const KIND_LABELS: Record<Kind, () => string> = {
  videos: () => tr("视频", "videos"),
  subtitles: () => tr("主字幕", "main subtitles"),
  display_subtitles: () => tr("辅助字幕", "secondary subtitles"),
  vocals: () => tr("人声文件", "vocal files"),
};

function ConflictBar({
  kind,
  chips,
  value,
  onChange,
}: {
  kind: Kind;
  chips: string[];
  value: string;
  onChange: (value: string) => void;
}) {
  const what = KIND_LABELS[kind]();
  const normalized = value.trim().toLowerCase();
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-foreground">
          {tr(`部分剧集匹配到多个${what}，选择保留的版本：`, `Multiple ${what} matched; keep:`)}
        </span>
        {chips.map((chip) => {
          const active = normalized === chip.toLowerCase();
          return (
            <Button
              key={chip}
              type="button"
              variant={active ? "default" : "outline"}
              size="xs"
              className="font-mono text-[11px]"
              onClick={() => onChange(active ? "" : chip)}
            >
              {chip}
            </Button>
          );
        })}
        <div className="ml-auto flex items-center gap-1.5">
          <Input
            className="h-7 w-[150px] bg-background text-xs"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={tr("或输入关键词筛选", "or type keyword")}
          />
          {value && (
            <Button type="button" variant="ghost" size="xs" onClick={() => onChange("")}>
              {tr("清除", "Clear")}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

export interface BatchImportProps {
  folders: Record<Kind, string>;
  setFolders: (next: Record<Kind, string>) => void;
  filters: Record<Kind, string>;
  setFilters: (next: Record<Kind, string>) => void;
  prefix: string;
  setPrefix: (prefix: string) => void;
  paired: Pairs | { error: string } | null;
  foundPairs: Pairs | null;
  rows: Row[];
  existing: ExistingEpisodes;
  unticked: Set<number>;
  setUnticked: (next: Set<number>) => void;
  onOpenFinder: (role: "main" | "display") => void;
  trackNote: ReactNode;
  toast: Toast;
}

export function BatchImport({
  folders,
  setFolders,
  filters,
  setFilters,
  prefix,
  setPrefix,
  paired,
  foundPairs,
  rows,
  existing,
  unticked,
  setUnticked,
  onOpenFinder,
  trackNote,
  toast,
}: BatchImportProps) {
  const [hideExisting, setHideExisting] = useState(true);

  const existingCount = rows.filter((r) => isExistingStatus(r.status)).length;
  const readyRows = rows.filter((r) => r.status === "ready");
  const tickedCount = readyRows.filter((r) => !unticked.has(r.number)).length;
  const visibleRows = hideExisting ? rows.filter((r) => !isExistingStatus(r.status)) : rows;

  const conflictKinds: Kind[] = foundPairs
    ? (["videos", "subtitles", "display_subtitles", "vocals"] as Kind[]).filter((k) =>
        hasRepeats(foundPairs, k, prefix, existing),
      )
    : [];

  const toggle = (number: number) => {
    const next = new Set(unticked);
    if (next.has(number)) next.delete(number);
    else next.add(number);
    setUnticked(next);
  };

  const selectAllReady = () => setUnticked(new Set());
  const clearAllReady = () => setUnticked(new Set(readyRows.map((r) => r.number)));

  return (
    <>
      <Section title={tr("文件夹", "Folders")}>
        <PathInput
          kind="folder"
          value={folders.videos}
          onChange={(v) => setFolders({ ...folders, videos: v })}
          placeholder={tr("视频所在文件夹", "Folder with the videos")}
          toast={toast}
        />
        <div className="flex flex-wrap items-center gap-1.5">
          <PathInput
            className="min-w-[200px] flex-1"
            kind="folder"
            value={folders.subtitles}
            onChange={(v) => setFolders({ ...folders, subtitles: v })}
            placeholder={tr("主字幕所在文件夹", "Folder with the main subtitles")}
            toast={toast}
          />
          <Button type="button" variant="outline" onClick={() => onOpenFinder("main")}>
            <SearchIcon className="mr-1 size-4" />
            {tr("自动查找", "Auto-find")}
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <PathInput
            className="min-w-[200px] flex-1"
            kind="folder"
            value={folders.display_subtitles}
            onChange={(v) => setFolders({ ...folders, display_subtitles: v })}
            placeholder={tr(
              "辅助字幕所在文件夹（可选）",
              "Folder with the secondary subtitles (optional)",
            )}
            toast={toast}
          />
          <Button type="button" variant="outline" onClick={() => onOpenFinder("display")}>
            <SearchIcon className="mr-1 size-4" />
            {tr("自动查找", "Auto-find")}
          </Button>
        </div>
        <Note>
          {tr(
            "按文件名中的集数自动配对（如 S02E03、[03]、- 03），视频与字幕可位于同一文件夹。选好视频文件夹后即可在下方预览匹配结果。",
            "Files are paired by the episode number in their names, such as S02E03, [03] or - 03. Videos and subtitles may share a folder. Matched videos appear below as soon as you pick the video folder.",
          )}
        </Note>
      </Section>

      <Section title={tr("待导入剧集", "Episodes to add")}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px]">
          <div className="flex items-center gap-2">
            <span className="text-muted-foreground">{tr("集名前缀：", "Names:")}</span>
            <Input
              className="h-7 w-[140px]"
              value={prefix}
              onChange={(e) => setPrefix(e.target.value)}
            />
            <span className="text-xs text-muted-foreground">
              {tr("例如 ", "e.g. ")}
              {`${prefix.trim()}01`}
            </span>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {existingCount > 0 && (
              <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
                <Checkbox
                  checked={hideExisting}
                  onCheckedChange={(v) => setHideExisting(Boolean(v))}
                />
                {tr(
                  `隐藏已导入/未完成（${existingCount} 集）`,
                  `Hide existing/unfinished (${existingCount})`,
                )}
              </label>
            )}
            {readyRows.length > 1 && (
              <div className="flex items-center gap-1">
                <Button type="button" variant="ghost" size="xs" onClick={selectAllReady}>
                  {tr("全选", "All")}
                </Button>
                <Button type="button" variant="ghost" size="xs" onClick={clearAllReady}>
                  {tr("全不选", "None")}
                </Button>
              </div>
            )}
          </div>
        </div>

        {paired && "error" in paired && <Note warn>{paired.error}</Note>}

        {foundPairs && rows.length === 0 && (
          <Note warn>
            {tr(
              "未在文件夹中找到含集数的视频文件",
              "No videos with an episode number were found in this folder",
            )}
          </Note>
        )}

        {foundPairs && rows.length > 0 && (
          <Note>
            {folders.subtitles.trim()
              ? tr(
                  `共识别 ${rows.length} 集：已就绪 ${readyRows.length} 集（已勾选 ${tickedCount} 集）${existingCount > 0 ? `，已跳过已导入/未完成 ${existingCount} 集` : ""}。`,
                  `Found ${many(rows.length, "episode")}: ${readyRows.length} ready (${tickedCount} ticked)${existingCount > 0 ? `, ${existingCount} already added or unfinished` : ""}.`,
                )
              : tr(
                  `已识别 ${rows.length} 个视频${existingCount > 0 ? `（其中 ${existingCount} 集已导入或未完成，剩余 ${rows.length - existingCount} 集待导入）` : ""}。请在上方选择或自动查找主字幕文件夹。`,
                  `Found ${many(rows.length, "video")}${existingCount > 0 ? ` (${existingCount} already added or unfinished, ${rows.length - existingCount} remaining)` : ""}. Pick or auto-find a main subtitles folder above.`,
                )}
          </Note>
        )}

        {foundPairs &&
          conflictKinds.map((kind) => (
            <ConflictBar
              key={kind}
              kind={kind}
              chips={extractConflictChips(foundPairs, kind, prefix, existing)}
              value={filters[kind]}
              onChange={(v) => setFilters({ ...filters, [kind]: v })}
            />
          ))}

        {visibleRows.length > 0 ? (
          <div className="flex max-h-[340px] flex-col gap-0.5 overflow-y-auto rounded-lg border p-1.5">
            {visibleRows.map((r) => {
              const existingRow = isExistingStatus(r.status);
              const parts = [
                r.video ? fileName(r.video) : null,
                r.subtitles ? fileName(r.subtitles) : null,
                r.display ? fileName(r.display) : null,
                r.vocals ? fileName(r.vocals) : null,
              ].filter((p): p is string => Boolean(p));
              return (
                <label
                  key={r.number}
                  className={cn(
                    "flex items-start gap-2 rounded-md px-2 py-1 text-[13px]",
                    r.problem ? "text-muted-foreground" : "cursor-pointer hover:bg-muted/60",
                  )}
                >
                  <Checkbox
                    className="mt-0.5"
                    disabled={!!r.problem}
                    checked={!r.problem && !unticked.has(r.number)}
                    onCheckedChange={() => toggle(r.number)}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-baseline gap-x-2">
                      <b className={cn(!r.problem && "text-foreground")}>{r.name}</b>
                      {r.problem && (
                        <span
                          className={cn(
                            "text-xs",
                            existingRow ? "text-muted-foreground" : "text-warning",
                          )}
                        >
                          {r.problem}
                        </span>
                      )}
                    </div>
                    {parts.length > 0 && (
                      <div
                        className="truncate font-mono text-xs text-muted-foreground"
                        title={parts.join(" ／ ")}
                      >
                        {parts.map((p) => middleTruncate(p, 52, 22)).join(" ／ ")}
                      </div>
                    )}
                    {r.conflictCandidates && r.conflictCandidates.length > 1 && (
                      <div className="mt-0.5 flex flex-col gap-0.5 font-mono text-[11px] text-warning/90">
                        {r.conflictCandidates.slice(0, 4).map((c) => {
                          const name = fileName(c);
                          return (
                            <div key={c} className="truncate" title={name}>
                              · {middleTruncate(name, 78, 30)}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </label>
              );
            })}
          </div>
        ) : (
          foundPairs &&
          rows.length > 0 && (
            <Note>
              {tr(
                "文件夹中的所有剧集均已导入或处于未完成状态；取消勾选「隐藏已导入/未完成」可查看详情。",
                'Every episode in this folder is already added or unfinished; untick "Hide existing/unfinished" to view them.',
              )}
            </Note>
          )
        )}

        {foundPairs && foundPairs.no_number.length > 0 && (
          <Note>
            {tr(
              `已忽略 ${foundPairs.no_number.length} 个未包含集数的文件：`,
              `${many(foundPairs.no_number.length, "file")} with no episode number left out: `,
            )}
            {foundPairs.no_number
              .slice(0, 3)
              .map((p) => middleTruncate(fileName(p), 40, 16))
              .join(" ／ ")}
            {foundPairs.no_number.length > 3 && " …"}
          </Note>
        )}
        {trackNote}
      </Section>
    </>
  );
}
