import { cn } from "cn";
import { useEffect, useRef, useState, type RefObject, type SyntheticEvent } from "react";
import { episodeMedia, media, type Clip } from "../api";
import {
  AUDIO_PREROLL,
  DRIFT,
  isAudioMuted,
  outputLag,
  playLog,
  playWarm,
  releaseMedia,
  setAudioMuted,
  type Player,
  type Sound,
} from "../playback";

/* Seconds before the line's start and end at which the sound turns on, is muted or stops: a timer may wake a few
   milliseconds before the sound's clock gets there. */
const EARLY = 0.01;
/* About one frame of the copy, in seconds. */
const FRAME = 0.04;

interface EpisodePlayerProps {
  clip: Clip;
  /* Live preview boundaries when trimming; defaults to clip.start / clip.end. */
  range?: { start: number; end: number };
  hasVideo: boolean;
  sound: Sound;
  context: number;
  /* Seconds of picture before and after the line, with the vocals muted there (see Summary.picture_pad). */
  pad: number;
  speed: number;
  playerRef: RefObject<Player | null>;
  /* The line has played to its end. */
  onEnded: () => void;
  /* The line is ready and starts playing. */
  onReady: () => void;
  onFail: () => void;
  onPlaying: (playing: boolean) => void;
}

/* ───────────── Episode player ─────────────
   Plays lines from the episode's whole copy, as a video player does: the files stay loaded while you move from
   line to line in the same episode, and each line is a jump to its start, which is instant since the copy has a
   keyframe every second. The picture and the chosen sound (vocals or the original sound) are two players with
   two clocks, so a line starts only once both have reached its start and can play; then the sound starts and
   the picture follows. The sound leads: it is never moved while playing, since a jump in the sound is heard as a click. The
   muted picture follows it: it pauses while the sound waits for data, and is moved to the sound when they get
   more than DRIFT apart. With no video, the vocals play alone. Each line stops at its end, as a cut would. */
