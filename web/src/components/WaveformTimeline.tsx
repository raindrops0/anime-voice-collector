import { cn } from "cn";
import { CopyPlusIcon, RotateCcwIcon, SlidersHorizontalIcon } from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { call, type Clip, type Summary } from "../api";
import { stamp } from "../format";
import { tr } from "../language";
import type { Player } from "../playback";
import { Tag } from "./Pills";
import { Tip } from "./Tip";

interface WaveformData {
  window_start: number;
  window_end: number;
  peaks: number[];
}

interface EditClipResponse {
  clip: Clip;
  state: Summary;
}

const MIN_LEN = 0.05;
const WAVE_CACHE = new Map<string, WaveformData>();

function cacheWaveform(key: string, data: WaveformData) {
  if (WAVE_CACHE.size > 120) {
    const first = WAVE_CACHE.keys().next().value;
    if (first !== undefined) WAVE_CACHE.delete(first);
  }
  WAVE_CACHE.set(key, data);
}

interface WaveformTimelineProps {
  clip: Clip;
  playerRef: RefObject<Player | null>;
  /* Incremented when the user presses T to toggle the inline fine-tune drawer. */
  toggleSignal: number;
  /* Reports live unsaved boundaries to Stage/EpisodePlayer so video + vocals preview in sync. */
  onDraftRange: (range: { start: number; end: number } | null) => void;
  onSaved: (clip: Clip, state: Summary) => void;
  onForked?: (clip: Clip, state: Summary) => void;
  onError: (message: string) => void;
}

