import { cn } from "cn";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type RefObject,
  type SyntheticEvent,
} from "react";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Spinner } from "@/components/ui/spinner";
import { media, mediaProblem, type Clip, type Roles, type Summary } from "../api";
import {
  IGNORED,
  ignoredTip,
  lowHintTip,
  lowTip,
  newTip,
  noVoiceprintTip,
  OTHER,
  type LabelText,
} from "../clips";
import { pct } from "../format";
import { tr } from "../language";
import { needsText } from "../purpose";
import {
  attachWarmAudio,
  AUDIO_PREROLL,
  CONTEXTS,
  playLog,
  playWarm,
  releaseMedia,
  SPEEDS,
  type Player,
  type Sound,
} from "../playback";
import { EpisodePlayer } from "./EpisodePlayer";
import { WaveformTimeline } from "./WaveformTimeline";
import { Avatar } from "./Avatar";
import { Chip, LowButton } from "./Chip";
import { Choice } from "./Choice";
import { NoText, Tag } from "./Pills";
import { RoleName } from "./RoleName";
import { withKeys } from "./Keys";
import { Tip } from "./Tip";

/* @container: parts inside can follow the stage's own width, which the divider changes. */
const STAGE = "@container overflow-y-auto bg-background p-4";
/* The picture's frame is always dark, in both themes. */
const SCREEN = "relative aspect-video overflow-hidden rounded-lg bg-neutral-950";
/* A message or the spinner in the middle of the screen. */
const WAIT = "absolute inset-0 grid place-items-center text-xs text-neutral-400";
/* The small heading above the choices. */
const ASK = "mt-[18px] mb-2 text-xs tracking-[0.3px] text-muted-foreground";
/* A note above the choices when the voice may be someone new. */
const STRANGER = "mb-2 rounded-lg px-2.5 py-[7px] text-xs leading-[1.7]";

/* The text that export writes for this line, in the language spoken, when it differs from the main subtitles
   shown above. For a target character's line that cannot be exported with text, the same short pill as in the
   lists (the reason is in its hint) and whatever spoken text was found. Nothing when only the sound is collected
   (see purpose.ts). */
function SpokenLine({ clip }: { clip: Clip }) {
  if (!needsText()) return null;
  if (clip.role && clip.spoken_problem)
    return (
      <div className="mx-0.5 mb-1 flex flex-wrap items-center gap-1.5 text-[13px] text-muted-foreground">
        <NoText problem={clip.spoken_problem} />
        {clip.spoken}
      </div>
    );
  if (!clip.spoken || clip.spoken === clip.text) return null;
  return (
    <Tip
      text={tr(
        "导出时写的文字，用说话的语言",
        "The text written on export, in the language spoken",
      )}
    >
      <div className="mx-0.5 mb-1 text-[15px] leading-normal text-muted-foreground">
        {clip.spoken}
      </div>
    </Tip>
  );
}

interface StageProps {
  clip: Clip | null;
  roles: Roles;
  labelText: LabelText;
  sound: Sound;
  setSound: (sound: Sound) => void;
  speed: number;
  setSpeed: (speed: number) => void;
  onAssign: (name: string, low?: boolean) => void;
  onAccept: () => void;
  onPlayRef: (name: string) => void;
  hasVideo: boolean;
  /* The line's episode has its whole copy ready (see EpisodePlayer); until then each line plays its own cut. */
  whole: boolean;
  /* The player on the stage, for replaying, pausing and cropping an avatar. */
  playerRef: RefObject<Player | null>;
  /* The line has played to its end. */
  onEnded: () => void;
  onAvatar: (name: string) => void;
  onNewRole: () => void;
  onClear: () => void;
  trimSignal: number;
  onClipEdited: (clip: Clip, state: Summary) => void;
  onClipForked?: (clip: Clip, state: Summary) => void;
  onError: (msg: string) => void;
  context: number;
  setContext: (context: number) => void;
  /* Seconds of picture before and after the line, with the vocals muted there (see Summary.picture_pad). */
  pad: number;
  dock: string[];
  /* Targets the machine does not guess yet, and how many confirmed lines it waits for. */
  waiting: Record<string, { lines: number; others: number }>;
  minLabels: number;
  /* Set when the current line is an old "Not a target" listed under Maybe missed for this character, waiting to be
     rechecked against them. */
  recheckRole?: string;
}

/* ───────────── Stage: picture, line, who is it ───────────── */

