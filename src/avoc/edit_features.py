"""Recompute and cache voiceprints, quality features, and overlap flags for manually trimmed clips.

Base per-episode caches (`embeddings/`, `quality/`) stay tied to `segments.json` so resetting or
undoing a trim restores the original vectors immediately without recomputing. Edited clip vectors
live in `labels/edit_features/<clip_id>.npz`, keyed by the edited `(start, end)` bounds and model
names, and are overlaid onto the loaded `Workspace` in memory.

Running `python -m avoc.edit_features` computes a batch of edited clips in a short-lived worker
process so loading voiceprint models and WavLM-large never leaves gigabytes resident in `avoc app`.
"""

from __future__ import annotations

import gc
import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from avoc.embeddings.extract import MIN_SECONDS, SAMPLE_RATE, load_extractor
from avoc.workspace import Clip, Workspace, overlapping

CACHE_DIR = "edit_features"


@dataclass(frozen=True)
class EditedFeatures:
    """Cached features for one edited clip's `(start, end)` span."""

    too_short: bool
    features: Any = None
    grouping: Any = None
    quality: Any = None


def cache_path(labels_dir: Path, clip_id: str) -> Path:
    return labels_dir / CACHE_DIR / f"{clip_id}.npz"


def _bounds_key(start: float, end: float) -> tuple[float, float]:
    return round(float(start), 3), round(float(end), 3)


def load_cached(
    labels_dir: Path,
    clip_id: str,
    start: float,
    end: float,
    models: tuple[str, ...],
    grouping: str,
) -> EditedFeatures | None:
    """Return cached features for `(clip_id, start, end)` if they match the active models."""
    import numpy as np

    path = cache_path(labels_dir, clip_id)
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as data:
            meta = json.loads(str(data["meta"].item()))
            if (
                meta.get("start") != round(float(start), 3)
                or meta.get("end") != round(float(end), 3)
                or tuple(meta.get("models", ())) != models
                or meta.get("grouping") != grouping
            ):
                return None
            if meta.get("too_short"):
                return EditedFeatures(too_short=True)
            features = np.array(data["features"], dtype=np.float32)
            group_vec = np.array(data["grouping"], dtype=np.float32)
            qual = np.array(data["quality"], dtype=np.float16) if "quality" in data else None
            return EditedFeatures(
                too_short=False,
                features=features,
                grouping=group_vec,
                quality=qual,
            )
    except Exception:
        return None


