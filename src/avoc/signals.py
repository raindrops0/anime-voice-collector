"""Statistically orthogonal speaker signals beyond voiceprints: text cues and visual motion.

Voiceprints fail together on short clips, extreme shouting, whispers, and brief overlaps. Textual
speech habits (first-person pronouns, sentence-final particles, vocative name calls) and visual
on-screen speaker cues have errors largely independent of audio acoustics, so combining them as
bounded log-priors or graph edges breaks ties without overriding clear voiceprints.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

# Distinctive Japanese first-person pronouns and sentence-final habits.
_PARTICLE = r"(?:[はがものをごにでへとっ、。！？!?\s]|たち|達|ら|って|だって|$)"
_CUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fp_ore", re.compile(rf"(?:俺|おれ|オレ){_PARTICLE}")),
    ("fp_boku", re.compile(rf"(?<![一-龥])(?:僕|ぼく|ボク){_PARTICLE}")),
    ("fp_watashi", re.compile(rf"(?<![一-龥])(?:私|わたし|ワタシ){_PARTICLE}")),
    ("fp_atashi", re.compile(r"(?:あたし|アタシ)")),
    ("fp_washi", re.compile(rf"(?:わし|ワシ){_PARTICLE}")),
    ("fp_uchi", re.compile(rf"(?:うち|ウチ){_PARTICLE}")),
    (
        "end_masculine",
        re.compile(r"(?:だぜ|だぞ|だよな|じゃねえ|じゃねー|すげえ|すげー)[！!？?。…]*$"),
    ),
    ("end_feminine", re.compile(r"(?:わよ|かしら|ですわ|ますわ|なのよ|だわ)[！!？?。…]*$")),
    (
        "end_polite",
        re.compile(r"(?:です|ます|ですね|ですよ|ますね|ますよ|でした|ました)[！!？?。…]*$"),
    ),
    ("end_desuno", re.compile(r"(?:ですの|なのだ|なのじゃ|ござる|っす|っス)[！!？?。…]*$")),
)


def extract_text_cues(text: str) -> tuple[str, ...]:
    """Return all linguistic speaker cues present in a single subtitle line."""
    if not text:
        return ()
    cleaned = text.strip()
    if not cleaned:
        return ()
    return tuple(tag for tag, pattern in _CUE_PATTERNS if pattern.search(cleaned))


def text_prior_logits(
    clips: list[Any],
    n_rows: int,
    names: tuple[str, ...],
    answers: dict[int, frozenset[str]],
    *,
    smoothing: float = 2.0,
    min_cue_count: int = 3,
    max_logit: float = 0.8,
    target_aliases: dict[str, tuple[str, ...]] | None = None,
    vocative_boost: float = 0.5,
) -> Any:
    """Compute a bounded `(n_rows, len(names))` additive log-prior matrix from dialogue text.

    Learns Laplace-smoothed log-likelihood ratios `log P(cue | class) - log P(cue)` from confirmed
    single-class labels in `answers`, so cues that strongly distinguish one character (for example
    "俺" vs "私" vs "ですわ") gently nudge ambiguous clips. When `target_aliases` is provided, a
    vocative call in the immediately preceding line of the same scene adds `vocative_boost` to
    that target's logit.
    """
    import numpy as np

    n_classes = len(names)
    priors = np.zeros((n_rows, n_classes), dtype=np.float64)
    if n_rows == 0 or n_classes == 0:
        return priors

    name_to_idx = {n: i for i, n in enumerate(names)}
    clip_cues: dict[int, tuple[str, ...]] = {}
    for clip in clips:
        if clip.row is not None and 0 <= clip.row < n_rows:
            cues = extract_text_cues(getattr(clip, "text", ""))
            if cues:
                clip_cues[clip.row] = cues

    # Count cue occurrences per confirmed single-choice class.
    class_totals = np.zeros(n_classes, dtype=np.float64)
    cue_by_class: dict[str, Any] = {}
    cue_totals: Counter[str] = Counter()
    for row, may in answers.items():
        if len(may) != 1:
            continue
        cls_name = next(iter(may))
        cls_idx = name_to_idx.get(cls_name)
        if cls_idx is None:
            continue
        class_totals[cls_idx] += 1.0
        for cue in clip_cues.get(row, ()):
            if cue not in cue_by_class:
                cue_by_class[cue] = np.zeros(n_classes, dtype=np.float64)
            cue_by_class[cue][cls_idx] += 1.0
            cue_totals[cue] += 1

    total_labeled = float(class_totals.sum())
    if total_labeled > 0.0:
        cue_log_odds: dict[str, Any] = {}
        for cue, counts in cue_by_class.items():
            if cue_totals[cue] < min_cue_count:
                continue
            p_cue_given_c = (counts + smoothing) / (class_totals + 2.0 * smoothing)
            p_cue = (float(cue_totals[cue]) + smoothing) / (total_labeled + 2.0 * smoothing)
            # Zero-centered log-likelihood ratio across classes.
            llr = np.log(p_cue_given_c / p_cue)
            llr -= llr.mean()
            cue_log_odds[cue] = llr

        if cue_log_odds:
            for row, cues in clip_cues.items():
                acc = np.zeros(n_classes, dtype=np.float64)
                for cue in cues:
                    if cue in cue_log_odds:
                        acc += cue_log_odds[cue]
                priors[row] += acc

    # Optional vocative cue: if line i-1 in the same scene calls out a target's name, boost line i.
    if target_aliases:
        ordered = sorted(
            (c for c in clips if c.row is not None and 0 <= c.row < n_rows),
            key=lambda c: (c.episode, c.start),
        )
        for prev_clip, cur_clip in pairwise(ordered):
            if prev_clip.episode != cur_clip.episode or prev_clip.scene != cur_clip.scene:
                continue
            prev_text = getattr(prev_clip, "text", "")
            if not prev_text:
                continue
            for target_name, aliases in target_aliases.items():
                cls_idx = name_to_idx.get(target_name)
                if cls_idx is None:
                    continue
                if any(alias and alias in prev_text for alias in aliases):
                    priors[cur_clip.row, cls_idx] += vocative_boost

    np.clip(priors, -max_logit, max_logit, out=priors)
    return priors


def clip_visual_descriptor(
    video: Path,
    start: float,
    end: float,
    *,
    num_frames: int = 4,
    width: int = 64,
    height: int = 36,
) -> tuple[Any, float] | None:
    """Extract a compact visual speaker descriptor and motion energy from a video clip via ffmpeg.

    Samples `num_frames` evenly spaced thumbnails (`width x height` RGB24) across `[start, end]`
    and returns `(appearance_vec, motion_energy)`:
    - `appearance_vec`: L2-normalized spatial color histogram of the center-upper region where
      speaking characters typically appear in anime framing.
    - `motion_energy`: mean absolute frame-to-frame luminance change in the lower-center face/mouth
      zone, measuring whether a character on screen is actively speaking vs. a static shot.

    Returns `None` if `ffmpeg` or `video` is unavailable or decoding fails.
    """
    import numpy as np

    if end <= start or not video.is_file():
        return None
    exe = shutil.which("ffmpeg")
    if exe is None:
        return None
    duration = max(0.05, end - start)
    fps = num_frames / duration
    cmd = [
        exe,
        "-v",
        "error",
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(video),
        "-vf",
        f"fps={fps:.4f},scale={width}:{height}",
        "-frames:v",
        str(num_frames),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    frame_bytes = width * height * 3
    if proc.returncode != 0 or len(proc.stdout) < frame_bytes:
        return None
    got = len(proc.stdout) // frame_bytes
    frames = np.frombuffer(proc.stdout[: got * frame_bytes], dtype=np.uint8).reshape(
        got, height, width, 3
    )

    # Center-upper ROI (rows 15%..85%, cols 20%..80%) for character appearance.
    r0, r1 = int(height * 0.15), int(height * 0.85)
    c0, c1 = int(width * 0.20), int(width * 0.80)
    roi = frames[:, r0:r1, c0:c1, :].astype(np.float32) / 255.0
    # 8-bin histogram per RGB channel across the ROI -> 24-dim compact appearance vector.
    hist_parts = [np.histogram(roi[..., ch], bins=8, range=(0.0, 1.0))[0] for ch in range(3)]
    vec = np.concatenate(hist_parts).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        vec /= norm

    # Temporal luminance change across consecutive frames in the ROI as visual activity proxy.
    if got >= 2:
        luma = 0.299 * roi[..., 0] + 0.587 * roi[..., 1] + 0.114 * roi[..., 2]
        motion = float(np.abs(np.diff(luma, axis=0)).mean())
    else:
        motion = 0.0
    return vec, motion


def visual_scene_edges(
    clips: list[Any],
    descriptors: dict[int, tuple[Any, float]],
    *,
    min_similarity: float = 0.88,
    min_motion: float = 0.01,
) -> list[tuple[int, int]]:
    """Link clips in the same scene that share the same visual shot and active on-screen motion.

    Returned `(row_a, row_b)` pairs can be passed directly into `model.build_affinity_graph` as
    high-precision cross-modal edges.
    """
    import numpy as np

    by_scene: dict[tuple[str, int], list[int]] = {}
    for clip in clips:
        if clip.row is None or clip.row not in descriptors:
            continue
        _, motion = descriptors[clip.row]
        if motion < min_motion:
            continue
        by_scene.setdefault((clip.episode, clip.scene), []).append(clip.row)

    edges: list[tuple[int, int]] = []
    for scene_rows in by_scene.values():
        if len(scene_rows) < 2:
            continue
        vecs = np.stack([descriptors[r][0] for r in scene_rows], axis=0)
        sim = vecs @ vecs.T
        for i in range(len(scene_rows)):
            for j in range(i + 1, len(scene_rows)):
                if float(sim[i, j]) >= min_similarity:
                    edges.append((scene_rows[i], scene_rows[j]))
    return edges