export function Stage({
  clip,
  roles,
  labelText,
  sound,
  setSound,
  speed,
  setSpeed,
  onAssign,
  onAccept,
  onPlayRef,
  hasVideo,
  whole,
  playerRef,
  onEnded,
  onAvatar,
  onNewRole,
  onClear,
  trimSignal,
  onClipEdited,
  onClipForked,
  onError,
  context,
  setContext,
  pad,
  dock,
  waiting,
  minLabels,
  recheckRole,
}: StageProps) {
  /* Targets not guessed yet, in dock order; those short of lines; and whether any has no "Not a target" to compare with. */
  const waits = dock.filter((n) => waiting[n]);
  const few = waits.filter((n) => waiting[n].lines < minLabels);
  const lonely = waits.some((n) => !waiting[n].others);
  const cutVersion = clip ? `${clip.start}-${clip.end}` : undefined;
  const line = `${clip?.id}-${clip?.start}-${clip?.end}-${sound}-${context}`;
  /* How many times "Cut again" was pressed on this line. Only this line asks for a fresh cut. */
  const [retry, setRetry] = useState<{ for: string; times: number } | null>(null);
  const fresh = retry?.for === line ? retry.times : 0;
  const shown = `${line}-${fresh}`;
  /* Which player can play, named by what it plays. "Loading" is worked out from it while drawing. It used to be
     switched on when the line changed, but a clip already cut could be ready before that ran, and then the
     spinner covered the picture for good. `problem` is set when a player failed: "" until the reason comes back
     from the server. */
  const [status, setStatus] = useState<{ for: string; problem?: string } | null>(null);
  const problem = status?.for === shown ? status.problem : undefined;
  const loading = status?.for !== shown;
  const ready = () =>
    setStatus((s) => (s?.for === shown && s.problem !== undefined ? s : { for: shown }));
  const fail = (kind: "video" | "audio") => {
    const at = shown;
    setStatus({ for: at, problem: "" });
    mediaProblem(media(kind, clip!.id, mediaContext, fresh, cutVersion))
      .catch(() => null)
      .then((reason) =>
        setStatus((s) =>
          s?.for === at
            ? {
                for: at,
                problem:
                  reason ??
                  tr(
                    "切片文件损坏，浏览器无法播放",
                    "The cut file is broken, so the browser cannot play it",
                  ),
              }
            : s,
        ),
      );
  };
  /* Which line's player is playing, so a new line starts out shown as paused. */
  const [playingFor, setPlayingFor] = useState<string | null>(null);
  const playing = playingFor === shown;
  /* The number key of each of the first 9 characters in the bottom bar; Shift + it is that character, low quality. */
  const slot = (name: string) => {
    const i = dock.indexOf(name);
    return i >= 0 && i < 9 ? i + 1 : null;
  };
  /* Episodes whose copy would not play here; they go back to one cut per line. */
  const [broken, setBroken] = useState<string[]>([]);
  /* Whether this line plays from the episode's copy is settled when the line opens: the copy can become ready
     while a line plays, and switching then would start the line over. */
  const wholeNow = !!clip && whole && !broken.includes(clip.episode);
  const [mode, setMode] = useState<{ for: string; whole: boolean } | null>(null);
  if (clip && mode?.for !== line) setMode({ for: line, whole: wholeNow });
  const fromCopy = mode?.for === line ? mode.whole && wholeNow : wholeNow;
  /* The cut's player: the video, or the vocals when there is no video. */
  const mediaRef = useRef<HTMLMediaElement | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  /* Starts the vocals when the picture reaches the line (see `follow`). */
  const voiceTimer = useRef(0);
  useEffect(() => () => clearTimeout(voiceTimer.current), [shown]);
  const [draftRange, setDraftRange] = useState<{
    forId: string;
    start: number;
    end: number;
  } | null>(null);
  const activeRange =
    clip && draftRange?.forId === clip.id
      ? { start: draftRange.start, end: draftRange.end }
      : undefined;
  const needsWiderCut =
    !fromCopy &&
    !!clip &&
    !!activeRange &&
    (activeRange.start < clip.start - context - 1e-4 ||
      activeRange.end > clip.end + context + 1e-4);
  const mediaContext = needsWiderCut ? Math.max(context, 5) : context;
  const cutKey = `${shown}-${mediaContext}`;
  /* On a new clip or wider cut the player resets its speed to defaultPlaybackRate, so set both. */
  useEffect(() => {
    for (const el of [mediaRef.current, audioRef.current]) {
      if (el) {
        el.defaultPlaybackRate = speed;
        el.playbackRate = speed;
      }
    }
  }, [speed, cutKey]);
  const clipOrigin = clip ? Math.max(0, clip.start - mediaContext - (hasVideo ? pad : 0)) : 0;
  const playStart = activeRange ? activeRange.start : clip ? Math.max(0, clip.start - context) : 0;
  const playEnd = activeRange ? activeRange.end : clip ? clip.end + context : 0;
  const pendingCutSeek = useRef<{ time: number; play: boolean } | null>(null);
  const recentCutSeek = useRef<{
    clipId: string;
    time: number;
    play: boolean;
    at: number;
  } | null>(null);
  /* If cutKey just changed right after seek() (e.g. first nudge widened mediaContext), carry the seek over. */
  useEffect(() => {
    const recent = recentCutSeek.current;
    if (!recent || !clip || recent.clipId !== clip.id || performance.now() - recent.at > 150) {
      return;
    }
    recentCutSeek.current = null;
    pendingCutSeek.current = { time: recent.time, play: recent.play };
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- only on cut element swap
  }, [cutKey]);
  const handleDraftRange = useCallback(
    (range: { start: number; end: number } | null) => {
      if (!clip) return;
      setDraftRange(range ? { forId: clip.id, ...range } : null);
    },
    [clip, setDraftRange],
  );
  const hasDraftRange = !!activeRange;
  const audioOnlyCut = !fromCopy && !hasVideo;
  const cutTargetTime = useCallback(
    (episodeTime: number) => {
      const rel = Math.max(0, episodeTime - clipOrigin);
      return audioOnlyCut && rel > 0 ? rel + AUDIO_PREROLL : rel;
    },
    [audioOnlyCut, clipOrigin],
  );
  useEffect(() => {
    cutEndedAt.current = null;
    if (fromCopy) return;
    playerRef.current = {
      replay: () => {
        const p = mediaRef.current;
        if (!p) return;
        cutEndedAt.current = null;
        const target = cutTargetTime(playStart);
        if (p instanceof HTMLAudioElement && p.playbackRate !== 1) p.playbackRate = 1;
        p.currentTime = Number.isFinite(p.duration)
          ? Math.min(target, Math.max(0, p.duration - 0.01))
          : target;
        if (p instanceof HTMLAudioElement && p.playbackRate !== speed) {
          p.defaultPlaybackRate = speed;
          p.playbackRate = speed;
        }
        if (p instanceof HTMLVideoElement) p.play().catch(() => {});
        else playWarm(p);
      },
      pause: () => mediaRef.current?.pause(),
      frame: () => (mediaRef.current instanceof HTMLVideoElement ? mediaRef.current : null),
      time: () => {
        const p = mediaRef.current;
        if (!p || p.readyState < HTMLMediaElement.HAVE_METADATA) return null;
        if (p.paused && cutEndedAt.current !== null) return cutEndedAt.current;
        const a = audioRef.current;
        if (!hasDraftRange && (p.ended || (a && a.ended))) return playEnd;
        const raw =
          clip &&
          hasVideo &&
          sound === "vocals" &&
          a &&
          a.readyState >= HTMLMediaElement.HAVE_METADATA
            ? Math.max(0, clip.start - mediaContext) + Math.max(0, a.currentTime - AUDIO_PREROLL)
            : audioOnlyCut
              ? clipOrigin + Math.max(0, p.currentTime - AUDIO_PREROLL)
              : clipOrigin + p.currentTime;
        return hasDraftRange ? raw : Math.min(playEnd, raw);
      },
      seek: (episodeTime: number, play = false) => {
        cutEndedAt.current = null;
        if (clip) {
          recentCutSeek.current = {
            clipId: clip.id,
            time: episodeTime,
            play,
            at: performance.now(),
          };
        }
        const p = mediaRef.current;
        if (!p || p.readyState < HTMLMediaElement.HAVE_METADATA) {
          pendingCutSeek.current = { time: episodeTime, play };
          return;
        }
        const rel = cutTargetTime(episodeTime);
        p.currentTime = Number.isFinite(p.duration)
          ? Math.min(rel, Math.max(0, p.duration - 0.01))
          : rel;
        if (play) {
          if (p instanceof HTMLVideoElement) p.play().catch(() => {});
          else playWarm(p);
        } else p.pause();
      },
    };
    return () => {
      playerRef.current = null;
    };
  }, [
    fromCopy,
    playerRef,
    clipOrigin,
    playStart,
    playEnd,
    clip,
    speed,
    hasVideo,
    sound,
    mediaContext,
    hasDraftRange,
    audioOnlyCut,
    cutTargetTime,
  ]);
  const cutEndedAt = useRef<number | null>(null);
  /* In per-clip mode with an active draft range (e.g. using the ±5s context cut), stop cleanly at playEnd. */
  useEffect(() => {
    if (fromCopy || !hasDraftRange) return;
    let frame = 0;
    const watch = () => {
      const p = mediaRef.current;
      const elapsed = p
        ? audioOnlyCut
          ? Math.max(0, p.currentTime - AUDIO_PREROLL)
          : p.currentTime
        : 0;
      if (p && !p.paused && clipOrigin + elapsed >= playEnd - 0.02) {
        cutEndedAt.current = playEnd;
        p.pause();
        audioRef.current?.pause();
      }
      frame = requestAnimationFrame(watch);
    };
    frame = requestAnimationFrame(watch);
    return () => cancelAnimationFrame(frame);
  }, [fromCopy, hasDraftRange, audioOnlyCut, clipOrigin, playEnd]);

  useEffect(() => {
    cutEndedAt.current = null;
    if (fromCopy) return;
    const m = mediaRef.current;
    const a = audioRef.current;
    return () => {
      releaseMedia(m);
      if (a && a !== m) releaseMedia(a);
    };
  }, [fromCopy, cutKey, hasVideo, sound]);

  if (!clip) {
    return (
      <aside className={STAGE}>
        <div className={SCREEN} data-tour="player">
          <div className={WAIT}>{tr("请在右侧选择一条台词", "Pick a line on the right")}</div>
        </div>
      </aside>
    );
  }
  const vocals = hasVideo && sound === "vocals";
  /* With vocals only, the picture plays muted and the separated vocals play instead, following the picture's
     play, pause and seek. The vocals' cut is the line itself; the picture's starts `lead` seconds earlier (`pad`,
     or less at the episode's very start), so the vocals wait that long and end that much before the picture. */
  const lead =
    Math.max(0, clip.start - mediaContext) - Math.max(0, clip.start - mediaContext - pad);
  const applyPendingCutSeek = (p: HTMLMediaElement) => {
    const req = pendingCutSeek.current;
    if (req) {
      pendingCutSeek.current = null;
      const rel = cutTargetTime(req.time);
      p.currentTime = Number.isFinite(p.duration)
        ? Math.min(rel, Math.max(0, p.duration - 0.01))
        : rel;
      if (req.play) {
        if (p instanceof HTMLVideoElement) p.play().catch(() => {});
        else playWarm(p);
      } else p.pause();
    } else if (needsWiderCut) {
      const rel = cutTargetTime(playStart);
      p.currentTime = Number.isFinite(p.duration)
        ? Math.min(rel, Math.max(0, p.duration - 0.01))
        : rel;
    }
  };
  const follow = (e: SyntheticEvent<HTMLVideoElement>, forceSeek = false) => {
    const voice = audioRef.current;
    clearTimeout(voiceTimer.current);
    if (!vocals || !voice) return;
    const picture = e.currentTarget;
    const at = picture.currentTime - lead;
    if (picture.paused || (Number.isFinite(voice.duration) && at >= voice.duration)) {
      voice.pause();
      return;
    }
    const start = () => {
      const raw = Math.max(0, picture.currentTime - lead);
      const target = raw <= 0.02 ? 0 : raw + AUDIO_PREROLL;
      /* Never yank currentTime or playbackRate on an already-playing audio element unless
         this came from an explicit seek or drift exceeds 0.25 s; mid-playback seeks pop. */
      if (
        !forceSeek &&
        !voice.paused &&
        !voice.ended &&
        Math.abs(voice.currentTime - target) < 0.25
      )
        return;
      if (Math.abs(voice.currentTime - target) > 0.02 || voice.ended) {
        voice.pause();
        if (voice.playbackRate !== 1) voice.playbackRate = 1;
        voice.currentTime = target;
      }
      if (voice.playbackRate !== speed) {
        voice.defaultPlaybackRate = speed;
        voice.playbackRate = speed;
      }
      playLog("sound on", picture.currentTime, lead);
      playWarm(voice);
    };
    if (at >= 0) start();
    else {
      voice.pause();
      voiceTimer.current = window.setTimeout(start, (-at / picture.playbackRate) * 1000);
    }
  };
  const isOther = !!clip.label && !!labelText[clip.label];
  const label = clip.label;
  return (
    <aside className={STAGE}>
      <div className={SCREEN} data-tour="player">
        {fromCopy ? (
          <>
            {!hasVideo && (
              <div className={WAIT}>
                {tr("本集未关联视频，仅提供人声音频", "This episode has no video, only vocals")}
              </div>
            )}
            <EpisodePlayer
              clip={clip}
              range={activeRange}
              hasVideo={hasVideo}
              sound={sound}
              context={context}
              pad={pad}
              speed={speed}
              playerRef={playerRef}
              onEnded={onEnded}
              onReady={ready}
              onFail={() => setBroken((b) => (b.includes(clip.episode) ? b : [...b, clip.episode]))}
              onPlaying={(on) => setPlayingFor(on ? shown : null)}
            />
          </>
        ) : hasVideo ? (
          <>
            <video
              ref={(el) => {
                mediaRef.current = el;
              }}
              key={cutKey}
              className="block size-full cursor-pointer object-contain"
              src={media("video", clip.id, mediaContext, fresh, cutVersion)}
              autoPlay
              playsInline
              muted={vocals}
              onLoadedMetadata={(e) => applyPendingCutSeek(e.currentTarget)}
              onCanPlay={ready}
              onError={(e) => {
                if (e.currentTarget.getAttribute("src")) fail("video");
              }}
              onClick={(e) => {
                const el = e.currentTarget;
                if (el.paused) {
                  if (
                    hasDraftRange &&
                    (el.ended || clipOrigin + el.currentTime >= playEnd - 0.05)
                  ) {
                    const target = Math.max(0, playStart - clipOrigin);
                    el.currentTime = Number.isFinite(el.duration)
                      ? Math.min(target, Math.max(0, el.duration - 0.01))
                      : target;
                  }
                  el.play().catch(() => {});
                } else {
                  el.pause();
                }
              }}
              onPlay={(e) => {
                cutEndedAt.current = null;
                setPlayingFor(shown);
                follow(e);
              }}
              onPause={(e) => {
                setPlayingFor(null);
                follow(e);
              }}
              onSeeked={(e) => follow(e, true)}
              onEnded={() => {
                if (!hasDraftRange) cutEndedAt.current = playEnd;
                onEnded();
              }}
            ></video>
            {vocals && (
              <audio
                ref={audioRef}
                key={`v-${cutKey}`}
                src={media("audio", clip.id, mediaContext, fresh, cutVersion)}
                preload="auto"
                onCanPlay={() => {
                  const picture = mediaRef.current;
                  const voice = audioRef.current;
                  if (
                    picture instanceof HTMLVideoElement &&
                    !picture.paused &&
                    voice &&
                    voice.paused &&
                    !voice.ended
                  ) {
                    follow({ currentTarget: picture } as SyntheticEvent<HTMLVideoElement>);
                  }
                }}
                onError={(e) => {
                  if (e.currentTarget.getAttribute("src")) fail("audio");
                }}
              ></audio>
            )}
          </>
        ) : (
          <>
            <div className={WAIT}>
              {tr("本集未关联视频，仅提供人声音频", "This episode has no video, only vocals")}
            </div>
            <audio
              ref={(el) => {
                audioRef.current = el;
                mediaRef.current = el;
                if (el) attachWarmAudio(el);
              }}
              key={cutKey}
              src={media("audio", clip.id, mediaContext, fresh, cutVersion)}
              autoPlay={speed === 1}
              onLoadedMetadata={(e) => applyPendingCutSeek(e.currentTarget)}
              onCanPlay={ready}
              onCanPlayThrough={(e) => {
                if (speed !== 1 && e.currentTarget.paused && cutEndedAt.current === null) {
                  e.currentTarget.defaultPlaybackRate = speed;
                  e.currentTarget.playbackRate = speed;
                  playWarm(e.currentTarget);
                }
              }}
              onError={(e) => {
                if (e.currentTarget.getAttribute("src")) fail("audio");
              }}
              onEnded={() => {
                if (!hasDraftRange) cutEndedAt.current = playEnd;
                onEnded();
              }}
            ></audio>
          </>
        )}
        {/* Paused: a see-through triangle. Playing: the two bars. In the bottom right corner, so it does not
            cover the speaker's face. Clicks go through to the video. */}
        {hasVideo && !loading && problem === undefined && (
          <div
            className="pointer-events-none absolute right-2 bottom-2"
            data-playing={playing || undefined}
            aria-hidden="true"
          >
            <svg
              viewBox="0 0 24 24"
              className="block size-7 rounded-full bg-black/40 fill-white/85 p-[5px]"
            >
              {playing ? (
                <>
                  <rect x="6" y="5" width="4" height="14" rx="1" />
                  <rect x="14" y="5" width="4" height="14" rx="1" />
                </>
              ) : (
                <path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5z" />
              )}
            </svg>
          </div>
        )}
        <div className={cn(WAIT, (!hasVideo || !loading) && "hidden")}>
          <Spinner className="size-[22px] text-neutral-300" />
        </div>
        {problem !== undefined && (
          <div className={cn(WAIT, "bg-black/80 p-4 text-center text-[13px] text-neutral-200")}>
            <div className="max-w-full">
              <div className="font-medium">{tr("无法播放该片段", "This line cannot play")}</div>
              <div className="mx-auto mt-1.5 mb-3 max-w-[95%] text-xs leading-relaxed break-all text-neutral-400">
                {problem || tr("正在排查原因…", "Finding out why…")}
              </div>
              <Tip
                text={tr(
                  "清除缓存切片并从原视频重新切分",
                  "Throw away the saved clip and cut it again from the original",
                )}
              >
                {/* The screen is always dark, so its button is too, in both themes. */}
                <Button
                  variant="outline"
                  className="border-neutral-600 bg-neutral-800 text-neutral-100 hover:bg-neutral-700 hover:text-neutral-100 dark:border-neutral-600 dark:bg-neutral-800 dark:hover:bg-neutral-700"
                  onClick={() => setRetry({ for: line, times: fresh + 1 })}
                >
                  {tr("重新切片", "Cut again")}
                </Button>
              </Tip>
            </div>
          </div>
        )}
      </div>
      {/* The row just below the picture controls which sound is played and how fast. */}
      <div className="mt-2 flex flex-wrap justify-between gap-2">
        {hasVideo && (
          <Choice
            small
            value={sound}
            options={[
              ["vocals", tr("只听人声", "Vocals only")],
              ["original", tr("画面原声", "Original sound")],
            ]}
            onPick={setSound}
          />
        )}
        <Tip
          text={tr(
            "播放倍速，点击后将以所选速度从头播放（参考音频同步生效）",
            "Playback speed: a click plays the line again from the start at that speed. Reference clips use it too",
          )}
        >
          <span>
            {/* A cut's players get the new speed here, so the replay starts at it; the episode's copy first moves
                to the line's start, and gets it from its own effect meanwhile. */}
            <Choice
              small
              again
              value={speed}
              options={SPEEDS.map((s) => [s, `${s}×`] as const)}
              onPick={(s) => {
                for (const el of [mediaRef.current, audioRef.current]) {
                  if (el) {
                    el.defaultPlaybackRate = s;
                    el.playbackRate = s;
                  }
                }
                setSpeed(s);
                playerRef.current?.replay();
              }}
            />
          </span>
        </Tip>
      </div>
      {/* Context extension sits directly with the other playback options (track & speed). */}
      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Tip
          text={tr(
            "无法判断说话人时，可扩展前后上下文范围。选择会持续生效直至手动更改",
            "When you can't tell who it is, play more on each side. Your choice stays until you change it",
          )}
        >
          <span className="inline-flex items-center gap-1.5">
            {tr("上下文扩展", "More context")}
            <Choice
              small
              value={context}
              options={CONTEXTS.map(
                (c) => [c, c ? tr(`±${c} 秒`, `±${c} s`) : tr("关闭", "None")] as const,
              )}
              onPick={setContext}
            />
            <Kbd>L</Kbd>
          </span>
        </Tip>
      </div>
      <WaveformTimeline
        clip={clip}
        playerRef={playerRef}
        toggleSignal={trimSignal}
        onDraftRange={handleDraftRange}
        onSaved={onClipEdited}
        onForked={onClipForked}
        onError={onError}
      />
      <div className="mx-0.5 mt-2.5 mb-1 min-h-7 text-[19px] leading-normal">
        {clip.text || (
          <span className="text-muted-foreground">
            {tr("（无字幕文本）", "(no text for this line in the subtitles)")}
          </span>
        )}
      </div>
      {clip.display && clip.display !== clip.text && (
        <Tip text={tr("辅助字幕", "Secondary subtitles")}>
          <div className="mx-0.5 mb-1 text-[15px] leading-normal text-muted-foreground">
            {clip.display}
          </div>
        </Tip>
      )}
      <SpokenLine clip={clip} />

      {label ? (
        <>
          <div className={ASK}>
            {recheckRole
              ? tr("待复查", "Recheck")
              : label === IGNORED
                ? tr("已忽略", "Ignored")
                : tr("已确认", "Confirmed")}
          </div>
          <div
            className={cn(
              "flex items-center gap-2.5 rounded-lg px-3 py-2.5",
              recheckRole
                ? "bg-warning/15 text-warning"
                : label === IGNORED
                  ? "bg-muted text-muted-foreground"
                  : "bg-success/10 text-success",
            )}
          >
            <Avatar
              role={roles[label]}
              name={label}
              blank={isOther}
              ignored={label === IGNORED}
              size="lg"
              onClick={!isOther && hasVideo ? () => onAvatar(label) : null}
              title={tr("从当前视频帧截取头像", "Crop an avatar from the picture")}
            />
            {/* The name and "Clear label" share the top row, so the note below gets the full width. */}
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                <div className="font-semibold text-foreground">
                  {isOther ? labelText[label] : <RoleName role={roles[label]} name={label} />}
                  {clip.unusable && !labelText[label] && (
                    <>
                      {" "}
                      <Tag look="unusable" tip={lowTip()}>
                        {tr("质量低", "Low quality")}
                      </Tag>
                    </>
                  )}
                </div>
                <Tip
                  text={tr(
                    "清除当前标签，恢复模型预测",
                    "Clear this line's label and go back to the machine's guess",
                  )}
                >
                  <Button variant="ghost" size="sm" className="-mr-1.5 text-xs" onClick={onClear}>
                    {tr("清除标签", "Clear label")} <Kbd>Backspace</Kbd>
                  </Button>
                </Tip>
              </div>
              <div className="mt-0.5 text-xs">
                {withKeys(
                  recheckRole
                    ? tr(
                        `在添加 ${recheckRole} 之前标为「不是目标」，尚未对比过 ${recheckRole}。若仍不是目标，按 [Q] 或 [Enter] 再次确认；若是 ${recheckRole}，按对应数字键改标`,
                        `Labeled "Not a target" before ${recheckRole} was a target, so it has not been checked against ${recheckRole} yet. Press [Q] or [Enter] to confirm it is still not a target, or pick ${recheckRole} below`,
                      )
                    : tr(
                        "如需修改，请按对应数字键或在下方重新选择；[Shift] + 数字键标记为低质量",
                        "To change it, press another number key or pick below. [Shift] + number means low quality",
                      ),
                )}
              </div>
            </div>
          </div>
          {recheckRole && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <Button onClick={onAccept}>
                {tr("仍不是目标", "Still not a target")}
                <Kbd className="ml-1">Q</Kbd>
              </Button>
            </div>
          )}
        </>
      ) : (
        <>
          <div className={ASK}>
            {clip.guess.length ? (
              tr("说话人预测概率", "Who is this? The machine's guessed probabilities")
            ) : clip.voiced ? (
              tr("说话人", "Who is this?")
            ) : (
              <Tip text={noVoiceprintTip()}>
                <span>
                  {tr(
                    "该片段过短，无法提取声纹，请手动指定说话人",
                    "This line is too short for the machine to tell who it is. Pick the character yourself",
                  )}
                </span>
              </Tip>
            )}
          </div>
          {clip.familiar === false && (
            <div className={cn(STRANGER, "bg-warning/15 text-warning")}>
              {tr(
                <>
                  与已确认角色的声纹差距较大，可能是新角色。如需收集此角色，请按 <Kbd>N</Kbd>{" "}
                  新建目标，名字以后再起也行；不是就按 <Kbd>Q</Kbd>。
                </>,
                <>
                  Not much like any confirmed character, so it may be someone not labeled yet. If
                  you want to collect them, press <Kbd>N</Kbd> for a new target and name it later;
                  if not, press <Kbd>Q</Kbd>.
                </>,
              )}
            </div>
          )}
          {clip.low != null && (
            <Tip text={lowHintTip(clip.low)}>
              <div
                className={cn(STRANGER, "border border-dashed border-destructive text-destructive")}
              >
                {tr(
                  <>
                    模型估计该片段有 {pct(clip.low)}{" "}
                    的概率质量较低，因此归入「疑似低质量」，不计入待处理。若确认低质量， 目标角色按{" "}
                    <Kbd>Shift</Kbd> + 数字标「质量低」。
                  </>,
                  <>
                    The machine puts the chance of low quality at {pct(clip.low)}, so the line is
                    listed under Maybe low quality, not work to do. If it does sound that way, mark
                    a target character "Low quality" with <Kbd>Shift</Kbd> + number.
                  </>,
                )}
              </div>
            </Tip>
          )}
          {/* Targets the machine does not guess yet: too few of their lines confirmed, or no "Not a target" to compare with. */}
          {clip.voiced && !clip.label && waits.length > 0 && (
            <div className={cn(STRANGER, "border bg-muted text-muted-foreground")}>
              {tr(
                <>
                  模型尚未开始预测 {waits.join("、")}。
                  {few.length > 0 &&
                    `一个角色确认满 ${minLabels} 句后才开始猜，现在${few.map((n) => `${n} 已确认 ${waiting[n].lines} 句`).join("，")}。`}
                  {few.some((n) => waiting[n].lines > 0) && (
                    <>
                      可到「角色」页（<Kbd>O</Kbd>）查看按声纹找出的相似台词。
                    </>
                  )}
                  {lonely && (
                    <>
                      它还得先听过别人的声音：不是你要收集的人，按 <Kbd>Q</Kbd> 标「不是目标」。
                    </>
                  )}
                </>,
                <>
                  The machine is not guessing {waits.join(", ")} yet.{" "}
                  {few.length > 0 &&
                    `It starts once ${minLabels} lines of a character are confirmed; so far ${few.map((n) => `${n} has ${waiting[n].lines}`).join(", ")}. `}
                  {few.some((n) => waiting[n].lines > 0) && (
                    <>
                      Open Characters (<Kbd>O</Kbd>) to see similar-sounding lines found by
                      voiceprint.{" "}
                    </>
                  )}
                  {lonely && (
                    <>
                      It also needs to hear other people first: label people you don't want to
                      collect "Not a target" with <Kbd>Q</Kbd>.
                    </>
                  )}
                </>,
              )}
            </div>
          )}
          {clip.familiar === null && clip.guess.length > 0 && (
            <div className={cn(STRANGER, "border bg-muted text-muted-foreground")}>
              {tr(
                <>
                  模型当前只会在底栏这些角色中进行预测。若均不匹配，需收集的新角色请按 <Kbd>N</Kbd>{" "}
                  新建，别人按 <Kbd>Q</Kbd> 标「不是目标」；确认满 20
                  句后，它会自己提醒你哪句像新面孔。
                </>,
                <>
                  For now the machine only picks among the characters at the bottom. If it is none
                  of them, press <Kbd>N</Kbd> for someone you want to collect, or <Kbd>Q</Kbd> for
                  "Not a target". After 20 confirmed lines it will point out lines that sound like
                  someone new.
                </>,
              )}
            </div>
          )}
          <div className="flex flex-col gap-1.5">
            {clip.guess
              .filter((g) => g.p >= 0.02 || g === clip.guess[0])
              .map((g, i) => {
                const k = slot(g.name);
                return (
                  <div
                    key={g.name}
                    className={cn(
                      "grid cursor-pointer grid-cols-[auto_minmax(0,1fr)_auto_auto] items-center gap-x-2.5 gap-y-1 rounded-lg border bg-background px-2.5 py-2 text-left transition-[border-color,box-shadow] hover:border-primary hover:shadow-md",
                      i === 0 && "border-primary/40 bg-accent",
                    )}
                    onClick={() => onAssign(g.name)}
                  >
                    {/* The avatar takes two rows. The probability bar has its own row, running from under the
                        name to the far right, so it does not compete with the buttons for width. */}
                    <div className="row-span-2 @max-sm:row-span-3">
                      <Avatar
                        role={roles[g.name]}
                        name={g.name}
                        blank={g.name === OTHER}
                        size="md"
                      />
                    </div>
                    <div className="truncate font-[560]">
                      {g.name === OTHER ? (
                        labelText[OTHER]
                      ) : (
                        <RoleName role={roles[g.name]} name={g.name} />
                      )}
                    </div>
                    {/* When the stage is narrow, the two buttons move to a line of their own under the
                        name, so the name keeps its room and the row never gets wider than the stage. */}
                    {g.name !== OTHER && (
                      <div className="flex justify-end gap-1.5 @max-sm:col-[2/-1] @max-sm:row-start-2 @max-sm:justify-start">
                        <Tip
                          text={tr(
                            "试听该角色的已确认参考音频",
                            "Hear a confirmed line of this character",
                          )}
                        >
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={(e) => {
                              e.stopPropagation();
                              onPlayRef(g.name);
                            }}
                          >
                            {tr("参考音", "Reference")}
                            {i === 0 ? (
                              <>
                                {" "}
                                <Kbd>R</Kbd>
                              </>
                            ) : (
                              ""
                            )}
                          </Button>
                        </Tip>
                        <LowButton
                          hotkey={k ?? undefined}
                          tip={lowTip()}
                          onClick={() => onAssign(g.name, true)}
                        />
                      </div>
                    )}
                    {/* The percentage is fixed in the last column. "Not a target" rows, which have no button, are also
                        pushed right, so the rows line up. */}
                    <span className="col-start-[-2] min-w-[34px] text-right text-xs text-muted-foreground tabular-nums">
                      {pct(g.p)}
                    </span>
                    <div className="col-[2/-1] h-1 overflow-hidden rounded-xs bg-border @max-sm:row-start-3">
                      <i className="block h-full bg-primary" style={{ width: pct(g.p) }}></i>
                    </div>
                  </div>
                );
              })}
          </div>
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            {clip.guess.length > 0 && (
              <Button onClick={onAccept}>
                {tr("是", "It's")} {labelText[clip.guess[0].name] || clip.guess[0].name}
                <Kbd className="ml-1">Enter</Kbd>
              </Button>
            )}
            {/* The same chip as in the bottom bar and under each group. */}
            <Chip
              small
              tip={newTip()}
              onPick={onNewRole}
              picture={<Avatar plus size="sm" />}
              hotkey="N"
            >
              {tr("新目标", "New target")}
            </Chip>
            <Chip
              small
              tip={ignoredTip()}
              onPick={() => onAssign(IGNORED)}
              picture={<Avatar blank ignored size="sm" />}
              hotkey="X"
            >
              {tr("忽略本条", "Ignore line")}
            </Chip>
          </div>
        </>
      )}

      <div className="mt-4 text-xs leading-[1.9] text-muted-foreground">
        {tr(
          <>
            <Kbd>J</Kbd> <Kbd>K</Kbd> 上下一句 · <Kbd>空格</Kbd> 重播 · 底部角色上标的键直接标 ·{" "}
            <Kbd>?</Kbd> 全部快捷键
          </>,
          <>
            <Kbd>J</Kbd> <Kbd>K</Kbd> next / previous · <Kbd>Space</Kbd> replay · the key on a
            character at the bottom labels the line · <Kbd>?</Kbd> all shortcuts
          </>,
        )}
      </div>
    </aside>
  );
}
