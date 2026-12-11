"""The "low quality" hint's model: training, chances, and the starter weights as a prior."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from avoc.quality import chances, fit, read_starter, save_starter


def _clips(count: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Low clips sit higher on the first feature; the second is noise."""
    rng = np.random.default_rng(seed)
    low = rng.random(count) < 0.3
    x = rng.normal(size=(count, 2))
    x[:, 0] += 3 * low
    return x, low


def test_the_hint_ranks_low_clips_first() -> None:
    x, low = _clips(400, 0)
    model = fit(x, low)
    p = chances(model, x)
    assert p[low].mean() > 0.5 > p[~low].mean() + 0.1


def test_few_labels_stay_close_to_the_starter(tmp_path: Path) -> None:
    x, low = _clips(400, 1)
    starter = fit(x, low)
    save_starter(tmp_path / "starter.npz", starter)
    loaded = read_starter(tmp_path / "starter.npz")
    assert loaded is not None
    np.testing.assert_allclose(loaded.weights, starter.weights, rtol=1e-5)
    # Three clean clips, no low one: alone they say nothing about low quality, but with the starter
    # the hint still points the same way.
    few = fit(x[~low][:3], np.zeros(3, bool), loaded)
    assert few.weights[0] > 0.5 * loaded.weights[0]
    p = chances(few, x)
    assert p[low].mean() > p[~low].mean() + 0.3


def test_chances_handles_extreme_scores_without_overflow() -> None:
    from avoc.quality import Starter

    model = Starter(np.zeros(2), np.ones(2), np.array([1000.0, 0.0]), 0.0)
    x = np.array([[-10.0, 0.0], [10.0, 0.0]], dtype=np.float32)
    p = chances(model, x)
    assert np.all(np.isfinite(p))
    assert p[0] == 0.0 and p[1] == 1.0


def test_dual_solver_matches_primal_when_features_outnumber_labels() -> None:
    from avoc.quality import STRENGTH, Starter

    rng = np.random.default_rng(7)
    n, d = 24, 160
    x = rng.normal(size=(n, d))
    low = rng.random(n) < 0.4
    x[low, 0] += 2.0
    starter = Starter(np.zeros(d), np.ones(d), rng.normal(scale=0.05, size=d), -0.1)
    # Dual path runs because 2 * n < d.
    dual = fit(x, low, starter)
    # Verify primal KKT optimality condition: Z.T @ (weight * (p - y)) + (w - w0) / STRENGTH == 0.
    z = (x - starter.mean) / starter.scale
    y = low.astype(np.float64)
    weight = np.where(y == 1, n / (2 * max(y.sum(), 1)), n / (2 * max(n - y.sum(), 1)))
    p = 1.0 / (1.0 + np.exp(-(z @ dual.weights + dual.offset)))
    grad = weight * (p - y)
    kkt_w = z.T @ grad + (dual.weights - starter.weights) / STRENGTH
    kkt_b = grad.sum() + (dual.offset - starter.offset) / STRENGTH
    assert np.max(np.abs(kkt_w)) < 1e-4
    assert abs(kkt_b) < 1e-4
    # Warm-starting from the fitted model lands on the same optimum.
    warm = fit(x, low, starter, start=dual)
    np.testing.assert_allclose(warm.weights, dual.weights, atol=1e-4)
    assert warm.offset == pytest.approx(dual.offset, abs=1e-4)


def test_batched_wavlm_extraction_matches_single_clip_processing() -> None:
    import torch

    from avoc.quality import LAYERS, extract_wavlm_features

    class DummyWavLM:
        def extract_features(
            self, wave: torch.Tensor, lengths: torch.Tensor | None = None, num_layers: int = 8
        ) -> tuple[list[torch.Tensor], torch.Tensor | None]:
            # Downsample by 4 into frame features that depend only on each frame's samples.
            b, t = wave.shape
            frames = t // 4
            trimmed = wave[:, : frames * 4].reshape(b, frames, 4)
            layers = [trimmed * (k + 1) for k in range(num_layers)]
            out_lens = lengths // 4 if lengths is not None else None
            return layers, out_lens

    rng = np.random.default_rng(11)
    chunks = [rng.normal(size=n).astype(np.float32) for n in (120, 48, 84, 200)]
    model = DummyWavLM()
    batched = extract_wavlm_features(model, chunks, device="cpu")
    for vec, chunk in zip(batched, chunks, strict=True):
        single = extract_wavlm_features(model, [chunk], device="cpu")[0]
        assert vec.shape == (2 * 4 * len(LAYERS),)
        np.testing.assert_allclose(vec, single, atol=1e-5)
