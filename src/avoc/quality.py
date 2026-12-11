"""The "low quality" hint: how likely a clip is too noisy for a clean dataset (loud background, two
people at once).

**Features.** WavLM-large (a general speech model, from torchaudio) reads each clip of the 16 kHz
separated vocals. For transformer layers 4, 6 and 8, the mean and the spread over time of each
number are kept: 6144 numbers per clip. They are computed once per episode and cached in
`quality/` next to the voiceprints. Clips shorter than the voiceprint minimum get none.

**Model.** One logistic regression for all characters together: clips labeled as a character are
"clean", the ones marked "low quality" are "low". Measured on usagi's 7 characters, pooling all
characters scored 0.914 ranking accuracy, one model per character only 0.815
(`out/quality-probe/FINDINGS.md`).

**Starter weights.** A model trained on other anime (Teio from Uma Musume, 1,245 usagi labels of
three seasons) is downloaded once. Teio's model alone scored 0.909 on usagi with no usagi labels;
the version history and scores are on the Hugging Face page (`STARTER_REPO`). With labels, the
weights are trained starting from it and held back toward it (instead of toward zero), so the hint
works from the first label and fits the anime more as labels grow. Without the starter, the hint
waits for `MIN_EACH` clean and low clips.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avoc.project import digest, load_episode, read_json, write_json

LAYERS = (4, 6, 8)
"""WavLM-large transformer layers used. Layers 3 to 8 all did about as well."""

STRENGTH = 0.02
"""Regularization strength (scikit-learn's `C`). Picked offline; 0.002 to 0.2 barely differ."""

MIN_EACH = 10
"""Without starter weights, the hint starts once this many clips are labeled clean and this many
low."""

HINT = 0.5
"""A clip whose chance of being low quality is at least this shows the hint. On usagi (out of fold,
Teio starter and 200 labels), 0.5 caught 83% of the low clips and wrongly flagged 12% of the clean
ones."""

SET_ASIDE = 0.9
"""An unlabeled clip at least this likely to be low quality is moved to the Skipped list. Measured
as for `HINT`: 75% of the low clips caught, 4% of the clean ones wrongly flagged."""

STARTER_REPO = "RainbowZL/avoc-quality-starter"
STARTER_FILE = "quality-starter-v2.npz"
STARTER_SHA256 = "032cbd41ebf2cb3e568ce0875d609155ac39e7c9d4ec3e8a3d83834b5b063df6"
"""Where the starter weights are downloaded from (Hugging Face), and the file's SHA-256. A new
version gets a new file name, so a cached old file is never taken for it."""

FOLDER = "quality"
MIL_FILE = "mil_windows.npz"
MIL_WINDOW_FRAMES = 20
"""0.40 s window at WavLM's 50 Hz frame rate."""
MIL_STRIDE_FRAMES = 10
"""0.20 s hop between consecutive local windows."""
MIL_MAX_WINDOWS = 16
"""Cap windows per clip by widening the stride on very long lines, bounding disk and RAM."""
MIL_TAU = 2.0
"""LogSumExp temperature for end-to-end Multiple Instance Learning."""
MIL_STRENGTH = 0.02
"""L2 regularization strength for the end-to-end 3072-dim window-mean MIL model."""


@dataclass(frozen=True)
class Starter:
    """Weights in the space of features scaled by `mean` and `scale`."""

    mean: Any
    scale: Any
    weights: Any
    offset: float


@dataclass(frozen=True)
class MILModel:
    """End-to-end window-mean Multiple Instance Learning quality model."""

    mean: Any
    scale: Any
    weights: Any
    offset: float
    temperature: float = MIL_TAU


@dataclass(frozen=True)
class MILWindows:
    """Packed ragged window-mean features (`float16`, width 3072) for a sequence of clips.

    Clip `i` owns rows `offsets[i] : offsets[i + 1]` in `data`.
    """

    data: Any
    offsets: Any

    def __len__(self) -> int:
        return max(0, len(self.offsets) - 1)

    def subset(self, indices: list[int]) -> MILWindows:
        """Return a packed `MILWindows` containing only the requested clip indices."""
        import numpy as np

        if not indices:
            width = self.data.shape[1] if self.data.ndim == 2 else 1024 * len(LAYERS)
            return MILWindows(
                np.empty((0, width), dtype=self.data.dtype),
                np.zeros(1, dtype=np.int32),
            )
        parts = [self.data[int(self.offsets[i]) : int(self.offsets[i + 1])] for i in indices]
        lens = np.array([len(p) for p in parts], dtype=np.int32)
        offsets = np.concatenate([np.zeros(1, dtype=np.int32), np.cumsum(lens, dtype=np.int32)])
        return MILWindows(np.vstack(parts), offsets)


def _signature(directory: Path) -> dict[str, str]:
    from avoc.embeddings.extract import MIN_SECONDS

    episode, _ = load_episode(directory)
    return {
        "model": "torchaudio WAVLM_LARGE",
        "layers": ",".join(map(str, LAYERS)),
        "segments_sha256": digest(directory / "segments.json"),
        "analysis_sha256": digest(Path(episode["analysis"])),
        "min_seconds": f"{MIN_SECONDS:.3f}",
    }


def cached(directory: Path) -> bool:
    signature = directory / FOLDER / "cache.json"
    return signature.exists() and read_json(signature) == _signature(directory)


def extract_wavlm_features(
    model: Any,
    chunks: list[Any],
    device: str = "cpu",
    report: Any = None,
) -> list[Any]:
    """Extract pooled WavLM-large features for a list of 16 kHz mono float32 waveforms.

    `torchaudio`'s `WAVLM_LARGE` forbids `attention_mask` (`lengths`), so clips are processed
    without zero-padding distortion under `torch.inference_mode()` and CUDA float16 autocast
    (matching the float16 cache).
    """
    import contextlib

    import numpy as np
    import torch

    if not chunks:
        return []
    results: list[Any] = []
    autocast_ctx = (
        torch.autocast("cuda", dtype=torch.float16)
        if device == "cuda"
        else contextlib.nullcontext()
    )
    with torch.inference_mode():
        for i, chunk in enumerate(chunks):
            arr = np.asarray(chunk, dtype=np.float32)
            # WavLM-large expects each clip scaled to mean 0 and spread 1.
            normed = (arr - arr.mean()) / (arr.std() + 1e-7)
            wave = torch.from_numpy(normed).unsqueeze(0).to(device)
            with autocast_ctx:
                layers, _ = model.extract_features(wave, num_layers=max(LAYERS))
            valid = layers[0].shape[1]
            corr = 1 if valid > 1 else 0
            parts = []
            for layer in LAYERS:
                frames = layers[layer - 1][0].float()
                parts += [frames.mean(0), frames.std(0, correction=corr)]
            results.append(torch.cat(parts).cpu().numpy())
            if report and (i == 0 or (i + 1) % 200 == 0):
                report(i + 1, len(chunks))
    return results


def extract_wavlm_windows(
    model: Any,
    chunks: list[Any],
    device: str = "cpu",
    *,
    window_frames: int = 25,
    stride_frames: int = 12,
) -> list[tuple[Any, Any]]:
    """Extract both global and sliding-window (0.5 s) WavLM-large features in one forward pass.

    WavLM runs at 50 frames/s (20 ms/frame), so `window_frames=25` covers 0.5 s with a 0.24 s
    stride. Each window produces a 6144-dim `(mean, std)` vector in the exact same space as the
    global clip vector, so existing `Starter` weights score transient bursts, explosions, and brief
    overlapping speech zero-shot without diluting them across a long clean utterance.

    Returns a list of `(global_vec, window_matrix)` pairs, where `window_matrix` has shape
    `(num_windows, 6144)`.
    """
    import contextlib

    import numpy as np
    import torch

    if not chunks:
        return []
    results: list[tuple[Any, Any]] = []
    autocast_ctx = (
        torch.autocast("cuda", dtype=torch.float16)
        if device == "cuda"
        else contextlib.nullcontext()
    )
    with torch.inference_mode():
        for chunk in chunks:
            arr = np.asarray(chunk, dtype=np.float32)
            normed = (arr - arr.mean()) / (arr.std() + 1e-7)
            wave = torch.from_numpy(normed).unsqueeze(0).to(device)
            with autocast_ctx:
                layers, _ = model.extract_features(wave, num_layers=max(LAYERS))
            valid = layers[0].shape[1]
            corr = 1 if valid > 1 else 0
            layer_frames = [layers[layer - 1][0].float() for layer in LAYERS]
            global_vec = (
                torch.cat([t for f in layer_frames for t in (f.mean(0), f.std(0, correction=corr))])
                .cpu()
                .numpy()
            )
            if valid <= window_frames:
                win_mat = global_vec[None, :]
            else:
                starts = list(range(0, valid - window_frames + 1, max(1, stride_frames)))
                if starts[-1] + window_frames < valid:
                    starts.append(valid - window_frames)
                win_vecs = []
                for ws_f in starts:
                    we_f = ws_f + window_frames
                    w_parts = [
                        t
                        for f in layer_frames
                        for t in (f[ws_f:we_f].mean(0), f[ws_f:we_f].std(0, correction=1))
                    ]
                    win_vecs.append(torch.cat(w_parts).cpu().numpy())
                win_mat = np.stack(win_vecs, axis=0)
            results.append((global_vec, win_mat))
    return results


def mil_chances(
    global_and_windows: list[tuple[Any, Any]],
    model: Starter,
    *,
    temperature: float = 2.0,
    mil_weight: float = 0.5,
) -> Any:
    """Score clips by blending global quality logits with LogSumExp smooth-max over 0.5 s windows.

    Because any contaminated window drives the smooth-max upward, transient explosions or brief
    overlapping speech at the edge of an otherwise clean line are caught instead of diluted.
    """
    import numpy as np
    from scipy.special import expit, logsumexp

    if not global_and_windows:
        return np.empty(0, dtype=np.float64)
    mean = model.mean.astype(np.float64)
    scale = model.scale.astype(np.float64)
    weights = model.weights.astype(np.float64)
    offset = float(model.offset)
    tau = max(1e-3, float(temperature))

    scores = np.empty(len(global_and_windows), dtype=np.float64)
    for i, (g_vec, w_mat) in enumerate(global_and_windows):
        g_z = (np.asarray(g_vec, dtype=np.float64) - mean) / scale
        g_logit = float(g_z @ weights + offset)
        if len(w_mat) <= 1 or mil_weight <= 0.0:
            scores[i] = g_logit
            continue
        w_z = (np.asarray(w_mat, dtype=np.float64) - mean) / scale
        w_logits = w_z @ weights + offset
        # LogSumExp smooth-max: approaches max(w_logits) as tau grows, equals mean as tau -> 0.
        mil_logit = float((logsumexp(tau * w_logits) - np.log(len(w_logits))) / tau)
        scores[i] = (1.0 - mil_weight) * g_logit + mil_weight * mil_logit
    return expit(scores)


def extract_wavlm_with_mil(
    model: Any,
    chunks: list[Any],
    device: str = "cpu",
    report: Any = None,
    *,
    window_frames: int = MIL_WINDOW_FRAMES,
    stride_frames: int = MIL_STRIDE_FRAMES,
    max_windows: int = MIL_MAX_WINDOWS,
) -> tuple[list[Any], MILWindows]:
    """Extract global 6144-dim `(mean, std)` vectors and packed 3072-dim window-mean MIL features
    in one WavLM-large forward pass.

    Dropping per-window `std` eliminates short-window variance mismatch against global features and
    cuts local-window storage in half while preserving full sensitivity to transient bursts and
    brief overlapping speech.
    """
    import contextlib

    import numpy as np
    import torch

    win_width = 1024 * len(LAYERS)
    if not chunks:
        return [], MILWindows(
            np.empty((0, win_width), dtype=np.float16), np.zeros(1, dtype=np.int32)
        )
    global_vecs: list[Any] = []
    win_parts: list[Any] = []
    counts: list[int] = []
    autocast_ctx = (
        torch.autocast("cuda", dtype=torch.float16)
        if device == "cuda"
        else contextlib.nullcontext()
    )
    with torch.inference_mode():
        for i, chunk in enumerate(chunks):
            arr = np.asarray(chunk, dtype=np.float32)
            normed = (arr - arr.mean()) / (arr.std() + 1e-7)
            wave = torch.from_numpy(normed).unsqueeze(0).to(device)
            with autocast_ctx:
                layers, _ = model.extract_features(wave, num_layers=max(LAYERS))
            valid = layers[0].shape[1]
            corr = 1 if valid > 1 else 0
            layer_frames = [layers[layer - 1][0].float() for layer in LAYERS]
            global_vecs.append(
                torch.cat([t for f in layer_frames for t in (f.mean(0), f.std(0, correction=corr))])
                .cpu()
                .numpy()
            )
            if valid <= window_frames:
                wm = torch.cat([f.mean(0) for f in layer_frames]).cpu().numpy()[None, :]
            else:
                span = valid - window_frames
                step = max(1, stride_frames)
                if span // step + 1 > max_windows:
                    step = max(1, (span + max_windows - 2) // (max_windows - 1))
                starts = list(range(0, span + 1, step))
                if starts[-1] < span:
                    starts.append(span)
                wm = np.stack(
                    [
                        torch.cat([f[s : s + window_frames].mean(0) for f in layer_frames])
                        .cpu()
                        .numpy()
                        for s in starts
                    ],
                    axis=0,
                )
            win_parts.append(wm.astype(np.float16))
            counts.append(len(wm))
            if report and (i == 0 or (i + 1) % 200 == 0):
                report(i + 1, len(chunks))
    offsets = np.concatenate(
        [np.zeros(1, dtype=np.int32), np.cumsum(np.array(counts, dtype=np.int32), dtype=np.int32)]
    )
    return global_vecs, MILWindows(np.vstack(win_parts), offsets)


def compute(directory: Path, device: str = "cpu", report: Any = None) -> int:
    """Compute and cache one episode's global and local-window MIL features."""
    import numpy as np
    import soundfile as sf
    import torchaudio

    from avoc.embeddings.extract import MIN_SECONDS

    episode, rows = load_episode(directory)
    audio, rate = sf.read(episode["analysis"], dtype="float32", always_2d=True)
    if rate != 16000:
        raise ValueError(f"{episode['analysis']} is {rate} Hz, not 16000 Hz")
    mono = audio[:, 0]
    picked = [r for r in rows if r["end"] - r["start"] >= MIN_SECONDS]
    ids = [r["id"] for r in picked]
    chunks = [mono[int(r["start"] * rate) : int(r["end"] * rate)] for r in picked]
    if chunks:
        model: Any = torchaudio.pipelines.WAVLM_LARGE.get_model().to(device).eval()
        vectors, windows = extract_wavlm_with_mil(model, chunks, device=device, report=report)
    else:
        vectors = []
        windows = MILWindows(
            np.empty((0, 1024 * len(LAYERS)), dtype=np.float16), np.zeros(1, dtype=np.int32)
        )
    folder = directory / FOLDER
    folder.mkdir(exist_ok=True)
    width = 2 * 1024 * len(LAYERS)
    matrix = np.array(vectors, dtype=np.float16) if vectors else np.empty((0, width), np.float16)
    np.save(folder / "vectors.npy", matrix)
    np.savez_compressed(folder / MIL_FILE, data=windows.data, offsets=windows.offsets)
    write_json(folder / "ids.json", ids)
    write_json(folder / "cache.json", _signature(directory))
    return len(ids)


def load_windows(directory: Path) -> MILWindows | None:
    """One episode's cached local-window MIL features, or None if missing or out of date."""
    import numpy as np

    if not cached(directory):
        return None
    folder = directory / FOLDER
    mil_path = folder / MIL_FILE
    if not mil_path.is_file():
        return None
    ids = read_json(folder / "ids.json")
    z = np.load(mil_path, allow_pickle=False)
    windows = MILWindows(z["data"], z["offsets"])
    return windows if len(windows) == len(ids) else None


def load(directory: Path) -> tuple[list[str], Any] | None:
    """One episode's cached clip IDs and features (float16), or None if missing or out of date."""
    import numpy as np

    if not cached(directory):
        return None
    folder = directory / FOLDER
    ids = read_json(folder / "ids.json")
    vectors = np.load(folder / "vectors.npy", allow_pickle=False)
    return (ids, vectors) if len(ids) == len(vectors) else None


def starter_path() -> Path | None:
    """The starter weights file, downloaded once into the Hugging Face cache. None if it cannot be
    downloaded (for example, offline) or does not match its hash; the hint then waits for labels."""
    try:
        from huggingface_hub import hf_hub_download

        path = Path(hf_hub_download(STARTER_REPO, STARTER_FILE))
    except Exception:
        return None
    if hashlib.sha256(path.read_bytes()).hexdigest() != STARTER_SHA256:
        return None
    return path


def read_starter(path: Path | None) -> Starter | None:
    import numpy as np

    if path is None:
        return None
    z = np.load(path, allow_pickle=False)
    return Starter(z["mean"], z["scale"], z["weights"], float(z["offset"]))


def save_starter(path: Path, starter: Starter) -> None:
    import numpy as np

    np.savez(
        path,
        mean=starter.mean.astype(np.float32),
        scale=starter.scale.astype(np.float32),
        weights=starter.weights.astype(np.float32),
        offset=np.float32(starter.offset),
        layers=np.array(LAYERS),
    )


def fit(
    features: Any,
    low: Any,
    starter: Starter | None = None,
    start: Starter | None = None,
) -> Starter:
    """Train the logistic regression. `low[i]` is True for a low-quality clip. Clean and low clips
    weigh the same in total (as scikit-learn's `class_weight="balanced"`). The weights and the
    offset are held back toward the starter's (or toward zero with no starter) by
    `(|w - w0|**2 + (b - b0)**2) / (2 * STRENGTH)`,
    and the features are scaled as the starter's were (or by these clips with no starter).
    `start` optionally provides a warm-start point for the optimizer without changing the prior."""
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import expit

    x = np.asarray(features, dtype=np.float64)
    y = np.asarray(low, dtype=np.float64)
    if starter is None:
        mean, scale = x.mean(0), x.std(0)
        scale[scale == 0] = 1.0
        w0, b0 = np.zeros(x.shape[1]), 0.0
    else:
        mean, scale = starter.mean.astype(np.float64), starter.scale.astype(np.float64)
        w0, b0 = starter.weights.astype(np.float64), starter.offset
    z = (x - mean) / scale
    count, width = z.shape
    weight = np.where(y == 1, count / (2 * max(y.sum(), 1)), count / (2 * max(count - y.sum(), 1)))

    # When there are far fewer labels than features, solve the exact equivalent problem in the
    # n-dimensional row span of Z (w = w0 + Z.T @ alpha), shrinking L-BFGS from D to n variables.
    if count > 0 and count * 2 < width:
        gram = z @ z.T
        base_score = z @ w0
        init_b = (
            float(start.offset)
            if start is not None and starter is not None and len(start.weights) == width
            else b0
        )

        def dual_loss(theta: Any) -> tuple[float, Any]:
            alpha, b = theta[:-1], theta[-1]
            k_alpha = gram @ alpha
            score = base_score + k_alpha + b
            each = np.logaddexp(0.0, score) - y * score
            p = expit(score)
            grad = weight * (p - y)
            value = (weight * each).sum() + (float(alpha @ k_alpha) + (b - b0) ** 2) / (
                2 * STRENGTH
            )
            grad_alpha = gram @ (grad + alpha / STRENGTH)
            grad_b = grad.sum() + (b - b0) / STRENGTH
            return value, np.append(grad_alpha, grad_b)

        init = np.zeros(count + 1, dtype=np.float64)
        init[-1] = init_b
        found = minimize(
            dual_loss,
            init,
            jac=True,
            method="L-BFGS-B",
            options={"maxiter": 500, "ftol": 1e-12, "gtol": 1e-7},
        )
        w = w0 + z.T @ found.x[:-1]
        return Starter(mean, scale, w, float(found.x[-1]))

    init_w, init_b = w0, b0
    if start is not None and starter is not None and len(start.weights) == width:
        init_w, init_b = start.weights.astype(np.float64), float(start.offset)

    def loss(theta: Any) -> tuple[float, Any]:
        w, b = theta[:-1], theta[-1]
        score = z @ w + b
        # log(1 + e^s) - y*s, written to stay finite for large scores.
        each = np.logaddexp(0.0, score) - y * score
        p = expit(score)
        grad = weight * (p - y)
        # The offset is held back too: with clips of one kind only, it would run off to infinity.
        value = (weight * each).sum() + (((w - w0) ** 2).sum() + (b - b0) ** 2) / (2 * STRENGTH)
        return value, np.append(z.T @ grad + (w - w0) / STRENGTH, grad.sum() + (b - b0) / STRENGTH)

    found = minimize(
        loss, np.append(init_w, init_b), jac=True, method="L-BFGS-B", options={"maxiter": 500}
    )
    return Starter(mean, scale, found.x[:-1], float(found.x[-1]))


def logits(model: Starter, features: Any, chunk: int = 2048) -> Any:
    """Raw log-odds that each clip is low quality, computed a block at a time to keep memory low."""
    import numpy as np

    w = (model.weights / model.scale).astype(np.float32)
    b = float(model.offset) - float(model.mean / model.scale @ model.weights)
    out = np.empty(len(features), dtype=np.float64)
    for at in range(0, len(features), chunk):
        out[at : at + chunk] = np.asarray(features[at : at + chunk], dtype=np.float32) @ w + b
    return out


def chances(model: Starter, features: Any, chunk: int = 2048) -> Any:
    """The chance that each clip is low quality, computed a block at a time to keep memory low."""
    from scipy.special import expit

    return expit(logits(model, features, chunk=chunk))


def fit_mil(
    windows: MILWindows,
    low: Any,
    *,
    tau: float = MIL_TAU,
    strength: float = MIL_STRENGTH,
    starter: MILModel | None = None,
    start: MILModel | None = None,
    maxiter: int = 300,
) -> MILModel:
    """Train an end-to-end window-mean MIL logistic regression with LogSumExp inside the loss.

    Training directly on the clip-level LogSumExp smooth-max eliminates the Jensen's-inequality
    threshold shift while focusing gradients on the most contaminated 0.4 s windows of low-quality
    clips and suppressing false alarms on loud clean breaths or fricatives. Fully vectorized via
    `reduceat` + single BLAS matrix-vector products for millisecond-scale online retraining.
    When `starter` is provided, weights are regularized toward `starter` for cross-anime cold start.
    """
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import expit

    y = np.asarray(low, dtype=np.float64)
    n = len(y)
    if n == 0 or len(windows) != n:
        raise ValueError("windows and low labels must be non-empty and have the same length")
    x = np.asarray(windows.data, dtype=np.float64)
    offsets = np.asarray(windows.offsets, dtype=np.int64)
    starts = offsets[:-1]
    lens = np.maximum(offsets[1:] - starts, 1)
    log_lens = np.log(lens.astype(np.float64))

    if starter is not None and len(starter.weights) == x.shape[1]:
        mean = np.asarray(starter.mean, dtype=np.float64)
        scale = np.asarray(starter.scale, dtype=np.float64)
        w0 = np.asarray(starter.weights, dtype=np.float64)
        b0 = float(starter.offset)
    else:
        mean = x.mean(axis=0)
        scale = x.std(axis=0)
        scale[scale == 0.0] = 1.0
        w0 = np.zeros(x.shape[1], dtype=np.float64)
        b0 = 0.0
    z = (x - mean) / scale
    width = z.shape[1]

    pos = float(y.sum())
    neg = float(n - pos)
    weight = np.where(y > 0.5, 0.5 / max(1.0, pos), 0.5 / max(1.0, neg)) * n
    t = max(1e-3, float(tau))

    if start is not None and len(start.weights) == width:
        init = np.append(np.asarray(start.weights, dtype=np.float64), float(start.offset))
    else:
        init = np.append(w0, b0)

    def loss(theta: Any) -> tuple[float, Any]:
        w, b = theta[:-1], float(theta[-1])
        s_flat = z @ w + b
        ts = t * s_flat
        m_clip = np.maximum.reduceat(ts, starts)
        exp_s = np.exp(ts - np.repeat(m_clip, lens))
        sum_exp = np.add.reduceat(exp_s, starts)
        s_clip = (m_clip + np.log(sum_exp) - log_lens) / t
        att = exp_s / np.repeat(sum_exp, lens)

        each = np.logaddexp(0.0, s_clip) - y * s_clip
        grad_s = weight * (expit(s_clip) - y)
        dw = w - w0
        db = b - b0
        value = float((weight * each).sum()) + (float((dw * dw).sum()) + db * db) / (2.0 * strength)
        grad_w = z.T @ (att * np.repeat(grad_s, lens)) + dw / strength
        grad_b = float(grad_s.sum()) + db / strength
        return value, np.append(grad_w, grad_b)

    found = minimize(
        loss, init, jac=True, method="L-BFGS-B", options={"maxiter": maxiter, "gtol": 1e-6}
    )
    return MILModel(mean, scale, found.x[:-1], float(found.x[-1]), temperature=t)


def calibrate(
    features: Any,
    low: Any,
    *,
    starter: Starter | None = None,
    windows: MILWindows | None = None,
    full_model: Starter | None = None,
    full_mil: MILModel | None = None,
    mil_starter: MILModel | None = None,
    folds: int = 5,
) -> tuple[float, float]:
    """Fit out-of-fold Platt scaling `(a, b)` so `expit(a * logit + b)` is a calibrated posterior.

    Both `fit` and `fit_mil` train with balanced class weights (an artificial 50/50 prior) so
    ranking stays sharp on imbalanced anime, which inflates raw logits when true low-quality clips
    are a minority (typically 15%–30%). Calibrating `(a, b)` on stratified out-of-fold logits
    corrects both the prior shift and logit overconfidence automatically per workspace.
    """
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import expit

    y = np.asarray(low, dtype=np.float64)
    n = len(y)
    if n < 10:
        return (1.0, 0.0)
    n_low = int(y.sum())
    n_clean = n - n_low
    # Beta(2.5, 7.5) prior (mean 25%) smoothly converges to the workspace's empirical low rate.
    pi = (n_low + 2.5) / (n + 10.0)
    b_prior = float(np.log(pi / (1.0 - pi)))
    min_class = min(n_low, n_clean)
    if min_class < 5:
        return (1.0, b_prior)

    x = np.asarray(features, dtype=np.float64)
    k = min(folds, min_class)
    # Deterministic stratified round-robin folds (no sklearn dependency needed).
    fold_id = np.empty(n, dtype=np.int32)
    for cls in (0, 1):
        idx = np.flatnonzero((y > 0.5) == bool(cls))
        fold_id[idx] = np.arange(len(idx)) % k

    use_mil = windows is not None and len(windows) == n
    fold_mil_min = max(2, (MIN_EACH * (k - 1)) // k)
    oof_s = np.empty(n, dtype=np.float64)
    for f in range(k):
        te = np.flatnonzero(fold_id == f)
        tr = np.flatnonzero(fold_id != f)
        m = fit(x[tr], y[tr], starter=starter, start=full_model)
        g = logits(m, x[te])
        if use_mil and windows is not None:
            tr_low = int(y[tr].sum())
            tr_clean = len(tr) - tr_low
            if min(tr_low, tr_clean) >= fold_mil_min:
                mm = fit_mil(
                    windows.subset(tr.tolist()),
                    y[tr],
                    starter=mil_starter,
                    maxiter=80,
                )
                g = 0.5 * g + 0.5 * mil_scores(mm, windows.subset(te.tolist()))
        oof_s[te] = g

    def nll(ab: Any) -> tuple[float, Any]:
        a, b = float(ab[0]), float(ab[1])
        s = a * oof_s + b
        each = np.logaddexp(0.0, s) - y * s
        p = expit(s)
        diff = (p - y) / n
        reg = 0.05
        val = float(each.mean()) + reg * ((a - 1.0) ** 2 + (b - b_prior) ** 2)
        grad_a = float(np.dot(diff, oof_s)) + 2.0 * reg * (a - 1.0)
        grad_b = float(diff.sum()) + 2.0 * reg * (b - b_prior)
        return val, np.array([grad_a, grad_b], dtype=np.float64)

    res = minimize(
        nll,
        np.array([1.0, b_prior], dtype=np.float64),
        jac=True,
        method="L-BFGS-B",
        bounds=[(0.2, 2.0), (-5.0, 5.0)],
    )
    return (float(res.x[0]), float(res.x[1]))


def mil_scores(model: MILModel, windows: MILWindows) -> Any:
    """Vectorized clip-level LogSumExp logits from a trained `MILModel`."""
    import numpy as np

    if len(windows) == 0:
        return np.empty(0, dtype=np.float64)
    w = (model.weights / model.scale).astype(np.float32)
    b = float(model.offset) - float(model.mean / model.scale @ model.weights)
    s_flat = (np.asarray(windows.data, dtype=np.float32) @ w + b).astype(np.float64)
    offsets = np.asarray(windows.offsets, dtype=np.int64)
    starts = offsets[:-1]
    lens = np.maximum(offsets[1:] - starts, 1)
    t = max(1e-3, float(model.temperature))
    ts = t * s_flat
    m_clip = np.maximum.reduceat(ts, starts)
    sum_exp = np.add.reduceat(np.exp(ts - np.repeat(m_clip, lens)), starts)
    return (m_clip + np.log(sum_exp) - np.log(lens.astype(np.float64))) / t
