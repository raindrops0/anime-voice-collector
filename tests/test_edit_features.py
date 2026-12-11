"""Tests for recomputing and overlaying features of manually trimmed clips."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from avoc.app.server import AppState
from avoc.edit_features import EditedFeatures, apply_overrides, load_cached, save_cached
from avoc.project import cache_dir, cache_signature, segment_rows, write_json
from avoc.workspace import Clip, Workspace


def _unit(values: list[float]) -> np.ndarray:
    arr = np.array(values, dtype=np.float32)
    return arr / np.linalg.norm(arr)


def test_cache_roundtrip_and_invalidation(tmp_path: Path) -> None:
    labels_dir = tmp_path / "labels"
    models = ("redimnet2-b6",)
    grouping = "redimnet2-b6"
    entry = EditedFeatures(
        too_short=False,
        features=_unit([1.0, 0.0, 0.0, 0.0]),
        grouping=_unit([0.0, 1.0, 0.0, 0.0]),
        quality=np.array([0.5, -0.5], dtype=np.float16),
    )
    save_cached(labels_dir, "c1", 1.0, 2.5, models, grouping, entry)

    loaded = load_cached(labels_dir, "c1", 1.0, 2.5, models, grouping)
    assert loaded is not None
    assert not loaded.too_short
    assert np.allclose(loaded.features, entry.features)
    assert np.allclose(loaded.grouping, entry.grouping)
    assert np.allclose(loaded.quality, entry.quality)

    # Different bounds or different model list must miss.
    assert load_cached(labels_dir, "c1", 1.0, 2.6, models, grouping) is None
    assert load_cached(labels_dir, "c1", 1.0, 2.5, ("anime-va",), grouping) is None


def test_apply_overrides_updates_vectors_overlap_and_short_transitions(tmp_path: Path) -> None:
    labels_dir = tmp_path / "labels"
    models = ("redimnet2-b6",)
    grouping = "redimnet2-b6"

    c1 = Clip(id="c1", episode="ep1", start=1.0, end=3.0, text="a", scene=0, row=0, overlap=True)
    c2 = Clip(id="c2", episode="ep1", start=2.5, end=4.5, text="b", scene=0, row=1, overlap=True)
    c3 = Clip(id="c3", episode="ep1", start=6.0, end=6.3, text="c", scene=0, row=None)
    base = Workspace(
        root=tmp_path,
        episodes={"ep1": {"name": "ep1", "directory": str(tmp_path / "episodes" / "ep1")}},
        clips=[c1, c2, c3],
        features=np.stack([_unit([1, 0, 0, 0]), _unit([0, 1, 0, 0])]),
        grouping=np.stack([_unit([1, 0, 0, 0]), _unit([0, 1, 0, 0])]),
        models=models,
        quality=np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float16),
        quality_rows={"c1": 0, "c2": 1},
    )

    # 1. Trim c1 so it no longer overlaps c2, with cached new features.
    new_c1 = EditedFeatures(
        too_short=False,
        features=_unit([0, 0, 1, 0]),
        grouping=_unit([0, 0, 1, 0]),
        quality=np.array([2.0, 3.0], dtype=np.float16),
    )
    save_cached(labels_dir, "c1", 1.0, 2.4, models, grouping, new_c1)
    # 2. Extend c3 (was <0.5s, row=None) to 1.0s with cached features.
    new_c3 = EditedFeatures(
        too_short=False,
        features=_unit([0, 0, 0, 1]),
        grouping=_unit([0, 0, 0, 1]),
        quality=np.array([4.0, 5.0], dtype=np.float16),
    )
    save_cached(labels_dir, "c3", 6.0, 7.0, models, grouping, new_c3)
    # 3. Shorten c2 below MIN_SECONDS (0.5s): drops voiceprint & quality row immediately.
    edits = {
        "c1": {"start": 1.0, "end": 2.4, "text": None},
        "c2": {"start": 2.5, "end": 2.8, "text": None},
        "c3": {"start": 6.0, "end": 7.0, "text": None},
    }
    updated, missing = apply_overrides(base, edits, labels_dir, models, grouping)
    assert missing == []
    assert not updated.by_id["c1"].overlap
    assert not updated.by_id["c2"].overlap
    assert updated.by_id["c1"].row == 0
    assert np.allclose(updated.features[0], new_c1.features)
    assert updated.quality is not None
    assert np.allclose(updated.quality[0], new_c1.quality)
    assert updated.by_id["c2"].row is None
    assert "c2" not in updated.quality_rows
    assert updated.by_id["c3"].row == 2
    assert np.allclose(updated.features[2], new_c3.features)
    assert updated.quality_rows["c3"] == 2
    assert np.allclose(updated.quality[2], new_c3.quality)

    # Base workspace remains untouched (reset/undo restores originals).
    assert base.by_id["c1"].overlap
    assert np.allclose(base.features[0], _unit([1, 0, 0, 0]))
    assert base.by_id["c3"].row is None


def test_edit_clip_updates_overlap_and_features_and_reverts_on_reset(tmp_path: Path) -> None:
    import soundfile as sf

    ep = tmp_path / "episodes" / "ep1"
    ep.mkdir(parents=True)
    analysis = ep / "analysis.wav"
    sf.write(analysis, np.zeros(16_000 * 6, dtype=np.float32), 16_000)
    rows = segment_rows("ep1", [{"start": 1.0, "end": 3.0}, {"start": 2.5, "end": 4.5}])
    c1_id, c2_id = rows[0]["id"], rows[1]["id"]
    write_json(
        ep / "episode.json",
        {
            "schema": "episode.v1",
            "name": "ep1",
            "source": str(analysis),
            "vocals": str(analysis),
            "analysis": str(analysis),
            "sample_rate": 16_000,
        },
    )
    write_json(ep / "segments.json", rows)
    cache = cache_dir(ep, "redimnet2-b6")
    cache.mkdir(parents=True)
    write_json(cache / "cache.json", cache_signature(ep, "redimnet2-b6"))
    write_json(cache / "metadata.json", rows)
    np.save(cache / "vectors.npy", np.stack([_unit([1, 0, 0, 0]), _unit([0, 1, 0, 0])]))

    state = AppState(tmp_path, ("redimnet2-b6",), grouping="redimnet2-b6")
    assert state.view(state.workspace.by_id[c1_id])["overlap"] is True
    assert state.view(state.workspace.by_id[c2_id])["overlap"] is True

    # Pre-seed cached edited features for c1 trimmed to (1.0, 2.3).
    new_vec = _unit([0, 0, 1, 0])
    save_cached(
        state.workspace.labels_dir,
        c1_id,
        1.0,
        2.3,
        ("redimnet2-b6",),
        "redimnet2-b6",
        EditedFeatures(too_short=False, features=new_vec, grouping=new_vec),
    )

    res = state.edit_clip(c1_id, start=1.0, end=2.3)
    assert res["clip"]["overlap"] is False
    assert state.view(state.workspace.by_id[c2_id])["overlap"] is False
    assert np.allclose(state.workspace.features[0], new_vec)

    # Reset restores both overlap and original voiceprint.
    res_reset = state.edit_clip(c1_id, reset=True)
    assert res_reset["clip"]["overlap"] is True
    assert np.allclose(state.workspace.features[0], _unit([1, 0, 0, 0]))


def test_compute_batch_skips_missing_analysis_without_caching_too_short(tmp_path: Path) -> None:
    from avoc.edit_features import compute_batch, load_cached

    written = compute_batch(
        tmp_path,
        [{"id": "clip-1", "analysis": str(tmp_path / "missing.wav"), "start": 0.0, "end": 2.0}],
        ("redimnet2-b6",),
        "redimnet2-b6",
        "cpu",
    )
    assert written == 0
    assert load_cached(tmp_path, "clip-1", 0.0, 2.0, ("redimnet2-b6",), "redimnet2-b6") is None
