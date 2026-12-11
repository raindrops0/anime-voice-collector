"""Tighten each clip to the voice around its subtitle line.

Subtitles often come on before the speech starts and stay after it ends, while speech-to-text
subtitles can also clip a word mid-utterance or pull in the opening syllable of the next speaker.

**Only the loudness of the separated vocals is used, no model, and no clip is dropped or split.**
The subtitle line decides that there is a clip; loudness moves its ends inward to drop leading
and trailing silence, trims short boundary bleed that is physically continuous with an adjacent
line, and allows a bounded outward snap (up to `MAX_EXPAND` seconds, never crossing a neighbor)
when strong speech is cut off right at a boundary.
"""

from __future__ import annotations

from typing import Any

FRAME = 0.01
"""Loudness is measured over frames of this many seconds."""

BELOW_PEAK = 30.0
"""A frame has voice when it is within this many decibels of the loud part of the clip (its 95th
percentile frame). 30 dB below is a thousandth of the energy."""

FLOOR = -50.0
"""A frame quieter than this, in dBFS (decibels relative to the loudest possible sound), never has
voice, however quiet the clip."""

KEEP_BEFORE = 0.15
"""Seconds kept before the first frame with voice: a soft first sound, such as a breath or an "s",
can be quieter than the bar."""

KEEP_AFTER = 0.2
"""Seconds kept after the last frame with voice, for a fading last sound."""

BURST = 0.1
BURST_BELOW = 10.0
"""A run of frames with voice at either end, shorter than `BURST` seconds and more than
`BURST_BELOW` decibels quieter than the loud part of the clip, and further from the next run than
`KEEP_BEFORE` (or `KEEP_AFTER`), is a click or a breath, not the line: it does not hold that end."""

MAX_EXPAND = 0.35
"""At most this many seconds may be added outside a subtitle boundary when speech is cut off
mid-utterance right at the edge."""

EXPAND_BELOW_PEAK = 18.0
"""Outward expansion triggers only when the edge itself carries strong voice (within this many
decibels of the 95th percentile frame), avoiding expansion on faint reverb tails."""

EXPAND_PAD = 0.08
"""Extra margin kept past the detected onset or offset when expanding outward."""

BLEED_ADJACENT = 0.25
"""A neighboring subtitle line must be within this many seconds for boundary-bleed trimming."""

BLEED_GAP = 0.08
"""Minimum silence valley inside the clip separating a bleed run from the main dialogue."""

BLEED_MAX = 0.35
"""Maximum duration of a leading or trailing run that can be dropped as neighbor bleed."""

SHORT_BLEED_MAX = 0.10
SHORT_BLEED_GAP = 0.02
"""A very short edge run (a clipped syllable at most `SHORT_BLEED_MAX` seconds) only needs a
`SHORT_BLEED_GAP` silence valley when it continues directly into an adjacent line."""

BLEED_CONT = 0.10
"""Window outside the boundary checked to confirm the bleed run continues into the neighbor."""


def frame_levels(audio: Any, sample_rate: int) -> Any:
    """Loudness in dBFS for every `FRAME`-second block of a mono audio array."""
    import numpy as np

    hop = max(1, int(FRAME * sample_rate))
    frames = len(audio) // hop
    if frames <= 0:
        return np.empty(0, dtype=np.float64)
    energy = (audio[: frames * hop].reshape(frames, hop).astype(np.float64) ** 2).mean(axis=1)
    return 10.0 * np.log10(energy + 1e-18)