def save_cached(
    labels_dir: Path,
    clip_id: str,
    start: float,
    end: float,
    models: tuple[str, ...],
    grouping: str,
    entry: EditedFeatures,
) -> Path:
    """Atomically save one clip's recomputed features under `labels/edit_features/`."""
    import numpy as np

    target = cache_path(labels_dir, clip_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    s, e = _bounds_key(start, end)
    meta = {
        "start": s,
        "end": e,
        "models": list(models),
        "grouping": grouping,
        "too_short": entry.too_short,
    }
    arrays: dict[str, Any] = {"meta": np.array(json.dumps(meta))}
    if not entry.too_short:
        arrays["features"] = np.asarray(entry.features, dtype=np.float32)
        arrays["grouping"] = np.asarray(entry.grouping, dtype=np.float32)
        if entry.quality is not None:
            arrays["quality"] = np.asarray(entry.quality, dtype=np.float16)
    tmp = target.with_suffix(f".{os.getpid()}.tmp.npz")
    try:
        np.savez(tmp, **arrays)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def apply_overrides(
    base: Workspace,
    edits: dict[str, dict[str, Any]],
    labels_dir: Path,
    models: tuple[str, ...],
    grouping: str,
    forks: dict[str, str] | None = None,
) -> tuple[Workspace, list[tuple[str, float, float]]]:
    """Overlay forked clips and edited clip bounds (overlap flags, cached voiceprints, and quality
    features) onto a base `Workspace`. Returns `(updated_workspace, missing)` where `missing` lists
    edited clips whose features are not cached yet."""
    import numpy as np

    forks = forks or {}
    if not edits and not forks:
        return base, []

    forks_by_parent: dict[str, list[str]] = {}
    for fork_id, parent_id in sorted(forks.items()):
        forks_by_parent.setdefault(parent_id, []).append(fork_id)

    # Expand base clips with any forked copies positioned right after their parent.
    expanded: list[tuple[Clip, Clip | None]] = []
    for clip in base.clips:
        expanded.append((clip, None))
        for fork_id in forks_by_parent.get(clip.id, ()):
            expanded.append((replace(clip, id=fork_id), clip))

    eff_bounds: dict[str, tuple[float, float]] = {}
    boundary_edited: dict[str, tuple[float, float]] = {}
    for clip, _ in expanded:
        edit = edits.get(clip.id)
        if edit and (edit.get("start") is not None or edit.get("end") is not None):
            s = clip.start if edit.get("start") is None else float(edit["start"])
            e = clip.end if edit.get("end") is None else float(edit["end"])
            eff_bounds[clip.id] = (s, e)
            if abs(s - clip.start) >= 0.001 or abs(e - clip.end) >= 0.001:
                boundary_edited[clip.id] = (s, e)
        else:
            eff_bounds[clip.id] = (clip.start, clip.end)

    if not boundary_edited and not forks:
        return base, []

    # Recompute per-episode overlap flags using effective bounds.
    by_episode: dict[str, list[tuple[float, float]]] = {}
    for clip, _ in expanded:
        by_episode.setdefault(clip.episode, []).append(eff_bounds[clip.id])
    overlap_spans = {ep: overlapping(sorted(spans)) for ep, spans in by_episode.items()}

    features = base.features.copy() if len(base.features) else base.features
    grouping_mat = base.grouping.copy() if len(base.grouping) else base.grouping
    quality_mat = base.quality.copy() if base.quality is not None else None
    quality_rows = dict(base.quality_rows)
    extra_features: list[Any] = []
    extra_grouping: list[Any] = []
    extra_quality: list[Any] = []

    missing: list[tuple[str, float, float]] = []
    new_clips: list[Clip] = []
    quality_window_rows = {
        cid: idx
        for cid, idx in base.quality_window_rows.items()
        if cid not in edits or (edits[cid].get("start") is None and edits[cid].get("end") is None)
    }
    for clip, parent in expanded:
        bounds = eff_bounds[clip.id]
        new_overlap = bounds in overlap_spans[clip.episode]
        new_row = clip.row

        if clip.id in boundary_edited:
            s, e = boundary_edited[clip.id]
            if e - s < MIN_SECONDS:
                new_row = None
                quality_rows.pop(clip.id, None)
            else:
                cached = load_cached(labels_dir, clip.id, s, e, models, grouping)
                if cached is None:
                    missing.append((clip.id, s, e))
                    # Until re-embedding finishes, a fork borrows its unedited parent's base rows.
                    if parent is not None:
                        if parent.row is not None and len(base.features) > parent.row:
                            new_row = len(features) + len(extra_features)
                            extra_features.append(base.features[parent.row].copy())
                            extra_grouping.append(base.grouping[parent.row].copy())
                        else:
                            new_row = None
                        parent_q = base.quality_rows.get(parent.id)
                        if (
                            parent_q is not None
                            and base.quality is not None
                            and quality_mat is not None
                            and len(base.quality) > parent_q
                        ):
                            quality_rows[clip.id] = len(quality_mat) + len(extra_quality)
                            extra_quality.append(base.quality[parent_q].copy())
                elif cached.too_short:
                    new_row = None
                    quality_rows.pop(clip.id, None)
                else:
                    if parent is not None:
                        new_row = None
                    if new_row is not None and len(features) > new_row:
                        if cached.features.shape == features[new_row].shape:
                            features[new_row] = cached.features
                        if cached.grouping.shape == grouping_mat[new_row].shape:
                            grouping_mat[new_row] = cached.grouping
                    elif (len(features) == 0 or cached.features.shape[0] == features.shape[1]) and (
                        len(grouping_mat) == 0 or cached.grouping.shape[0] == grouping_mat.shape[1]
                    ):
                        new_row = len(features) + len(extra_features)
                        extra_features.append(cached.features)
                        extra_grouping.append(cached.grouping)
                    if cached.quality is not None and quality_mat is not None:
                        qrow = None if parent is not None else quality_rows.get(clip.id)
                        if (
                            qrow is not None
                            and qrow < len(quality_mat)
                            and cached.quality.shape == quality_mat[qrow].shape
                        ):
                            quality_mat[qrow] = cached.quality
                        elif (
                            len(quality_mat) == 0 or cached.quality.shape[0] == quality_mat.shape[1]
                        ):
                            quality_rows[clip.id] = len(quality_mat) + len(extra_quality)
                            extra_quality.append(cached.quality)
        elif parent is not None:
            # Unedited fork gets its own independent row copied from the unmutated base parent
            # so parent edits never leak into the fork.
            if parent.row is not None and len(base.features) > parent.row:
                new_row = len(features) + len(extra_features)
                extra_features.append(base.features[parent.row].copy())
                extra_grouping.append(base.grouping[parent.row].copy())
            else:
                new_row = None
            parent_q = base.quality_rows.get(parent.id)
            if (
                parent_q is not None
                and base.quality is not None
                and quality_mat is not None
                and len(base.quality) > parent_q
            ):
                quality_rows[clip.id] = len(quality_mat) + len(extra_quality)
                extra_quality.append(base.quality[parent_q].copy())
            parent_qw = base.quality_window_rows.get(parent.id)
            if parent_qw is not None:
                quality_window_rows[clip.id] = parent_qw
        if new_row != clip.row or new_overlap != clip.overlap:
            clip = replace(clip, row=new_row, overlap=new_overlap)
        new_clips.append(clip)

    if extra_features:
        stacked_f = np.stack(extra_features)
        stacked_g = np.stack(extra_grouping)
        features = np.vstack([features, stacked_f]) if len(features) else stacked_f
        grouping_mat = np.vstack([grouping_mat, stacked_g]) if len(grouping_mat) else stacked_g
    if extra_quality and quality_mat is not None:
        stacked_q = np.stack(extra_quality)
        quality_mat = np.vstack([quality_mat, stacked_q]) if len(quality_mat) else stacked_q

    updated = Workspace(
        root=base.root,
        episodes=base.episodes,
        clips=new_clips,
        features=features,
        grouping=grouping_mat,
        models=base.models,
        skipped=base.skipped,
        spoken=base.spoken,
        quality=quality_mat,
        quality_rows=quality_rows,
        quality_windows=base.quality_windows,
        quality_window_rows=quality_window_rows,
        quality_missing=base.quality_missing,
    )
    return updated, missing


def _normalize(vec: Any) -> Any:
    import numpy as np

    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 1e-12 else arr


def compute_batch(
    labels_dir: Path,
    items: list[dict[str, Any]],
    models: tuple[str, ...],
    grouping: str,
    device: str = "auto",
) -> int:
    """Compute and cache voiceprints and quality features for a batch of edited clips.

    Each item is `{"id": str, "analysis": str, "start": float, "end": float, "quality": bool}`.
    Loads each model once for the batch and frees it before loading the next so peak memory stays
    low. Returns how many clips were written.
    """
    import numpy as np
    import soundfile as sf

    from avoc.pipeline import resolve_device

    if not items:
        return 0
    resolved = resolve_device(device)
    chunks: dict[str, Any] = {}
    meta_by_id: dict[str, dict[str, Any]] = {}
    written = 0
    for item in items:
        clip_id = str(item["id"])
        start, end = float(item["start"]), float(item["end"])
        analysis = Path(item["analysis"])
        if end - start < MIN_SECONDS:
            save_cached(
                labels_dir, clip_id, start, end, models, grouping, EditedFeatures(too_short=True)
            )
            written += 1
            continue
        if not analysis.is_file():
            continue
        info = sf.info(str(analysis))
        if info.samplerate != SAMPLE_RATE:
            continue
        first = max(0, int(start * SAMPLE_RATE))
        stop = min(info.frames, int(end * SAMPLE_RATE))
        if stop - first < int(MIN_SECONDS * SAMPLE_RATE):
            save_cached(
                labels_dir, clip_id, start, end, models, grouping, EditedFeatures(too_short=True)
            )
            written += 1
            continue
        wave, _ = sf.read(str(analysis), start=first, stop=stop, dtype="float32", always_2d=True)
        chunks[clip_id] = wave[:, 0]
        meta_by_id[clip_id] = item

    if not chunks:
        return written

    unique_models = list(dict.fromkeys((*models, grouping)))
    per_model: dict[str, dict[str, Any]] = {cid: {} for cid in chunks}
    for model_name in unique_models:
        extractor = load_extractor(model_name, resolved)
        try:
            for cid, mono in chunks.items():
                per_model[cid][model_name] = _normalize(extractor(mono))
        finally:
            del extractor
            gc.collect()

    qual_needed = [cid for cid, item in meta_by_id.items() if item.get("quality")]
    per_quality: dict[str, Any] = {}
    if qual_needed:
        import torch
        import torchaudio

        from avoc.quality import extract_wavlm_features

        model: Any = torchaudio.pipelines.WAVLM_LARGE.get_model().to(resolved).eval()
        try:
            feats = extract_wavlm_features(
                model, [chunks[cid] for cid in qual_needed], device=resolved
            )
            for cid, vec in zip(qual_needed, feats, strict=True):
                per_quality[cid] = vec.astype(np.float16)
        finally:
            del model
            gc.collect()
            if resolved == "cuda":
                torch.cuda.empty_cache()

    for cid, item in meta_by_id.items():
        joined = _normalize(np.concatenate([per_model[cid][m] for m in models]))
        entry = EditedFeatures(
            too_short=False,
            features=joined,
            grouping=per_model[cid][grouping],
            quality=per_quality.get(cid),
        )
        save_cached(
            labels_dir,
            cid,
            float(item["start"]),
            float(item["end"]),
            models,
            grouping,
            entry,
        )
        written += 1
    return written


def _main() -> None:
    payload = json.loads(sys.stdin.read())
    compute_batch(
        Path(payload["labels_dir"]),
        payload["items"],
        tuple(payload["models"]),
        str(payload["grouping"]),
        str(payload.get("device", "auto")),
    )


if __name__ == "__main__":
    _main()
