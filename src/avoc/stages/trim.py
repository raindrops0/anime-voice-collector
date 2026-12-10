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


def _frame_levels(audio: Any, sample_rate: int, start: float, end: float) -> Any:
    import numpy as np

    hop = max(1, int(FRAME * sample_rate))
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
) -> tuple[float, float]:
    """The part of `start`..`end` that has voice, with `KEEP_BEFORE` and `KEEP_AFTER` around it.

    When `prev_end` or `next_start` is provided, short edge runs separated by a silence valley and
    physically continuous with the adjacent line are trimmed as neighbor bleed, and boundaries
    cutting through strong speech may snap outward up to `MAX_EXPAND` seconds without crossing
    the neighbor. Unchanged when no frame has voice or the clip is too short to measure.
    `audio` is the mono vocal track.
    """
    import numpy as np

    duration = len(audio) / sample_rate
    hop = max(1, int(FRAME * sample_rate))
    level = _frame_levels(audio, sample_rate, start, end)
    frames = len(level)
    if frames < 10:
        return start, end
    loud = float(np.percentile(level, 95))
    bar = max(loud - BELOW_PEAK, FLOOR)
    voiced = level > bar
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
        before_lvl = _frame_levels(audio, sample_rate, max(0.0, start - BLEED_CONT), start)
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
        after_lvl = _frame_levels(audio, sample_rate, end, min(duration, end + BLEED_CONT))
        if len(after_lvl) >= 3 and float((after_lvl > bar).mean()) >= 0.6:
            dropped = runs.pop()
            bleed_ceil = start + dropped[0] * hop / sample_rate

    first = start + runs[0][0] * hop / sample_rate
    last = start + runs[-1][1] * hop / sample_rate
    out_start = max(start, first - KEEP_BEFORE)
    if bleed_floor is not None:
        out_start = max(out_start, bleed_floor)
    out_end = min(end, last + KEEP_AFTER)
    if bleed_ceil is not None:
        out_end = min(out_end, bleed_ceil)

    # Bounded outward snap when strong speech is cut off right at a boundary and reaches a real
    # silence onset/offset within MAX_EXPAND (ignoring continuous background noise or tones).
    expand_bar = max(loud - EXPAND_BELOW_PEAK, FLOOR)
    if runs[0][0] == 0 and frames >= 2 and level[0] > expand_bar and level[1] > expand_bar:
        full_min = max(0.0, start - MAX_EXPAND)
        min_start = full_min
        if prev_end is not None:
            min_start = max(min_start, prev_end) if prev_end <= start else start
        if min_start < start - FRAME:
            ext = _frame_levels(audio, sample_rate, full_min, start)
            k = len(ext)
            while k > 0 and ext[k - 1] > bar:
                k -= 1
            if 0 < k < len(ext):
                onset = full_min + k * hop / sample_rate
                out_start = max(min_start, onset - EXPAND_PAD)

    if runs[-1][1] == frames and frames >= 2 and level[-1] > expand_bar and level[-2] > expand_bar:
        full_max = min(duration, end + MAX_EXPAND)
        max_end = full_max
        if next_start is not None:
            max_end = min(max_end, next_start) if next_start >= end else end
        if max_end > end + FRAME:
            ext = _frame_levels(audio, sample_rate, end, full_max)
            k = 0
            while k < len(ext) and ext[k] > bar:
                k += 1
            if 0 < k < len(ext):
                offset_t = end + k * hop / sample_rate
                out_end = min(max_end, offset_t + EXPAND_PAD)

    return out_start, out_end