export function WaveformTimeline({
  clip,
  playerRef,
  toggleSignal,
  onDraftRange,
  onSaved,
  onForked,
  onError,
}: WaveformTimelineProps) {
  const [winPad, setWinPad] = useState<2 | 5>(2);
  const [expanded, setExpanded] = useState(false);
  const [draft, setDraft] = useState<{
    forId: string;
    start: number;
    end: number;
    text: string;
  }>({
    forId: clip.id,
    start: clip.start,
    end: clip.end,
    text: clip.spoken_problem ? "" : clip.spoken || clip.text,
  });
  const [saving, setSaving] = useState(false);
  const [forking, setForking] = useState(false);

  /* Reset draft whenever the focused clip changes or its saved bounds/text update. */
  const baseText = clip.spoken_problem ? "" : clip.spoken || clip.text;
  const clipSig = `${clip.id}-${clip.start}-${clip.end}-${baseText}`;
  const prevSig = useRef(clipSig);
  useEffect(() => {
    if (prevSig.current !== clipSig) {
      prevSig.current = clipSig;
      setDraft({ forId: clip.id, start: clip.start, end: clip.end, text: baseText });
      onDraftRange(null);
    }
  }, [clipSig, clip.id, clip.start, clip.end, baseText, onDraftRange]);

  /* Toggle inline fine-tune controls when T shortcut fires. */
  const prevSignal = useRef(toggleSignal);
  useEffect(() => {
    if (toggleSignal !== prevSignal.current) {
      prevSignal.current = toggleSignal;
      setExpanded((v) => !v);
    }
  }, [toggleSignal]);

  const start = draft.forId === clip.id ? draft.start : clip.start;
  const end = draft.forId === clip.id ? draft.end : clip.end;
  const text = draft.forId === clip.id ? draft.text : baseText;

  const boundsDirty = Math.abs(start - clip.start) > 1e-4 || Math.abs(end - clip.end) > 1e-4;
  const textDirty = text.trim() !== baseText.trim();
  const dirty = boundsDirty || textDirty;

  /* Load vocal waveform peaks around this clip (cached per clip bounds + pad). */
  const cacheKey = `${clip.id}-${clip.start}-${clip.end}-${winPad}`;
  const [waveState, setWaveState] = useState<{
    key: string;
    data: WaveformData | null;
    error?: string;
  }>(() => ({
    key: cacheKey,
    data: WAVE_CACHE.get(cacheKey) ?? null,
  }));
  useEffect(() => {
    const cached = WAVE_CACHE.get(cacheKey);
    if (cached) {
      setWaveState({ key: cacheKey, data: cached });
      return;
    }
    let alive = true;
    call<WaveformData>(`/api/clip/${encodeURIComponent(clip.id)}/waveform?pad=${winPad}&bins=160`)
      .then((d) => {
        cacheWaveform(cacheKey, d);
        if (alive) setWaveState({ key: cacheKey, data: d });
      })
      .catch((e) => {
        if (alive)
          setWaveState({
            key: cacheKey,
            data: null,
            error:
              e instanceof Error
                ? e.message
                : tr(
                    "无法加载波形数据，请检查该集音频文件是否存在。",
                    "Failed to load waveform data.",
                  ),
          });
      });
    return () => {
      alive = false;
    };
  }, [clip.id, winPad, cacheKey]);

  const wave = waveState.key === cacheKey ? waveState.data : null;
  const waveError = waveState.key === cacheKey ? waveState.error : undefined;
  const winStart =
    wave?.window_start ?? Math.max(0, Math.min(clip.orig_start, clip.start) - winPad);
  const winEnd = wave?.window_end ?? Math.max(clip.orig_end, clip.end) + winPad;
  const winSpan = Math.max(0.1, winEnd - winStart);

  const toPct = (t: number) => Math.max(0, Math.min(100, ((t - winStart) / winSpan) * 100));
  const clampStart = (t: number) =>
    Math.round(Math.max(winStart, Math.min(end - MIN_LEN, t)) * 1000) / 1000;
  const clampEnd = (t: number) =>
    Math.round(Math.min(winEnd, Math.max(start + MIN_LEN, t)) * 1000) / 1000;

  const updateBounds = (nextStart: number, nextEnd: number) => {
    setDraft({ forId: clip.id, start: nextStart, end: nextEnd, text });
    const changed = Math.abs(nextStart - clip.start) > 1e-4 || Math.abs(nextEnd - clip.end) > 1e-4;
    onDraftRange(changed ? { start: nextStart, end: nextEnd } : null);
  };

  /* Live 60fps playhead synced directly to the video/audio player, with zero React re-renders. */
  const playheadRef = useRef<HTMLDivElement | null>(null);
  const winRef = useRef({ winStart, winSpan });
  useEffect(() => {
    winRef.current = { winStart, winSpan };
  }, [winStart, winSpan]);

  useEffect(() => {
    let frame = 0;
    const tick = () => {
      const el = playheadRef.current;
      const t = playerRef.current?.time() ?? null;
      if (el) {
        const { winStart: ws, winSpan: span } = winRef.current;
        if (t !== null && t >= ws - 0.05 && t <= ws + span + 0.05) {
          const pct = Math.max(0, Math.min(100, ((t - ws) / span) * 100));
          el.style.left = `${pct}%`;
          el.style.opacity = "1";
        } else {
          el.style.opacity = "0";
        }
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playerRef]);

  /* Pointer dragging for left/right trim handles and click-to-seek on the waveform. */
  const trackRef = useRef<HTMLDivElement | null>(null);
  const dragging = useRef<"start" | "end" | null>(null);

  const timeFromClientX = (clientX: number) => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return winStart;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    return winStart + ratio * winSpan;
  };

  const onHandleDown = (which: "start" | "end", e: PointerEvent<HTMLDivElement>) => {
    e.stopPropagation();
    dragging.current = which;
    setExpanded(true);
    e.currentTarget.setPointerCapture(e.pointerId);
    const t = timeFromClientX(e.clientX);
    if (which === "start") {
      const next = clampStart(t);
      updateBounds(next, end);
      playerRef.current?.seek(next, false);
    } else {
      const next = clampEnd(t);
      updateBounds(start, next);
      playerRef.current?.seek(next, false);
    }
  };

  const onHandleMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    const t = timeFromClientX(e.clientX);
    if (dragging.current === "start") {
      const next = clampStart(t);
      updateBounds(next, end);
      playerRef.current?.seek(next, false);
    } else {
      const next = clampEnd(t);
      updateBounds(start, next);
      playerRef.current?.seek(next, false);
    }
  };

  /* When the adjusted end sits after the original dashed end, preview from that original end so the
     user hears the newly added tail; otherwise preview from the interval start. */
  const endPreviewStart = (nextEnd: number) =>
    nextEnd > clip.orig_end + 1e-3 ? Math.max(start, clip.orig_end) : start;

  const onHandleUp = (e: PointerEvent<HTMLDivElement>) => {
    const which = dragging.current;
    if (!which) return;
    dragging.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      /* Already released. */
    }
    /* Immediately preview the adjusted boundary with synchronized video + vocals. */
    const previewAt = which === "start" ? start : endPreviewStart(end);
    playerRef.current?.seek(previewAt, true);
  };

  const onTrackClick = (e: PointerEvent<HTMLDivElement>) => {
    if (dragging.current) return;
    const t = timeFromClientX(e.clientX);
    const winEnd = winStart + winSpan;
    playerRef.current?.seek(t, true, t > end - 0.01 ? winEnd : undefined);
  };

  const nudgeStart = (delta: number) => {
    const next = clampStart(start + delta);
    updateBounds(next, end);
    playerRef.current?.seek(next, true);
  };

  const nudgeEnd = (delta: number) => {
    const next = clampEnd(end + delta);
    updateBounds(start, next);
    playerRef.current?.seek(endPreviewStart(next), true);
  };

  const clipIdRef = useRef(clip.id);
  clipIdRef.current = clip.id;

  const save = async () => {
    const targetId = clip.id;
    setSaving(true);
    try {
      const payload: { clip: string; start: number; end: number; text?: string } = {
        clip: targetId,
        start,
        end,
      };
      if (textDirty) payload.text = text.trim();
      const res = await call<EditClipResponse>("/api/clip/edit", payload);
      if (clipIdRef.current === targetId) onDraftRange(null);
      onSaved(res.clip, res.state);
    } catch (e) {
      onError(
        e instanceof Error
          ? e.message
          : tr("保存精修失败，请确认本地服务仍在运行后重试。", "Failed to save trim changes."),
      );
    } finally {
      setSaving(false);
    }
  };

  const cancel = () => {
    setDraft({ forId: clip.id, start: clip.start, end: clip.end, text: baseText });
    onDraftRange(null);
    setExpanded(false);
  };

  const reset = async () => {
    const targetId = clip.id;
    setSaving(true);
    try {
      const res = await call<EditClipResponse>("/api/clip/edit", {
        clip: targetId,
        reset: true,
      });
      if (clipIdRef.current === targetId) {
        onDraftRange(null);
        setExpanded(false);
      }
      onSaved(res.clip, res.state);
    } catch (e) {
      onError(
        e instanceof Error
          ? e.message
          : tr("还原失败，请确认本地服务仍在运行后重试。", "Failed to reset trim changes."),
      );
    } finally {
      setSaving(false);
    }
  };

  const fork = async () => {
    if (!onForked || forking || saving) return;
    setForking(true);
    try {
      const res = await call<EditClipResponse>("/api/clip/fork", { clip: clip.id });
      setExpanded(true);
      onForked(res.clip, res.state);
    } catch (e) {
      onError(
        e instanceof Error
          ? e.message
          : tr("复制失败，请确认本地服务仍在运行后重试。", "Failed to duplicate clip."),
      );
    } finally {
      setForking(false);
    }
  };

  const leftPct = toPct(start);
  const rightPct = toPct(end);
  const origLeftPct = toPct(clip.orig_start);
  const origRightPct = toPct(clip.orig_end);
  const showOrig = Math.abs(start - clip.orig_start) > 1e-3 || Math.abs(end - clip.orig_end) > 1e-3;
  const duration = Math.max(0, end - start);

  return (
    <div className="mt-2 flex flex-col gap-1.5">
      {/* Compact timeline header */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs text-muted-foreground tabular-nums">
        <div className="flex items-center gap-2">
          <span>{clip.episode}</span>
          <span>{stamp(start)}</span>
          <span>{tr(`${duration.toFixed(2)} 秒`, `${duration.toFixed(2)} s`)}</span>
          {clip.edited && <Tag look="done">{tr("已精修", "Edited")}</Tag>}
          {dirty && <Tag look="review">{tr("未保存", "Unsaved")}</Tag>}
        </div>
        <div className="flex items-center gap-1">
          <div className="inline-flex overflow-hidden rounded border border-border">
            {([2, 5] as const).map((p) => (
              <button
                key={p}
                type="button"
                className={cn(
                  "px-1.5 py-0.5 text-[11px] transition-colors",
                  winPad === p
                    ? "bg-muted font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setWinPad(p)}
              >
                ±{p}s
              </button>
            ))}
          </div>
          {onForked && (
            <Tip
              text={tr(
                "复制一条相同片段，便于把中间有杂音的句子分别精修成前半句和后半句",
                "Duplicate this line so you can trim the two copies into clean halves around a mid-clip noise",
              )}
            >
              <Button
                type="button"
                variant="outline"
                size="xs"
                className="h-6 gap-1 px-2 text-xs"
                disabled={forking || saving}
                onClick={() => void fork()}
              >
                <CopyPlusIcon className="size-3" />
                {tr("复制", "Duplicate")}
              </Button>
            </Tip>
          )}
          <Button
            type="button"
            variant={expanded || dirty ? "secondary" : "outline"}
            size="xs"
            className="h-6 gap-1 px-2 text-xs"
            onClick={() => setExpanded((v) => !v)}
          >
            <SlidersHorizontalIcon className="size-3" />
            {tr("精修", "Trim")} <Kbd>T</Kbd>
          </Button>
        </div>
      </div>

      {/* Permanent synced vocal waveform strip */}
      <div
        ref={trackRef}
        onPointerDown={onTrackClick}
        title={tr(
          "点击波形定位播放，拖动两侧竖线调整片段起止边界",
          "Click waveform to seek, drag handles to trim boundaries",
        )}
        className="relative h-14 w-full cursor-pointer touch-none overflow-hidden rounded-md border border-border bg-muted/30 select-none"
      >
        {/* Amplitude bars (or clear inline error hint if waveform failed to load) */}
        {waveError ? (
          <div className="flex h-full items-center justify-center px-3 text-center text-[11px] text-destructive">
            {tr(`波形加载失败：${waveError}`, `Waveform unavailable: ${waveError}`)}
          </div>
        ) : (
          <div className="flex h-full w-full items-center gap-px px-0.5">
            {(wave?.peaks ?? []).map((p, i) => {
              const pct = ((i + 0.5) / (wave?.peaks.length || 1)) * 100;
              const inside = pct >= leftPct && pct <= rightPct;
              return (
                <div
                  key={i}
                  className={cn(
                    "flex-1 rounded-full",
                    inside ? "bg-primary/80" : "bg-muted-foreground/30",
                  )}
                  style={{ height: `${Math.max(6, Math.round(p * 86))}%` }}
                />
              );
            })}
          </div>
        )}

        {/* Dimmed regions outside selected clip */}
        <div
          className="pointer-events-none absolute inset-y-0 left-0 bg-background/50"
          style={{ width: `${leftPct}%` }}
        />
        <div
          className="pointer-events-none absolute inset-y-0 right-0 bg-background/50"
          style={{ width: `${100 - rightPct}%` }}
        />

        {/* Original subtitle boundary markers (shown when adjusted) */}
        {showOrig && (
          <>
            <div
              className="pointer-events-none absolute inset-y-0 border-l border-dashed border-muted-foreground/65"
              style={{ left: `${origLeftPct}%` }}
            />
            <div
              className="pointer-events-none absolute inset-y-0 border-l border-dashed border-muted-foreground/65"
              style={{ left: `${origRightPct}%` }}
            />
          </>
        )}

        {/* Live synced playhead */}
        <div
          ref={playheadRef}
          style={{ opacity: 0, left: "0%" }}
          className="pointer-events-none absolute inset-y-0 z-10 w-[2px] -translate-x-1/2 bg-destructive"
        />

        {/* Left trim handle */}
        <div
          role="slider"
          aria-label={tr("开始边界", "Start boundary")}
          aria-valuemin={winStart}
          aria-valuemax={winEnd}
          aria-valuenow={start}
          onPointerDown={(e) => onHandleDown("start", e)}
          onPointerMove={onHandleMove}
          onPointerUp={onHandleUp}
          onPointerCancel={onHandleUp}
          style={{ left: `${leftPct}%` }}
          className="absolute inset-y-0 z-20 flex w-4 -translate-x-1/2 cursor-ew-resize items-center justify-center"
        >
          <div className="h-full w-[2px] bg-primary" />
          <div className="absolute top-0.5 h-2.5 w-1.5 rounded-full bg-primary" />
          <div className="absolute bottom-0.5 h-2.5 w-1.5 rounded-full bg-primary" />
        </div>

        {/* Right trim handle */}
        <div
          role="slider"
          aria-label={tr("结束边界", "End boundary")}
          aria-valuemin={winStart}
          aria-valuemax={winEnd}
          aria-valuenow={end}
          onPointerDown={(e) => onHandleDown("end", e)}
          onPointerMove={onHandleMove}
          onPointerUp={onHandleUp}
          onPointerCancel={onHandleUp}
          style={{ left: `${rightPct}%` }}
          className="absolute inset-y-0 z-20 flex w-4 -translate-x-1/2 cursor-ew-resize items-center justify-center"
        >
          <div className="h-full w-[2px] bg-primary" />
          <div className="absolute top-0.5 h-2.5 w-1.5 rounded-full bg-primary" />
          <div className="absolute bottom-0.5 h-2.5 w-1.5 rounded-full bg-primary" />
        </div>
      </div>

      {/* Inline fine-tune & text edit panel */}
      {(expanded || dirty) && (
        <div className="flex flex-col gap-2 rounded-md border border-border bg-muted/20 p-2.5">
          <div className="flex flex-col gap-1.5 text-xs">
            <div className="flex items-center justify-between gap-1">
              <span className="text-muted-foreground">{tr("起始", "Start")}</span>
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeStart(-0.2)}
                >
                  -0.2
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeStart(-0.05)}
                >
                  -0.05
                </Button>
                <span className="min-w-[60px] text-center font-mono text-[11px] tabular-nums">
                  {start.toFixed(3)}
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeStart(0.05)}
                >
                  +0.05
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeStart(0.2)}
                >
                  +0.2
                </Button>
              </div>
            </div>
            <div className="flex items-center justify-between gap-1">
              <span className="text-muted-foreground">{tr("结束", "End")}</span>
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeEnd(-0.2)}
                >
                  -0.2
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeEnd(-0.05)}
                >
                  -0.05
                </Button>
                <span className="min-w-[60px] text-center font-mono text-[11px] tabular-nums">
                  {end.toFixed(3)}
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeEnd(0.05)}
                >
                  +0.05
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="h-6 px-1.5 text-[11px] tabular-nums"
                  onClick={() => nudgeEnd(0.2)}
                >
                  +0.2
                </Button>
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-1">
            <label htmlFor="inline-trim-text" className="text-[11px] text-muted-foreground">
              {tr("导出文本", "Export text")}
            </label>
            <Input
              id="inline-trim-text"
              className="h-7 text-xs"
              placeholder={
                clip.spoken_problem
                  ? tr("当前无导出文本，输入后将覆盖导出", "No spoken text yet; type to override")
                  : undefined
              }
              value={text}
              onChange={(e) => setDraft({ forId: clip.id, start, end, text: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === "Enter" && dirty && !saving) {
                  e.preventDefault();
                  void save();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  cancel();
                }
              }}
            />
          </div>

          <div className="flex items-center justify-between gap-2 pt-0.5">
            <div>
              {clip.edited && (
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  className="h-6 gap-1 px-1.5 text-xs text-muted-foreground"
                  disabled={saving}
                  onClick={() => void reset()}
                >
                  <RotateCcwIcon className="size-3" />
                  {tr("还原", "Reset")}
                </Button>
              )}
            </div>
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="xs"
                className="h-6 px-2 text-xs"
                disabled={saving}
                onClick={cancel}
              >
                {tr("取消", "Cancel")}
              </Button>
              <Button
                type="button"
                size="xs"
                className="h-6 px-2.5 text-xs"
                disabled={saving || !dirty}
                onClick={() => void save()}
              >
                {tr("保存", "Save")}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