def _frame_levels(
    audio: Any, sample_rate: int, start: float, end: float, levels: Any = None
) -> Any:
    import numpy as np

    hop = max(1, int(FRAME * sample_rate))
    if levels is not None:
        f0 = max(0, int(start * sample_rate) // hop)
        f1 = min(len(levels), int(end * sample_rate) // hop)
        return levels[f0:f1] if f1 > f0 else np.empty(0, dtype=np.float64)
    i0 = max(0, int(start * sample_rate))
    i1 = min(len(audio), int(end * sample_rate))
    chunk = audio[i0:i1]
    frames = len(chunk) // hop
    if frames <= 0:
        return np.empty(0, dtype=np.float64)
    energy = (chunk[: frames * hop].reshape(frames, hop).astype(np.float64) ** 2).mean(axis=1)
    return 10.0 * np.log10(energy + 1e-18)


def voice_span(
    audio: Any,
    sample_rate: int,
    start: float,
    end: float,
    *,
    prev_end: float | None = None,
    next_start: float | None = None,
    levels: Any = None,
    speech_probs: Any = None,
) -> tuple[float, float]:
    """The part of `start`..`end` that has voice, with `KEEP_BEFORE` and `KEEP_AFTER` around it.

    When `prev_end` or `next_start` is provided, short edge runs separated by a silence valley and
    physically continuous with the adjacent line are trimmed as neighbor bleed, and boundaries
    cutting through strong speech may snap outward up to `MAX_EXPAND` seconds without crossing
    the neighbor. When `speech_probs` (10 ms frame-aligned VAD probabilities in [0, 1]) is given,
    low-energy speech frames are preserved and loud non-speech SFX bursts do not trigger outward
    expansion. Unchanged when no frame has voice or the clip is too short to measure.
    `audio` is the mono vocal track.
    """
    import numpy as np

    duration = len(audio) / sample_rate
    hop = max(1, int(FRAME * sample_rate))
    level = _frame_levels(audio, sample_rate, start, end, levels)
    frames = len(level)
    if frames < 10:
        return start, end
    probs = None
    if speech_probs is not None:
        f0 = max(0, int(start * sample_rate) // hop)
        f1 = min(len(speech_probs), f0 + frames)
        if f1 - f0 == frames:
            probs = speech_probs[f0:f1]
    loud = float(np.percentile(level, 95))
    bar = max(loud - BELOW_PEAK, FLOOR)
    voiced = level > bar
    if probs is not None:
        # Rescue quiet unvoiced speech (e.g. soft fricatives) while filtering loud non-speech SFX.
        voiced = (voiced & (probs >= 0.15)) | ((level > FLOOR) & (probs >= 0.45))
    if not voiced.any():
        return start, end
    edges = np.flatnonzero(np.diff(np.concatenate([[False], voiced, [False]]).astype(np.int8)))
    runs = list(zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True))

    def burst(run: tuple[int, int], gap: int, keep: float) -> bool:
        low, high = run
        return (
            (high - low) * FRAME < BURST
            and float(level[low:high].max()) < loud - BURST_BELOW
            and gap * FRAME > keep
        )

    while len(runs) > 1 and burst(runs[0], runs[1][0] - runs[0][1], KEEP_BEFORE):
        runs.pop(0)
    while len(runs) > 1 and burst(runs[-1], runs[-1][0] - runs[-2][1], KEEP_AFTER):
        runs.pop()

    # Drop short leading/trailing bleed that continues seamlessly into an adjacent subtitle line.
    def is_bleed_shape(run_dur: float, gap_dur: float) -> bool:
        return (run_dur <= BLEED_MAX and gap_dur >= BLEED_GAP) or (
            run_dur <= SHORT_BLEED_MAX and gap_dur >= SHORT_BLEED_GAP
        )

    bleed_floor: float | None = None
    if (
        len(runs) > 1
        and prev_end is not None
        and -0.05 <= start - prev_end <= BLEED_ADJACENT
        and runs[0][0] <= 2
        and is_bleed_shape((runs[0][1] - runs[0][0]) * FRAME, (runs[1][0] - runs[0][1]) * FRAME)
    ):
        before_lvl = _frame_levels(audio, sample_rate, max(0.0, start - BLEED_CONT), start, levels)
        if len(before_lvl) >= 3 and float((before_lvl > bar).mean()) >= 0.6:
            dropped = runs.pop(0)
            bleed_floor = start + dropped[1] * hop / sample_rate

    bleed_ceil: float | None = None
    if (
        len(runs) > 1
        and next_start is not None
        and -0.05 <= next_start - end <= BLEED_ADJACENT
        and runs[-1][1] >= frames - 2
        and is_bleed_shape((runs[-1][1] - runs[-1][0]) * FRAME, (runs[-1][0] - runs[-2][1]) * FRAME)
    ):
        after_lvl = _frame_levels(audio, sample_rate, end, min(duration, end + BLEED_CONT), levels)
        if len(after_lvl) >= 3 and float((after_lvl > bar).mean()) >= 0.6:
            dropped = runs.pop()
            bleed_ceil = start + dropped[0] * hop / sample_rate

    first = start + runs[0][0] * hop / sample_rate
    last = start + runs[-1][1] * hop / sample_rate
    out_start = max(start, first - KEEP_BEFORE)
    if bleed_floor is not None:
        # Leave half the silence valley as a buffer so decay from the dropped bleed stays out.
        out_start = max(out_start, 0.5 * (bleed_floor + first))
    out_end = min(end, last + KEEP_AFTER)
    if bleed_ceil is not None:
        out_end = min(out_end, 0.5 * (last + bleed_ceil))

    # Bounded outward snap when strong speech is cut off right at a boundary and reaches a real
    # silence onset/offset within MAX_EXPAND (ignoring continuous background noise or tones).
    expand_bar = max(loud - EXPAND_BELOW_PEAK, FLOOR)
    left_is_speech = probs is None or (float(probs[0]) >= 0.30 and float(probs[1]) >= 0.30)
    if (
        runs[0][0] == 0
        and frames >= 2
        and level[0] > expand_bar
        and level[1] > expand_bar
        and left_is_speech
    ):
        full_min = max(0.0, start - MAX_EXPAND)
        min_start = full_min
        if prev_end is not None:
            min_start = max(min_start, prev_end) if prev_end <= start else start
        if min_start < start - FRAME:
            ext = _frame_levels(audio, sample_rate, full_min, start, levels)
            k = len(ext)
            while k > 0 and ext[k - 1] > bar:
                k -= 1
            if 0 < k < len(ext):
                onset = full_min + k * hop / sample_rate
                out_start = max(min_start, onset - EXPAND_PAD)

    right_is_speech = probs is None or (float(probs[-1]) >= 0.30 and float(probs[-2]) >= 0.30)
    if (
        runs[-1][1] == frames
        and frames >= 2
        and level[-1] > expand_bar
        and level[-2] > expand_bar
        and right_is_speech
    ):
        full_max = min(duration, end + MAX_EXPAND)
        max_end = full_max
        if next_start is not None:
            max_end = min(max_end, next_start) if next_start >= end else end
        if max_end > end + FRAME:
            ext = _frame_levels(audio, sample_rate, end, full_max, levels)
            k = 0
            while k < len(ext) and ext[k] > bar:
                k += 1
            if 0 < k < len(ext):
                offset_t = end + k * hop / sample_rate
                out_end = min(max_end, offset_t + EXPAND_PAD)

    return out_start, out_end


def _spectral_change_cut(
    audio: Any,
    sample_rate: int,
    lo_t: float,
    hi_t: float,
    prior: float,
) -> float | None:
    """Find the strongest speaker-timbre jump in `[lo_t, hi_t]` via sliding-window log-spectrum.

    Used only when a multi-speaker subtitle span has no silence valley deeper than 4 dB
    (seamless turn latching). Compares adjacent 200 ms windows of log power spectra (80-6000 Hz)
    at 20 ms steps and returns the peak cosine-distance time if it clearly stands out above the
    local median (`>= 0.15` jump).
    """
    import numpy as np

    win_sec = 0.20
    hop_sec = 0.02
    pad_lo = max(0.0, lo_t - win_sec)
    pad_hi = min(len(audio) / sample_rate, hi_t + win_sec)
    i0 = int(pad_lo * sample_rate)
    i1 = int(pad_hi * sample_rate)
    seg = np.asarray(audio[i0:i1], dtype=np.float64)
    n_fft = 512
    hop = max(1, int(hop_sec * sample_rate))
    if len(seg) < n_fft + hop * 6:
        return None
    n_frames = 1 + (len(seg) - n_fft) // hop
    hann = np.hanning(n_fft)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    band = (freqs >= 80.0) & (freqs <= min(6000.0, sample_rate * 0.45))
    if not band.any():
        return None
    # Group FFT bins into 24 log-spaced coarse bands for timbre stability.
    band_idx = np.flatnonzero(band)
    edges = np.unique(np.geomspace(band_idx[0] + 1, band_idx[-1] + 2, 25).astype(np.int64) - 1)
    if len(edges) < 4:
        return None

    feats = np.empty((n_frames, len(edges) - 1), dtype=np.float64)
    for k in range(n_frames):
        frame = seg[k * hop : k * hop + n_fft] * hann
        power = np.abs(np.fft.rfft(frame)) ** 2
        for b in range(len(edges) - 1):
            feats[k, b] = np.log(float(power[edges[b] : edges[b + 1]].mean()) + 1e-12)

    w_frames = max(2, round(win_sec / hop_sec))
    if n_frames < 2 * w_frames + 1:
        return None
    dists: list[tuple[float, float]] = []
    for c in range(w_frames, n_frames - w_frames):
        t_c = pad_lo + (c * hop + n_fft * 0.5) / sample_rate
        if t_c < lo_t or t_c > hi_t:
            continue
        left = feats[c - w_frames : c].mean(axis=0)
        right = feats[c : c + w_frames].mean(axis=0)
        left -= left.mean()
        right -= right.mean()
        denom = float(np.linalg.norm(left) * np.linalg.norm(right))
        dist = 1.0 - float(np.dot(left, right)) / max(denom, 1e-12)
        dists.append((t_c, dist))
    if len(dists) < 3:
        return None
    vals = np.array([d for _, d in dists], dtype=np.float64)
    times = np.array([t for t, _ in dists], dtype=np.float64)
    half_span = max(0.5 * (hi_t - lo_t), 1e-6)
    pen = 0.08 * ((times - prior) / half_span) ** 2
    best = int(np.argmax(vals - pen))
    if float(vals[best] - np.median(vals)) >= 0.15:
        return float(times[best])
    return None


def split_turn_acoustically(
    audio: Any,
    sample_rate: int,
    start: float,
    end: float,
    weights: list[float],
    *,
    levels: Any = None,
) -> list[tuple[float, float]]:
    """Split a multi-speaker subtitle span `[start, end]` at acoustic silence valleys, falling
    back to a sliding-window spectral speaker-change peak on seamless turns.

    Instead of dividing time blindly by syllable proportions, each internal boundary searches a
    bounded window around its syllable-weighted prior for the deepest smoothed energy valley in
    the separated vocal track. When speakers latch with no pause (no valley >= 4 dB deeper than
    the prior), a lightweight 200 ms log-spectrum cosine-jump detector locates the timbre change.
    """
    import numpy as np

    if len(weights) <= 1 or end <= start:
        return [(start, end)]
    total_w = float(sum(max(w, 1e-6) for w in weights))
    span = end - start
    priors: list[float] = []
    acc = 0.0
    for w in weights[:-1]:
        acc += max(w, 1e-6)
        priors.append(start + span * acc / total_w)

    level = _frame_levels(audio, sample_rate, start, end, levels)
    frames = len(level)
    if frames < 15:
        cuts = [start, *priors, end]
        return [(cuts[i], cuts[i + 1]) for i in range(len(weights))]

    # Smooth frame energy over 50 ms (5 frames) so single-frame dips do not fool the valley finder.
    kernel = np.ones(5, dtype=np.float64) / 5.0
    smooth = np.convolve(level, kernel, mode="same")
    loud = float(np.percentile(smooth, 95))
    hop_sec = max(1, int(FRAME * sample_rate)) / sample_rate

    cuts = [start]
    for idx, prior in enumerate(priors):
        prev_cut = cuts[-1]
        next_bound = priors[idx + 1] if idx + 1 < len(priors) else end
        # Allow up to 35% of the shorter adjacent segment, capped at [0.15 s, 1.0 s].
        half_win = min(1.0, max(0.15, 0.35 * min(prior - prev_cut, next_bound - prior)))
        lo_t = max(prev_cut + 0.10, prior - half_win)
        hi_t = min(next_bound - 0.10, prior + half_win)
        lo_f = max(0, int((lo_t - start) / hop_sec))
        hi_f = min(frames, int((hi_t - start) / hop_sec) + 1)
        if hi_f <= lo_f:
            cuts.append(prior)
            continue
        window = smooth[lo_f:hi_f]
        times = start + (np.arange(lo_f, hi_f) + 0.5) * hop_sec
        # Combine relative energy (dB from loud peak) with a gentle prior pull (6 dB at edge).
        rel_db = window - loud
        prior_pen = 6.0 * ((times - prior) / max(half_win, 1e-6)) ** 2
        best_pos = int(np.argmin(rel_db + prior_pen))
        # Only move off the prior if the valley is genuinely quieter than the prior by >= 4 dB.
        prior_f = min(frames - 1, max(0, int((prior - start) / hop_sec)))
        if float(smooth[prior_f] - window[best_pos]) >= 4.0:
            cuts.append(float(times[best_pos]))
        else:
            change_t = _spectral_change_cut(audio, sample_rate, lo_t, hi_t, prior)
            cuts.append(change_t if change_t is not None else prior)
    cuts.append(end)
    return [(cuts[i], cuts[i + 1]) for i in range(len(weights))]
