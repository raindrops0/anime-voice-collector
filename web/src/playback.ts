/* Playback speeds to choose from. The choice is kept on this machine. */
export const SPEEDS = [1, 1.25, 1.5, 2];

/* More context: none, 5 more seconds on each side, 15. L steps through them. Matches CONTEXT_SECONDS on the
   server. */
export const CONTEXTS = [0, 5, 15];

/* What plays with the picture: the separated vocals, or the picture's own sound. */
export type Sound = "vocals" | "original";

/* What the rest of the page may do with the stage's player, whether it plays one cut per line or the whole
   episode's copy. */
export interface Player {
  /* Play the line again from its start. */
  replay: () => void;
  pause: () => void;
  /* The picture, to crop an avatar from; null when the episode has no video. */
  frame: () => HTMLVideoElement | null;
  /* Current playback position in episode seconds, or null if not ready. */
  time: () => number | null;
  /* Seek video and audio to an episode timestamp; optionally start playing in sync up to `stopAt`. */
  seek: (episodeTime: number, play?: boolean, stopAt?: number) => void;
}

/* How far the picture may drift from the sound before it is moved to the sound. At double speed the sound's
   reported time trails the picture by about 0.2 seconds, so the bar sits above that. */
export const DRIFT = 0.3;

/* Leading silence (seconds) prepended by the server to per-line preview WAV cuts (`AUDIO_PREROLL`
   in `src/avoc/video.py`) so Firefox's WASAPI startup and SoundTouch priming window consume silence
   instead of clipping or popping the opening syllables. */
export const AUDIO_PREROLL = 0.08;

/* Persistent warm Web Audio context and MediaElementAudioSourceNode routing.
   Keeping one running AudioContext outputting digital silence while the page is active prevents
   Windows WASAPI / audio drivers and Firefox's cubeb backend from tearing down and cold-starting
   the OS audio endpoint on every short clip — which otherwise swallows the opening 100–300 ms of
   audio. Routing <audio> elements through this shared context also avoids per-element cubeb_stream
   creation in Firefox, and gives live output latency for `outputLag()` without opening a second
   AudioContext. */
let audioCtx: AudioContext | null = null;
let hasUserGesture = false;
const wired = new WeakMap<
  HTMLMediaElement,
  { source: MediaElementAudioSourceNode; gain: GainNode; muted: boolean }
>();

function ensureContext(): AudioContext | null {
  if (typeof AudioContext === "undefined") return null;
  if (!audioCtx) {
    try {
      const ctx = new AudioContext();
      /* Continuous zero-amplitude keep-alive so the OS audio endpoint never enters sleep while
         the user is labeling. */
      const keepAlive = ctx.createConstantSource();
      keepAlive.offset.value = 0;
      const silent = ctx.createGain();
      silent.gain.value = 0;
      keepAlive.connect(silent);
      silent.connect(ctx.destination);
      keepAlive.start();
      audioCtx = ctx;
    } catch {
      return null;
    }
  }
  return audioCtx;
}

export function warmAudio() {
  hasUserGesture = true;
  const ctx = ensureContext();
  if (ctx && ctx.state === "suspended") {
    void ctx.resume().catch(() => {});
  }
}

/* How long after the browser plays a moment of sound it comes out of the speakers: about 0.07 seconds on a
   desktop, more over Bluetooth. A player's time is the moment heard now, so by then this much more has already
   gone to the speakers, and pausing does not take it back: stopping at a line's end played the start of the next
   person's voice. So the episode player stops and mutes this much early. */
export function outputLag(): number {
  if (!audioCtx || audioCtx.state !== "running") return 0;
  const seconds = (audioCtx.baseLatency || 0) + (audioCtx.outputLatency || 0);
  return seconds > 0 ? Math.min(seconds, 0.3) : 0;
}

export function attachWarmAudio(el: HTMLMediaElement | null) {
  if (!el || !hasUserGesture || wired.has(el)) return;
  const ctx = ensureContext();
  if (!ctx) return;
  try {
    const source = ctx.createMediaElementSource(el);
    const gain = ctx.createGain();
    const muted = el.muted;
    gain.gain.value = muted ? 0 : 1;
    /* Keep the element itself unmuted once routed through GainNode so Firefox/Chrome never
       starve or suspend the MediaElementAudioSourceNode pull stream while muted. */
    el.muted = false;
    source.connect(gain);
    gain.connect(ctx.destination);
    wired.set(el, { source, gain, muted });
  } catch {
    /* Fall back to direct HTMLMediaElement output if Web Audio routing fails. */
  }
}

export function isAudioMuted(el: HTMLMediaElement): boolean {
  const node = wired.get(el);
  return node ? node.muted : el.muted;
}

export function setAudioMuted(el: HTMLMediaElement, muted: boolean) {
  const node = wired.get(el);
  if (node && audioCtx) {
    node.muted = muted;
    node.gain.gain.setValueAtTime(muted ? 0 : 1, audioCtx.currentTime);
    el.muted = false;
  } else {
    el.muted = muted;
  }
}

export function playWarm(el: HTMLMediaElement) {
  attachWarmAudio(el);
  const ctx = audioCtx;
  if (ctx && wired.has(el) && ctx.state === "suspended") {
    ctx
      .resume()
      .then(() => {
        if (el.isConnected) el.play().catch(() => {});
      })
      .catch(() => {
        if (el.isConnected) el.play().catch(() => {});
      });
    return;
  }
  el.play().catch(() => {});
}

if (typeof window !== "undefined") {
  window.addEventListener("pointerdown", warmAudio, { capture: true });
  window.addEventListener("keydown", warmAudio, { capture: true });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && hasUserGesture && audioCtx?.state === "suspended") {
      void audioCtx.resume().catch(() => {});
    }
  });
}

/* When the sound starts, is muted and stops, written to the browser's console with the time it aimed for, to
   compare the two ways of playing (PICTURE_PAD in the server's video.py). Turned on in the console with
   localStorage.setItem("avoc-debug-playback", "1"), then a reload; off with removeItem. */
const debugging = (() => {
  try {
    return localStorage.getItem("avoc-debug-playback") === "1";
  } catch {
    return false;
  }
})();
export function playLog(what: string, at: number, aim?: number) {
  if (!debugging) return;
  const off =
    aim === undefined ? "" : ` (aimed ${aim.toFixed(3)}, off by ${(at - aim).toFixed(3)})`;
  console.log(`[playback] ${what} at ${at.toFixed(3)}${off}`);
}

/* Drop a detached video or audio element's open connection right away. Without clearing `src` and
   calling `load()`, Chrome can keep range-request connections open for removed elements after
   switching episodes, until all six per-host connections are taken and later requests stall. */
export function releaseMedia(el: HTMLMediaElement | null) {
  if (!el) return;
  const node = wired.get(el);
  if (node) {
    try {
      node.source.disconnect();
      node.gain.disconnect();
    } catch {
      /* Ignore already-disconnected nodes. */
    }
    wired.delete(el);
  }
  el.pause();
  el.removeAttribute("src");
  el.load();
}