export function EpisodePlayer({
  clip,
  range,
  hasVideo,
  sound,
  context,
  pad,
  speed,
  playerRef,
  onEnded,
  onReady,
  onFail,
  onPlaying,
}: EpisodePlayerProps) {
  const video = useRef<HTMLVideoElement | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const track = hasVideo ? sound : "vocals";
  const activeStart = range ? range.start : clip.start;
  const activeEnd = range ? range.end : clip.end;
  const customRange =
    !!range && (Math.abs(range.start - clip.start) > 1e-4 || Math.abs(range.end - clip.end) > 1e-4);
  /* As the cuts do: the line itself, with the extra context when there is some, and `pad` more picture at each
     end. The vocals are heard only within the line; the original sound plays all of it. */
  const heardFrom = Math.max(0, activeStart - context);
  const heardTo = activeEnd + context;
  const extra = hasVideo ? pad : 0;
  const from = Math.max(0, heardFrom - extra);
  const to = heardTo + extra;
  const muteOutside = extra > 0 && track === "vocals";
  /* The picture stays hidden until it has been moved to the line, so the frame it was on, from another line or
     the episode's start, is not shown under the spinner as if it were this line. A drift correction, a replay of
     the same line or another sound keeps it shown. */
  const place = `${clip.id}-${clip.start}-${clip.end}-${context}-${pad}`;
  const [placedAt, setPlacedAt] = useState<string | null>(null);
  /* When the user clicks outside the clip's own cut on the waveform, temporarily switch to the whole-episode
     vocals copy so scrubbing/preview works anywhere in the waveform window. */
  const [forceWhole, setForceWhole] = useState<string | null>(null);
  /* Replaying a short WAV cut at a non-1x speed in Chromium can leave WSOLA's overlap buffer in a
     corrupted state (crackling or swallowing the opening syllables) when the same <audio> element
     is rewound to 0. Bumping this key remounts a clean <audio> element from cache on replay. */
  const [replayCount, setReplayCount] = useState(0);
  /* The vocals come from the line's own cut, which the server makes in a few hundredths of a second: it holds
     exactly the line (with any extra context), so nothing before or after it is heard, however late the speakers
     are, and it ends by itself. The picture still comes from the copy and follows it. With the padded picture,
     a live draft trim range, or an outside-clip waveform seek, the vocals come from the episode's whole copy so
     scrubbing and preview are instant. `shift` is the episode time of the sound's start. */
  const ownCut = track === "vocals" && extra === 0 && !customRange && forceWhole !== place;
  const shift = ownCut ? heardFrom : 0;
  const cutVersion = `${clip.start}-${clip.end}`;
  const soundKey = ownCut
    ? `${clip.id}-${context}-${cutVersion}-${replayCount}`
    : `${clip.episode}-${track}`;
  /* What the event handlers below read: the line now, and whether both players should start once there. */
  const now = useRef({
    clipId: clip.id,
    place,
    placedAt,
    from,
    to,
    heardFrom,
    heardTo,
    muteOutside,
    ownCut,
    shift,
    speed,
    onEnded,
    onReady,
    onPlaying,
  });
  const startWhenThere = useRef(false);
  const pendingSeek = useRef<{ time: number; play: boolean } | null>(null);
  const recentSeek = useRef<{ clipId: string; time: number; play: boolean; at: number } | null>(
    null,
  );
  /* When the user explicitly seeks outside [from, to] on the waveform, allow auditioning unmuted
     before `from` or past `to` up to `stopBound` (the displayed waveform edge) until the next
     clip change or replay. */
  const freeSeek = useRef(false);
  const stopBound = useRef<number | null>(null);
  const endedAt = useRef<number | null>(null);
  /* The players already sent to the line's start; a player made anew (another sound) is sent again. */
  const moved = useRef(new WeakSet<HTMLMediaElement>());
  const picture = () => (hasVideo ? video.current : null);
  /* Episode timestamp currently played by `a`, removing the leading silence preroll on per-line
     WAV cuts so the playhead and video stay aligned with `[clip.start, clip.end]`. */
  const audioEpisodeTime = (a: HTMLMediaElement) =>
    now.current.ownCut
      ? now.current.shift + Math.max(0, a.currentTime - AUDIO_PREROLL)
      : a.currentTime + now.current.shift;
  /* Target `currentTime` inside `a` for an episode timestamp. Starting at the clip's beginning
     targets 0 so Firefox primes SoundTouch/WASAPI on the silence preroll. */
  const audioTargetTime = (episodeTime: number) => {
    if (!now.current.ownCut) return Math.max(0, episodeTime);
    const rel = episodeTime - now.current.shift;
    return rel <= 0.005 ? 0 : rel + AUDIO_PREROLL;
  };
  /* The moment of sound going to the speakers now: ahead of the time heard by the output's lag (see outputLag),
     so stopping and muting by it take effect when the line's end is heard, not that lag later. */
  const sent = (a: HTMLMediaElement) => audioEpisodeTime(a) + outputLag() * a.playbackRate;
  /* Whether the sound at this time is heard: always, unless the vocals are muted outside the line. */
  const heard = (t: number) => {
    if (freeSeek.current) return true;
    const n = now.current;
    return !n.muteOutside || (t >= n.heardFrom - EARLY && t < n.heardTo - EARLY);
  };
  /* Show the picture once the frame on screen, at episode time `t`, is inside the line. The frame shown at the
     line's start begins up to a frame earlier, but no more: the one before it belongs to what came before. */
  const reveal = (t: number) => {
    const n = now.current;
    if (n.placedAt !== n.place && t > n.from - 1.25 * FRAME && t <= n.to) setPlacedAt(n.place);
  };

  /* Move both players to the line's start if they are not there yet, and start the sound once both can play; the
     picture starts when the sound does (follow, below). If the browser does not let the sound play, as Chrome
     does on a page just loaded that has not been clicked, the picture stays still too. Called again by each
     player's events until it starts. Before a file's length is known it cannot be moved, so each player is moved
     as soon as its own length is known: a new episode's picture used to wait for the sound and showed the
     episode's first frame for about a second. */
  const tryStart = () => {
    if (!startWhenThere.current) return;
    const a = audio.current;
    const v = picture();
    const players = v ? [a, v] : [a];
    let there = true;
    for (const m of players) {
      if (!m || m.readyState < HTMLMediaElement.HAVE_METADATA) {
        there = false;
        continue;
      }
      if (!moved.current.has(m)) {
        moved.current.add(m);
        const startAt = pendingSeek.current?.time ?? now.current.from;
        const target = m === a ? audioTargetTime(startAt) : Math.max(0, startAt);
        if (Math.abs(m.currentTime - target) > 0.005 || m.ended) {
          /* Reset playback rate to 1 before seeking audio so Chromium flushes WSOLA cleanly. */
          if (m === a && m.playbackRate !== 1) m.playbackRate = 1;
          m.currentTime = target;
        }
      }
      /* Wait until the buffer is full (HAVE_ENOUGH_DATA) for per-line WAV cuts or non-1x speeds so
         Chromium's WSOLA and Firefox's SoundTouch do not crackle or swallow opening syllables. */
      const need =
        m === a && (now.current.ownCut || now.current.speed !== 1)
          ? HTMLMediaElement.HAVE_ENOUGH_DATA
          : HTMLMediaElement.HAVE_FUTURE_DATA;
      if (m.seeking || m.readyState < need) there = false;
    }
    if (!there || !a) return;
    const wantPlay = pendingSeek.current ? pendingSeek.current.play : true;
    startWhenThere.current = false;
    pendingSeek.current = null;
    if (a.playbackRate !== now.current.speed) {
      a.defaultPlaybackRate = now.current.speed;
      a.playbackRate = now.current.speed;
    }
    setAudioMuted(a, !heard(audioEpisodeTime(a)));
    playLog(isAudioMuted(a) ? "start, muted," : "start", audioEpisodeTime(a), now.current.from);
    now.current.onReady();
    if (wantPlay) {
      playWarm(a);
    } else {
      setPlacedAt(now.current.place);
    }
  };

  const jump = () => {
    endedAt.current = null;
    freeSeek.current = false;
    stopBound.current = null;
    pendingSeek.current = null;
    recentSeek.current = null;
    setForceWhole(null);
    const a = audio.current;
    a?.pause();
    picture()?.pause();
    startWhenThere.current = true;
    moved.current = new WeakSet();
    if (now.current.ownCut && a && (a.currentTime > 0 || a.ended)) {
      setReplayCount((n) => n + 1);
      return;
    }
    tryStart();
  };

  useEffect(() => {
    now.current = {
      clipId: clip.id,
      place,
      placedAt,
      from,
      to,
      heardFrom,
      heardTo,
      muteOutside,
      ownCut,
      shift,
      speed,
      onEnded,
      onReady,
      onPlaying,
    };
  });

  /* A new line, saved trim, more context or another sound: go to the line's start and play it. */
  useEffect(() => {
    /* A picture already inside the new line stays shown; see `placedAt`. */
    const v = picture();
    if (v && !v.seeking && v.currentTime >= from && v.currentTime <= to) setPlacedAt(place);
    jump();
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- only when the line itself changes
  }, [clip.id, clip.start, clip.end, context, track, pad]);

  /* If <audio> just remounted right after a seek (e.g. the first trim nudge switched ownCut to false)
     or after a replay remount, carry that start onto the newly mounted audio element cleanly. */
  useEffect(() => {
    const recent = recentSeek.current;
    if (recent && recent.clipId === clip.id && performance.now() - recent.at <= 150) {
      recentSeek.current = null;
      pendingSeek.current = { time: recent.time, play: recent.play };
      startWhenThere.current = true;
      moved.current = new WeakSet();
      tryStart();
      return;
    }
    if (startWhenThere.current) tryStart();
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- only on audio element swap
  }, [soundKey]);

  /* Another episode or sound makes new players, which start at normal speed; so does each line's own cut. A sound
     slower than the picture makes the picture run ahead and be pulled back again and again. */
  useEffect(() => {
    for (const el of [video.current, audio.current]) {
      if (el) {
        el.defaultPlaybackRate = speed;
        el.playbackRate = speed;
      }
    }
  }, [speed, soundKey, clip.episode]);

  useEffect(() => {
    playerRef.current = {
      replay: jump,
      pause: () => audio.current?.pause(),
      frame: () => (hasVideo ? video.current : null),
      time: () => {
        const a = audio.current;
        if (!a || a.readyState < HTMLMediaElement.HAVE_METADATA) return null;
        if (a.paused && endedAt.current !== null) return endedAt.current;
        if (a.ended && now.current.ownCut) return now.current.to;
        return audioEpisodeTime(a);
      },
      seek: (episodeTime: number, play = false, stopAt?: number) => {
        const a = audio.current;
        const v = picture();
        const n = now.current;
        const target = Math.max(0, episodeTime);
        endedAt.current = null;
        startWhenThere.current = false;
        freeSeek.current = target < n.heardFrom - 1e-3 || target > n.to - EARLY;
        stopBound.current =
          stopAt !== undefined
            ? Math.max(stopAt, target + 0.05)
            : target > n.to - EARLY
              ? target + 2.0
              : null;
        /* Seeking outside the clip's own cut needs the whole-episode vocal track. */
        if (n.ownCut && (target < n.heardFrom - 1e-3 || target > n.heardTo + 1e-3)) {
          pendingSeek.current = { time: target, play };
          recentSeek.current = null;
          startWhenThere.current = true;
          moved.current = new WeakSet();
          setForceWhole(n.place);
          return;
        }
        recentSeek.current = { clipId: n.clipId, time: target, play, at: performance.now() };
        if (v && v.readyState >= HTMLMediaElement.HAVE_METADATA) {
          v.pause();
          v.currentTime = target;
          setPlacedAt(n.place);
        }
        if (a && a.readyState >= HTMLMediaElement.HAVE_METADATA) {
          a.pause();
          const rel = audioTargetTime(target);
          if (a.playbackRate !== 1) a.playbackRate = 1;
          a.currentTime = Number.isFinite(a.duration)
            ? Math.min(rel, Math.max(0, a.duration - 0.01))
            : rel;
          if (play) {
            if (a.seeking) {
              /* Wait for Firefox/Chromium to finish seeking before starting playback so
                 SoundTouch/WSOLA does not pop or drop opening samples mid-seek. */
              pendingSeek.current = { time: target, play: true };
              startWhenThere.current = true;
              moved.current = new WeakSet([a, ...(v ? [v] : [])]);
            } else {
              if (a.playbackRate !== n.speed) {
                a.defaultPlaybackRate = n.speed;
                a.playbackRate = n.speed;
              }
              setAudioMuted(a, !heard(target));
              playWarm(a);
            }
          } else if (a.playbackRate !== n.speed) {
            a.defaultPlaybackRate = n.speed;
            a.playbackRate = n.speed;
          }
        } else {
          pendingSeek.current = { time: target, play };
          startWhenThere.current = true;
          moved.current = new WeakSet();
          tryStart();
        }
      },
    };
    return () => {
      playerRef.current = null;
    };
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- jump only reads refs
  }, [playerRef, hasVideo]);

  /* While playing: stop at the line's end, mute the vocals outside the line, and bring the picture back to the
     sound when it drifts. Checked on every frame drawn; at each of those moments, by a timer (see `plan`); and on
     the sound's own time updates, which keep coming when the page is in the background and neither frames nor
     timers run on time. */
  const check = () => {
    const a = audio.current;
    if (!a || a.paused) return;
    const n = now.current;
    const t = sent(a);
    /* The line's own cut ends by itself, exactly at the line's end. */
    const stopLimit = stopBound.current ?? n.to;
    if (!n.ownCut && t >= stopLimit - EARLY) {
      endedAt.current = stopLimit;
      a.pause();
      playLog(`stop, heard now ${a.currentTime.toFixed(3)}, sent`, t, stopLimit);
      n.onEnded();
      return;
    }
    const muted = !heard(t);
    if (isAudioMuted(a) !== muted) {
      setAudioMuted(a, muted);
      playLog(muted ? "muted" : "sound on", t, muted ? n.heardTo : n.heardFrom);
    }
    const v = picture();
    const at = audioEpisodeTime(a);
    if (v && !v.seeking && Math.abs(v.currentTime - at) > DRIFT) v.currentTime = at;
    /* Playing frames are drawn as they come; this also covers a jump whose frame was never reported drawn. */
    if (v && !v.seeking && !v.paused) reveal(v.currentTime);
  };
  const checkNow = useRef(check);
  useEffect(() => {
    checkNow.current = check;
  });
  /* A frame comes only every 16 ms or so, and a time update every quarter second, so a timer is set for the next
     moment the sound turns on, is muted or stops. Set again whenever the sound starts, moves or changes speed,
     and by the timer itself: the sound's clock can start late or run behind the timer (once a mute came 0.29
     seconds late), so a timer that wakes too early waits again for what is left. */
  const timer = useRef(0);
  const plan = () => {
    clearTimeout(timer.current);
    const a = audio.current;
    if (!a || a.paused) return;
    const n = now.current;
    if (n.ownCut) return;
    const t = sent(a);
    const stopLimit = stopBound.current ?? n.to;
    const moments =
      n.muteOutside && !freeSeek.current ? [n.heardFrom, n.heardTo, stopLimit] : [stopLimit];
    const next = moments.find((m) => m - EARLY > t);
    if (next === undefined) return;
    const wait = ((next - EARLY - t) / a.playbackRate) * 1000;
    if (wait > 0)
      timer.current = window.setTimeout(() => {
        checkNow.current();
        plan();
      }, wait);
  };
  const rafId = useRef(0);
  const stopWatch = () => {
    if (rafId.current) {
      cancelAnimationFrame(rafId.current);
      rafId.current = 0;
    }
  };
  const startWatch = () => {
    stopWatch();
    const watch = () => {
      checkNow.current();
      if (audio.current && !audio.current.paused && !audio.current.ended) {
        rafId.current = requestAnimationFrame(watch);
      } else {
        rafId.current = 0;
      }
    };
    rafId.current = requestAnimationFrame(watch);
  };
  useEffect(
    () => () => {
      clearTimeout(timer.current);
      stopWatch();
    },
    [],
  );

  /* Close the previous episode's video or audio connection as soon as the element is swapped out
     or unmounted, so switching across many episodes does not exhaust the browser's connection pool. */
  useEffect(() => {
    const el = video.current;
    return () => releaseMedia(el);
  }, [clip.episode, hasVideo]);

  useEffect(() => {
    const el = audio.current;
    return () => releaseMedia(el);
  }, [soundKey]);

  /* The picture follows the sound's play and pause. While the sound waits for data it holds still. When it stops
     past the line's end, it is moved back to the end: by then it may show the next line's picture. */
  const follow = () => {
    const a = audio.current;
    const v = picture();
    if (!a || !v || startWhenThere.current) return;
    if (a.paused) {
      v.pause();
      const stopLimit = stopBound.current ?? now.current.to;
      if (!v.seeking && v.currentTime > stopLimit) v.currentTime = stopLimit - FRAME;
    } else v.play().catch(() => {});
  };
  const audioLoading = {
    onLoadedMetadata: tryStart,
    onSeeked: tryStart,
    onCanPlay: tryStart,
    onCanPlayThrough: tryStart,
    onError: (e: SyntheticEvent<HTMLAudioElement>) => {
      if (!e.currentTarget.getAttribute("src")) return;
      if (now.current.ownCut) {
        if (e.currentTarget === audio.current) setForceWhole(now.current.place);
        return;
      }
      onFail();
    },
  };
  const videoLoading = {
    onLoadedMetadata: tryStart,
    onSeeked: tryStart,
    onCanPlay: tryStart,
    onError: (e: SyntheticEvent<HTMLVideoElement>) => {
      if (!e.currentTarget.getAttribute("src")) return;
      onFail();
    },
  };
  /* Clicking the picture pauses or plays; after the line's end, or away from it, it plays the line again. */
  const toggle = () => {
    const a = audio.current;
    if (!a) return;
    const at = audioEpisodeTime(a);
    if (!a.paused) a.pause();
    else if (a.ended || at >= to - 0.05 || at < from - 0.5) jump();
    else playWarm(a);
  };
  const sounds = (
    <audio
      ref={audio}
      key={soundKey}
      src={
        ownCut ? media("audio", clip.id, context, 0, cutVersion) : episodeMedia(clip.episode, track)
      }
      preload="auto"
      {...audioLoading}
      onTimeUpdate={check}
      onPlay={() => {
        endedAt.current = null;
        follow();
        plan();
        startWatch();
        now.current.onPlaying(true);
      }}
      onPause={() => {
        stopWatch();
        follow();
        plan();
        now.current.onPlaying(false);
      }}
      onSeeked={() => {
        plan();
        tryStart();
        check();
      }}
      onRateChange={plan}
      /* The line's own cut ends here. So may the copy, when the last line of an episode reaches past the file's
         end (with more context, or the padded picture): that is the line's end too. */
      onEnded={() => {
        stopWatch();
        if (now.current.ownCut) endedAt.current = now.current.to;
        playLog("file end", (audio.current?.currentTime ?? 0) + now.current.shift, now.current.to);
        now.current.onEnded();
      }}
      onWaiting={() => picture()?.pause()}
      onPlaying={() => {
        follow();
        plan();
        startWatch();
      }}
    ></audio>
  );
  return hasVideo ? (
    <>
      <video
        ref={video}
        key={clip.episode}
        className={cn(
          "block size-full cursor-pointer object-contain",
          placedAt !== place && "invisible",
        )}
        src={episodeMedia(clip.episode, "video")}
        preload="auto"
        playsInline
        muted
        onClick={toggle}
        {...videoLoading}
        onSeeked={(e) => {
          /* A seek to the line before can end after this line was picked: only a picture inside the line counts.
             The new frame is drawn a moment after the seek ends, and until then the old one is still on screen,
             so the picture is shown when the browser reports the frame drawn, by the time of that frame. */
          const v = e.currentTarget;
          if (typeof v.requestVideoFrameCallback === "function")
            v.requestVideoFrameCallback((_, frame) => reveal(frame.mediaTime));
          else reveal(v.currentTime);
          /* Chrome reports no frame for the first seek after the file loads, and on a page just loaded the sound
             may not start until the page is clicked, so nothing plays either: the picture stayed black. By now the
             new frame is drawn anyway. */
          window.setTimeout(() => {
            if (!v.seeking && v.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA)
              reveal(v.currentTime);
          }, 250);
          tryStart();
        }}
      ></video>
      {sounds}
    </>
  ) : (
    sounds
  );
}
