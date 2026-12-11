import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { cn } from "cn";
import {
  ChevronDownIcon,
  ChevronRightIcon,
  DownloadIcon,
  ExternalLinkIcon,
  KeyRoundIcon,
  SearchIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import {
  call,
  type EmbeddedSubtitleTrack,
  type LocalSubtitlesResult,
  type OnlineSubtitleItem,
  type OnlineSubtitlesResult,
  type SubtitleKeyStatus,
  type WorkCandidate,
} from "../api";
import { middleTruncate } from "../format";
import { languageName, tr } from "../language";
import { groupOnlineSubtitles } from "../subtitleGroups";
import type { Toast } from "../toast";
import { Note } from "./Notes";

function formatSize(bytes: number | null): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatLanguage(code: string): string {
  if (!code) return "";
  if (code === "ja+zh") return tr("日/中双语", "Japanese + Chinese");
  if (code === "multi") return tr("多语", "Multi");
  return languageName(code);
}

function formatSource(source: string): string {
  if (source === "jimaku") return "Jimaku.cc";
  if (source === "kitsunekko") return "Kitsunekko";
  if (source === "assrt") return "ASSRT";
  return source;
}

interface SubtitleFinderDialogProps {
  open: boolean;
  onClose: () => void;
  role: "main" | "display";
  video: string;
  batch?: boolean;
  neededEpisodes?: number[];
  initialLocal: LocalSubtitlesResult | null;
  onPicked: (path: string, role: "main" | "display") => void;
  onKeysChanged?: (keys: SubtitleKeyStatus) => void;
  toast: Toast;
}

export function SubtitleFinderDialog({
  open,
  onClose,
  role,
  video,
  batch = false,
  neededEpisodes,
  initialLocal,
  onPicked,
  onKeysChanged,
  toast,
}: SubtitleFinderDialogProps) {
  const [local, setLocal] = useState<LocalSubtitlesResult | null>(initialLocal);
  const [query, setQuery] = useState("");
  const [episodeText, setEpisodeText] = useState("");
  const [works, setWorks] = useState<WorkCandidate[]>([]);
  const [selectedWork, setSelectedWork] = useState<WorkCandidate | null>(null);
  const [lastWorkQuery, setLastWorkQuery] = useState("");
  const [searchingWorks, setSearchingWorks] = useState(false);
  const [searchingSubs, setSearchingSubs] = useState(false);
  const [result, setResult] = useState<OnlineSubtitlesResult | null>(null);
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());
  const [selectedByGroup, setSelectedByGroup] = useState<Record<string, Set<string>>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [showKeys, setShowKeys] = useState(false);
  const [jimakuInput, setJimakuInput] = useState("");
  const [assrtInput, setAssrtInput] = useState("");
  const [savingKeys, setSavingKeys] = useState(false);
  const [keys, setKeys] = useState<SubtitleKeyStatus>(
    initialLocal?.keys ?? { jimaku: false, assrt: false },
  );
  const searchSeqRef = useRef(0);

  const parseEpisode = (raw: string): number | null => {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const n = Number(trimmed);
    return Number.isInteger(n) && n >= 0 ? n : null;
  };

  const runSubSearch = async (
    work: WorkCandidate | null,
    queries: string[],
    episode: number | null,
    remember = false,
    seq = ++searchSeqRef.current,
  ) => {
    setSearchingSubs(true);
    try {
      const res = await call<OnlineSubtitlesResult>("/api/subtitles/search", {
        work,
        queries,
        episode,
        role,
        remember,
      });
      if (seq !== searchSeqRef.current) return;
      setResult(res);
      setKeys(res.keys);
      onKeysChanged?.(res.keys);
    } catch (e) {
      if (seq !== searchSeqRef.current) return;
      toast((e as Error).message, true);
    }
    if (seq === searchSeqRef.current) setSearchingSubs(false);
  };

  const runFullSearch = async (
    q: string,
    extraQueries: string[],
    season: number | null,
    episode: number | null,
    fallbackWork: WorkCandidate | null = null,
    seq = ++searchSeqRef.current,
  ) => {
    const trimmed = q.trim();
    if (!trimmed && !fallbackWork) {
      setWorks([]);
      setSelectedWork(null);
      setLastWorkQuery("");
      setResult(null);
      setSearchingWorks(false);
      setSearchingSubs(false);
      return;
    }
    if (!trimmed && fallbackWork) {
      setWorks([fallbackWork]);
      setSelectedWork(fallbackWork);
      setLastWorkQuery(fallbackWork.title.trim());
      await runSubSearch(fallbackWork, [], episode, false, seq);
      return;
    }
    setSearchingWorks(true);
    let foundWorks: WorkCandidate[] = [];
    try {
      const data = await call<{ works: WorkCandidate[] }>("/api/subtitles/works", {
        query: trimmed,
        extra_queries: extraQueries,
        season,
      });
      foundWorks = data.works;
    } catch {
      foundWorks = [];
    }
    if (seq !== searchSeqRef.current) return;
    setSearchingWorks(false);
    setWorks(foundWorks);
    setLastWorkQuery(trimmed);
    const chosen = foundWorks[0] ?? null;
    setSelectedWork(chosen);
    await runSubSearch(chosen, [trimmed, ...extraQueries], episode, false, seq);
  };

  useEffect(() => {
    if (!open) {
      searchSeqRef.current += 1;
      setSearchingWorks(false);
      setSearchingSubs(false);
      setBusyId(null);
      return;
    }
    const seq = ++searchSeqRef.current;
    setBusyId(null);
    setWorks([]);
    setSelectedWork(null);
    setLastWorkQuery("");
    setResult(null);
    const init = async () => {
      let info = initialLocal;
      if (!info) {
        try {
          info = await call<LocalSubtitlesResult>("/api/subtitles/local", { path: video });
        } catch {
          info = null;
        }
      }
      if (seq !== searchSeqRef.current) return;
      setLocal(info);
      if (!info) return;
      setKeys(info.keys);
      const clues = info.clues;
      const remembered = info.remembered_work;
      const initialEpisode = batch ? null : clues.episode;
      const initialEp = initialEpisode !== null ? String(initialEpisode) : "";
      setEpisodeText(initialEp);

      // If the video filename gave a title clue, prefill it and normalize via Bangumi/AniList;
      // if the filename had no title (e.g. 01.mkv) and the workspace remembers a show, reuse it.
      if (clues.primary_query) {
        setQuery(clues.primary_query);
        await runFullSearch(
          clues.primary_query,
          clues.queries.slice(1),
          clues.season,
          initialEpisode,
          remembered,
          seq,
        );
      } else if (remembered) {
        setQuery(remembered.title);
        setWorks([remembered]);
        setSelectedWork(remembered);
        setLastWorkQuery(remembered.title.trim());
        await runSubSearch(remembered, [], initialEpisode, false, seq);
      } else {
        setQuery("");
        setWorks([]);
        setSelectedWork(null);
        setLastWorkQuery("");
        setResult(null);
      }
    };
    void init();
    return () => {
      searchSeqRef.current += 1;
    };
    // Intentionally runs when opening the dialog for a given video/role/mode.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, video, role, batch]);

  const currentEpisode = () => (batch ? null : parseEpisode(episodeText));

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    setBusyId(null);
    const trimmed = query.trim();
    if (trimmed && trimmed === lastWorkQuery) {
      void runSubSearch(selectedWork, [trimmed], currentEpisode());
      return;
    }
    void runFullSearch(query, [], local?.clues.season ?? null, currentEpisode());
  };

  const pickWork = (work: WorkCandidate | null) => {
    setBusyId(null);
    setSelectedWork(work);
    void runSubSearch(work, query.trim() ? [query.trim()] : [], currentEpisode(), !!work);
  };

  const downloadBatch = async (
    items: OnlineSubtitleItem[],
    folderName: string,
    busyKey: string,
  ) => {
    const seq = searchSeqRef.current;
    const targetRole = role;
    setBusyId(busyKey);
    try {
      const res = await call<{ folder: string; files: number; failed: number }>(
        "/api/subtitles/download-batch",
        {
          items: items.map((i) => ({ url: i.url, name: i.name })),
          folder_name: folderName,
          work: selectedWork,
        },
      );
      if (seq !== searchSeqRef.current) return;
      onPicked(res.folder, targetRole);
      toast(
        res.failed > 0
          ? tr(
              `已下载 ${res.files} 个字幕文件并填入文件夹（${res.failed} 个失败）`,
              `Downloaded ${res.files} subtitle files into folder (${res.failed} failed)`,
            )
          : tr(
              `已下载 ${res.files} 个字幕文件并填入文件夹`,
              `Downloaded ${res.files} subtitle files into folder`,
            ),
      );
      onClose();
    } catch (e) {
      if (seq === searchSeqRef.current) toast((e as Error).message, true);
    }
    if (seq === searchSeqRef.current) setBusyId(null);
  };

  const downloadItem = async (item: OnlineSubtitleItem) => {
    if (batch) {
      await downloadBatch([item], item.name.replace(/\.[^.]+$/, ""), item.id);
      return;
    }
    const seq = searchSeqRef.current;
    const targetRole = role;
    setBusyId(item.id);
    try {
      const { path } = await call<{ path: string }>("/api/subtitles/download", {
        url: item.url,
        name: item.name,
        episode: parseEpisode(episodeText),
        work: selectedWork,
      });
      if (seq !== searchSeqRef.current) return;
      onPicked(path, targetRole);
      toast(tr("已下载并填入字幕", "Downloaded and filled in the subtitles"));
      onClose();
    } catch (e) {
      if (seq === searchSeqRef.current) toast((e as Error).message, true);
    }
    if (seq === searchSeqRef.current) setBusyId(null);
  };

  const extractTrack = async (track: EmbeddedSubtitleTrack) => {
    const seq = searchSeqRef.current;
    const targetRole = role;
    setBusyId(`track:${track.number}`);
    try {
      if (batch) {
        const res = await call<{ folder: string; extracted: number; skipped: number }>(
          "/api/subtitles/extract-batch",
          {
            folder: video,
            track: track.number,
          },
        );
        if (seq !== searchSeqRef.current) return;
        onPicked(res.folder, targetRole);
        toast(
          res.skipped > 0
            ? tr(
                `已提取 ${res.extracted} 集内封字幕并填入文件夹（${res.skipped} 集跳过）`,
                `Extracted embedded subtitles for ${res.extracted} episodes (${res.skipped} skipped)`,
              )
            : tr(
                `已提取 ${res.extracted} 集内封字幕并填入文件夹`,
                `Extracted embedded subtitles for ${res.extracted} episodes`,
              ),
        );
      } else {
        const { path } = await call<{ path: string }>("/api/subtitles/extract", {
          video,
          track: track.number,
        });
        if (seq !== searchSeqRef.current) return;
        onPicked(path, targetRole);
        toast(tr("已提取内封字幕并填入", "Extracted embedded subtitles"));
      }
      onClose();
    } catch (e) {
      if (seq === searchSeqRef.current) toast((e as Error).message, true);
    }
    if (seq === searchSeqRef.current) setBusyId(null);
  };

  const saveApiKeys = async () => {
    setSavingKeys(true);
    try {
      const payload: { jimaku?: string; assrt?: string } = {};
      if (jimakuInput.trim()) payload.jimaku = jimakuInput.trim();
      if (assrtInput.trim()) payload.assrt = assrtInput.trim();
      const res = await call<{ keys: SubtitleKeyStatus }>("/api/subtitles/keys", payload);
      setKeys(res.keys);
      onKeysChanged?.(res.keys);
      setJimakuInput("");
      setAssrtInput("");
      setShowKeys(false);
      toast(tr("已保存 API Key", "API keys saved"));
      if (selectedWork || query.trim()) {
        void runSubSearch(selectedWork, query.trim() ? [query.trim()] : [], currentEpisode());
      }
    } catch (e) {
      toast((e as Error).message, true);
    }
    setSavingKeys(false);
  };

  const clearApiKey = async (which: "jimaku" | "assrt") => {
    setSavingKeys(true);
    try {
      const res = await call<{ keys: SubtitleKeyStatus }>("/api/subtitles/keys", {
        [which]: "",
      });
      setKeys(res.keys);
      onKeysChanged?.(res.keys);
      toast(tr("已清除 Key", "Key cleared"));
    } catch (e) {
      toast((e as Error).message, true);
    }
    setSavingKeys(false);
  };

  const localFolders = batch ? (local?.folders ?? []) : [];
  const extractableTracks = (local?.embedded ?? []).filter((t) => t.extractable);
  const ungroupedLabel = tr("未标注字幕组", "Other releases");
  const subtitleGroups = useMemo(
    () => groupOnlineSubtitles(result?.items ?? [], ungroupedLabel, role),
    [result?.items, ungroupedLabel, role],
  );
  const neededKey = (neededEpisodes ?? []).join(",");
  const neededSet = useMemo(
    () => new Set(neededKey ? neededKey.split(",").map(Number) : []),
    [neededKey],
  );

  const neededSetRef = useRef(neededSet);
  neededSetRef.current = neededSet;
  const subtitleGroupsRef = useRef(subtitleGroups);
  subtitleGroupsRef.current = subtitleGroups;

  useEffect(() => {
    const groups = subtitleGroupsRef.current;
    const neededNow = neededSetRef.current;
    const total = result?.items.length ?? 0;
    if (groups.length <= 1 || total <= 6) {
      setExpandedGroups(new Set(groups.map((g) => g.key)));
    } else {
      setExpandedGroups(new Set());
    }
    if (batch) {
      const next: Record<string, Set<string>> = {};
      for (const group of groups) {
        const single = group.items.filter((i) => i.format !== "zip");
        const needed =
          neededNow.size > 0
            ? single.filter((i) => i.episode !== null && neededNow.has(i.episode))
            : [];
        next[group.key] = new Set((needed.length > 0 ? needed : single).map((i) => i.id));
      }
      setSelectedByGroup(next);
    } else {
      setSelectedByGroup({});
    }
  }, [result, batch, role]);

  const toggleGroup = (key: string) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleItemSelected = (groupKey: string, itemId: string) => {
    setSelectedByGroup((prev) => {
      const current = new Set(prev[groupKey] ?? []);
      if (current.has(itemId)) current.delete(itemId);
      else current.add(itemId);
      return { ...prev, [groupKey]: current };
    });
  };

  const setGroupSelection = (groupKey: string, ids: string[]) => {
    setSelectedByGroup((prev) => ({ ...prev, [groupKey]: new Set(ids) }));
  };

  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogContent className="top-[4vh] flex max-h-[92vh] translate-y-0 flex-col overflow-x-hidden overflow-y-auto sm:max-w-[920px]">
        <DialogHeader>
          <DialogTitle>
            {batch
              ? role === "main"
                ? tr("批量查找主字幕", "Find main subtitles (batch)")
                : tr("批量查找辅助字幕", "Find secondary subtitles (batch)")
              : role === "main"
                ? tr("查找主字幕", "Find main subtitles")
                : tr("查找辅助字幕", "Find secondary subtitles")}
          </DialogTitle>
        </DialogHeader>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3.5">
          <form className="flex min-w-0 flex-wrap items-center gap-2" onSubmit={onSubmit}>
            <Input
              className="min-w-[180px] flex-1"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={tr(
                "番剧或影视名（支持中/日/英，多个词可用 / 分隔）",
                "Anime or show title (use / to try several keywords)",
              )}
            />
            {!batch && (
              <Input
                className="w-[88px] shrink-0"
                value={episodeText}
                onChange={(e) => setEpisodeText(e.target.value)}
                placeholder={tr("集数", "Ep #")}
                aria-label={tr("集数", "Episode number")}
              />
            )}
            <Button type="submit" className="shrink-0" disabled={searchingWorks || searchingSubs}>
              <SearchIcon className="mr-1 size-4" />
              {tr("搜索", "Search")}
            </Button>
          </form>

          {local?.siblings.length || localFolders.length || extractableTracks.length ? (
            <div className="flex min-w-0 flex-col gap-1.5 rounded-lg border bg-muted/40 p-2.5 text-xs">
              <div className="font-medium text-foreground">
                {tr("本地已有字幕", "Already on this computer")}
              </div>
              {localFolders.map((f) => (
                <div key={f.path} className="flex min-w-0 items-center gap-2">
                  <span className="min-w-0 flex-1 truncate" title={f.path}>
                    {f.same_as_videos
                      ? tr("视频所在文件夹（含字幕）", "Video folder (has subtitles)")
                      : f.name}
                    {" · "}
                    <span className="text-muted-foreground">
                      {tr(`${f.count} 个字幕`, `${f.count} subtitles`)}
                      {f.languages.length > 0
                        ? ` · ${f.languages.map(formatLanguage).filter(Boolean).join(" / ")}`
                        : ""}
                    </span>
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="shrink-0"
                    onClick={() => {
                      onPicked(f.path, role);
                      onClose();
                    }}
                  >
                    {tr("选用文件夹", "Use folder")}
                  </Button>
                </div>
              ))}
              {local?.siblings.map((s) => (
                <div key={s.path} className="flex min-w-0 items-center gap-2">
                  <span className="min-w-0 flex-1 truncate font-mono" title={s.name}>
                    {middleTruncate(s.name, 76, 28)}
                  </span>
                  {s.language && (
                    <span className="shrink-0 text-muted-foreground">
                      {formatLanguage(s.language)}
                    </span>
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="shrink-0"
                    onClick={() => {
                      onPicked(s.path, role);
                      onClose();
                    }}
                  >
                    {tr("选用", "Use")}
                  </Button>
                </div>
              ))}
              {extractableTracks.map((t) => (
                <div key={t.number} className="flex min-w-0 items-center gap-2">
                  <span className="min-w-0 flex-1 truncate">
                    {batch && (local?.video_count ?? 0) > 1
                      ? tr(
                          `视频内封轨 #${t.number + 1}（共 ${local?.video_count} 个视频）`,
                          `Embedded track #${t.number + 1} (${local?.video_count} videos)`,
                        )
                      : tr(`视频内封轨 #${t.number + 1}`, `Embedded track #${t.number + 1}`)}{" "}
                    · {formatLanguage(t.language) || t.tag || t.codec.toUpperCase()}
                    {t.title ? ` · ${t.title}` : ""}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="shrink-0"
                    disabled={busyId !== null}
                    onClick={() => extractTrack(t)}
                  >
                    {busyId === `track:${t.number}`
                      ? batch
                        ? tr("批量提取中…", "Extracting all…")
                        : tr("提取中…", "Extracting…")
                      : batch
                        ? tr("批量提取并选用", "Extract all & use")
                        : tr("提取并选用", "Extract & use")}
                  </Button>
                </div>
              ))}
            </div>
          ) : null}

          {(searchingWorks || works.length > 0) && (
            <div className="flex min-w-0 flex-col gap-1.5">
              <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                <span>
                  {tr(
                    "匹配到的正式作品（点击可切换季或条目）",
                    "Matched official titles (click to switch)",
                  )}
                </span>
                {searchingWorks && <Spinner className="size-3.5" />}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {works.slice(0, 6).map((w) => {
                  const active = selectedWork?.key === w.key;
                  const sub = [
                    w.year ? String(w.year) : "",
                    w.native && w.native !== w.title ? w.native : "",
                  ]
                    .filter(Boolean)
                    .join(" · ");
                  return (
                    <button
                      key={w.key}
                      type="button"
                      onClick={() => pickWork(w)}
                      className={cn(
                        "flex max-w-full cursor-pointer flex-col items-start rounded-lg border px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-accent/60",
                        active
                          ? "border-primary bg-accent font-medium"
                          : "border-border bg-background",
                      )}
                    >
                      <span className="max-w-[260px] truncate">{w.title}</span>
                      {sub && (
                        <span className="max-w-[260px] truncate text-[11px] font-normal text-muted-foreground">
                          {sub}
                        </span>
                      )}
                    </button>
                  );
                })}
                {works.length > 0 && query.trim() && (
                  <button
                    type="button"
                    onClick={() => pickWork(null)}
                    title={tr(
                      "不使用上方匹配到的作品，直接按输入框文字搜索",
                      "Skip matched titles and search with your raw text",
                    )}
                    className={cn(
                      "cursor-pointer rounded-lg border px-2.5 py-1.5 text-xs transition-colors hover:bg-accent/60",
                      selectedWork === null
                        ? "border-primary bg-accent font-medium"
                        : "border-border bg-background text-muted-foreground",
                    )}
                  >
                    {tr("以上都不是", "None of these")}
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
            <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                <span>
                  {batch
                    ? tr(
                        "可一键下载的在线字幕（点「下载整组」或点击压缩包下载并解压到文件夹）",
                        "Online subtitles (download a whole group or click a zip pack to unpack into a folder)",
                      )
                    : tr(
                        "可一键下载的在线字幕（点击任意行下载并填入）",
                        "Online subtitles (click any row to download & use)",
                      )}
                </span>
                {searchingSubs && <Spinner className="size-3.5" />}
              </div>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                className="shrink-0"
                onClick={() => setShowKeys((v) => !v)}
              >
                <KeyRoundIcon className="mr-1 size-3.5" />
                {tr("配置字幕站 Key", "Configure API keys")}
              </Button>
            </div>

            {showKeys && (
              <div className="flex flex-col gap-2 rounded-lg border bg-muted/40 p-3 text-xs">
                <Note>
                  {tr(
                    "Key 只保存在本机用户配置目录，不会写进工作区。配置一次即可在所有工作区复用。",
                    "Keys are saved only in your local user config folder, outside any workspace.",
                  )}
                </Note>
                <div className="flex flex-col gap-1">
                  <div className="flex items-center justify-between">
                    <span>
                      <b>Jimaku.cc</b>{" "}
                      {tr("（日语动画字幕，免费注册获取：", "(Japanese anime subtitles; free at ")}
                      <a
                        href="https://jimaku.cc/account"
                        target="_blank"
                        rel="noreferrer"
                        className="underline"
                      >
                        jimaku.cc/account
                      </a>
                      {tr("）", ")")}
                    </span>
                    {keys.jimaku && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={savingKeys}
                        onClick={() => clearApiKey("jimaku")}
                      >
                        {tr("清除已存 Key", "Clear saved key")}
                      </Button>
                    )}
                  </div>
                  <Input
                    type="password"
                    value={jimakuInput}
                    onChange={(e) => setJimakuInput(e.target.value)}
                    placeholder={
                      keys.jimaku
                        ? tr(
                            "已配置（留空不变，输入新 Key 可覆盖）",
                            "Saved (enter a new key to replace)",
                          )
                        : tr("粘贴 Jimaku API Key", "Paste your Jimaku API key")
                    }
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <div className="flex items-center justify-between">
                    <span>
                      <b>{tr("伪射手 ASSRT", "ASSRT")}</b>{" "}
                      {tr("（中文字幕，可选，免费获取：", "(Chinese subtitles, optional; free at ")}
                      <a
                        href="https://assrt.net/user/api"
                        target="_blank"
                        rel="noreferrer"
                        className="underline"
                      >
                        assrt.net/user/api
                      </a>
                      {tr("）", ")")}
                    </span>
                    {keys.assrt && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={savingKeys}
                        onClick={() => clearApiKey("assrt")}
                      >
                        {tr("清除已存 Token", "Clear saved token")}
                      </Button>
                    )}
                  </div>
                  <Input
                    type="password"
                    value={assrtInput}
                    onChange={(e) => setAssrtInput(e.target.value)}
                    placeholder={
                      keys.assrt
                        ? tr(
                            "已配置（留空不变，输入新 Token 可覆盖）",
                            "Saved (enter a new token to replace)",
                          )
                        : tr("粘贴 ASSRT Token（可选）", "Paste your ASSRT token (optional)")
                    }
                  />
                </div>
                <div>
                  <Button
                    type="button"
                    size="sm"
                    disabled={savingKeys || (!jimakuInput.trim() && !assrtInput.trim())}
                    onClick={saveApiKeys}
                  >
                    {tr("保存 Key", "Save keys")}
                  </Button>
                </div>
              </div>
            )}

            {result?.warnings.map((w) => (
              <Note key={w} warn>
                {w}
              </Note>
            ))}

            {!keys.jimaku && role === "main" && !showKeys && (
              <Note>
                {tr(
                  "免 Key 已支持从 Kitsunekko 直接下载日语动画字幕；配置免费的 Jimaku.cc API Key 后还能覆盖更多新番与日剧字幕。",
                  "Japanese anime subtitles from Kitsunekko work without a key; add a free Jimaku.cc API key for broader coverage.",
                )}
              </Note>
            )}

            {result && result.items.length > 0 ? (
              <div className="flex max-h-[58vh] min-h-0 min-w-0 flex-col gap-1.5 overflow-x-hidden overflow-y-auto rounded-lg border p-1.5">
                {subtitleGroups.map((group) => {
                  const isOpen = expandedGroups.has(group.key);
                  const formats = [...new Set(group.items.map((i) => i.format.toUpperCase()))].join(
                    " / ",
                  );
                  const singleFiles = group.items.filter((i) => i.format !== "zip");
                  const selectedIds = selectedByGroup[group.key] ?? new Set<string>();
                  const selectedFiles = singleFiles.filter((i) => selectedIds.has(i.id));
                  const neededInGroup =
                    neededSet.size > 0
                      ? singleFiles.filter((i) => i.episode !== null && neededSet.has(i.episode))
                      : [];
                  const canDownloadGroup = batch && singleFiles.length >= 1;
                  const groupBusyKey = `group:${group.key}`;
                  const isGroupBusy = busyId === groupBusyKey;
                  const allSelected =
                    singleFiles.length > 0 && selectedFiles.length === singleFiles.length;
                  return (
                    <div key={group.key} className="flex min-w-0 flex-col gap-1">
                      <div className="flex w-full min-w-0 items-center gap-1 rounded-md bg-muted/45 pr-1 transition-colors hover:bg-muted/80">
                        <button
                          type="button"
                          onClick={() => toggleGroup(group.key)}
                          aria-expanded={isOpen}
                          className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 px-2 py-1.5 text-left text-xs font-medium"
                        >
                          {isOpen ? (
                            <ChevronDownIcon className="size-3.5 shrink-0 text-muted-foreground" />
                          ) : (
                            <ChevronRightIcon className="size-3.5 shrink-0 text-muted-foreground" />
                          )}
                          <span className="min-w-0 flex-1 truncate" title={group.label}>
                            {group.label}
                          </span>
                          <span className="shrink-0 text-[11px] font-normal text-muted-foreground">
                            {formats} · {tr(`${group.items.length} 个`, `${group.items.length}`)}
                          </span>
                        </button>
                        {canDownloadGroup && (
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            className="shrink-0"
                            disabled={busyId !== null || selectedFiles.length === 0}
                            onClick={() => downloadBatch(selectedFiles, group.label, groupBusyKey)}
                          >
                            {isGroupBusy ? (
                              <>
                                <Spinner className="mr-1 size-3" />
                                {tr("下载中…", "Downloading…")}
                              </>
                            ) : (
                              <>
                                <DownloadIcon className="mr-1 size-3" />
                                {allSelected
                                  ? tr(
                                      `下载整组（${selectedFiles.length} 个）`,
                                      `Download all (${selectedFiles.length})`,
                                    )
                                  : tr(
                                      `下载已选（${selectedFiles.length} 个）`,
                                      `Download selected (${selectedFiles.length})`,
                                    )}
                              </>
                            )}
                          </Button>
                        )}
                      </div>

                      {isOpen && (
                        <div className="ml-2.5 flex min-w-0 flex-col gap-0.5 border-l pl-2">
                          {batch && singleFiles.length >= 2 && (
                            <div className="flex flex-wrap items-center gap-1.5 px-2 py-1 text-[11px] text-muted-foreground">
                              <span>
                                {tr(
                                  `已选 ${selectedFiles.length} / ${singleFiles.length} 个`,
                                  `${selectedFiles.length} of ${singleFiles.length} selected`,
                                )}
                              </span>
                              <Button
                                type="button"
                                variant="ghost"
                                size="xs"
                                className="h-5 px-1.5 text-[11px]"
                                onClick={() =>
                                  setGroupSelection(
                                    group.key,
                                    singleFiles.map((i) => i.id),
                                  )
                                }
                              >
                                {tr("全选", "All")}
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                size="xs"
                                className="h-5 px-1.5 text-[11px]"
                                onClick={() => setGroupSelection(group.key, [])}
                              >
                                {tr("清空", "None")}
                              </Button>
                              {neededInGroup.length > 0 &&
                                neededInGroup.length < singleFiles.length && (
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="xs"
                                    className="h-5 px-1.5 text-[11px]"
                                    onClick={() =>
                                      setGroupSelection(
                                        group.key,
                                        neededInGroup.map((i) => i.id),
                                      )
                                    }
                                  >
                                    {tr(
                                      `仅选待导入（${neededInGroup.length} 个）`,
                                      `Only remaining (${neededInGroup.length})`,
                                    )}
                                  </Button>
                                )}
                            </div>
                          )}
                          {group.items.map((item) => {
                            const isBusy = busyId === item.id;
                            const isZip = item.format === "zip";
                            if (batch && !isZip) {
                              const checked = selectedIds.has(item.id);
                              return (
                                <label
                                  key={item.id}
                                  className="flex w-full min-w-0 cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-left text-xs transition-colors hover:bg-accent/70"
                                >
                                  <Checkbox
                                    checked={checked}
                                    disabled={busyId !== null}
                                    onCheckedChange={() => toggleItemSelected(group.key, item.id)}
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div
                                      className="truncate font-mono text-foreground"
                                      title={item.name}
                                    >
                                      {middleTruncate(item.name, 84, 30)}
                                    </div>
                                    <div className="flex flex-wrap gap-2 text-[11px] text-muted-foreground">
                                      <span>{formatSource(item.source)}</span>
                                      <span>{item.format.toUpperCase()}</span>
                                      {item.language && (
                                        <span>{formatLanguage(item.language)}</span>
                                      )}
                                      {item.size ? <span>{formatSize(item.size)}</span> : null}
                                    </div>
                                  </div>
                                </label>
                              );
                            }
                            return (
                              <button
                                key={item.id}
                                type="button"
                                disabled={busyId !== null}
                                onClick={() => downloadItem(item)}
                                className="group flex w-full min-w-0 cursor-pointer items-center gap-3 rounded-md px-2 py-1.5 text-left text-xs transition-colors hover:bg-accent/70 focus-visible:bg-accent/70 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                              >
                                <div className="min-w-0 flex-1">
                                  <div
                                    className="truncate font-mono text-foreground"
                                    title={item.name}
                                  >
                                    {middleTruncate(item.name, 84, 30)}
                                  </div>
                                  <div className="flex flex-wrap gap-2 text-[11px] text-muted-foreground">
                                    <span>{formatSource(item.source)}</span>
                                    <span>{item.format.toUpperCase()}</span>
                                    {item.language && <span>{formatLanguage(item.language)}</span>}
                                    {item.size ? <span>{formatSize(item.size)}</span> : null}
                                  </div>
                                </div>
                                <span
                                  className={cn(
                                    "inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-primary transition-opacity",
                                    isBusy
                                      ? "opacity-100"
                                      : "opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100",
                                  )}
                                >
                                  {isBusy ? (
                                    <>
                                      <Spinner className="size-3" />
                                      {tr("下载中…", "Downloading…")}
                                    </>
                                  ) : (
                                    <>
                                      <DownloadIcon className="size-3.5" />
                                      {batch
                                        ? tr("下载并解压整包", "Download & unpack all")
                                        : tr("下载并填入", "Download & use")}
                                    </>
                                  )}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            ) : (
              !searchingSubs &&
              (keys.jimaku || keys.assrt || role === "main") &&
              result && (
                <Note>
                  {tr(
                    "在线接口没有找到这一集的直接下载结果，可以试试切换上方作品条目、清空集数，或点下方链接去字幕站网页查找。",
                    "No direct downloads were found for this episode. Try another matched title above, clear the episode number, or open a site link below.",
                  )}
                </Note>
              )
            )}
          </div>

          {result && result.links.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <div className="text-xs font-medium text-muted-foreground">
                {tr(
                  "带片名直达字幕站网页（免 Key）",
                  "Open pre-filled search pages (no key needed)",
                )}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {result.links.map((l) => (
                  <a
                    key={l.site}
                    href={l.url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded-md border bg-background px-2.5 py-1 text-xs text-foreground transition-colors hover:bg-accent"
                  >
                    <span>{l.site}</span>
                    <span className="text-[11px] text-muted-foreground">
                      ({formatLanguage(l.language)})
                    </span>
                    <ExternalLinkIcon className="size-3 text-muted-foreground" />
                  </a>
                ))}
              </div>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
