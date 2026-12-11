"""Unit tests for the frontier algorithm modules:
- Dual hybrid linear+RBF kernel softmax, sparse kNN+scene graph diffusion, and temperature scaling
- Active learning information-gain ranking and fused mutual-kNN graph clustering
- Acoustic valley turn splitting and VAD-assisted boundary tightening
- Sliding-window Multiple Instance Learning (MIL) quality scoring
- Orthogonal text and visual speaker signals
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from avoc.active import active_learning_order, cluster_mutual_knn
from avoc.labels import OTHER
from avoc.model import (
    build_affinity_graph,
    calibrate_temperature,
    diffuse_scores,
    fit_kernel,
    train_and_predict,
)
from avoc.quality import (
    MILWindows,
    Starter,
    extract_wavlm_windows,
    fit_mil,
    mil_chances,
    mil_scores,
)
from avoc.signals import extract_text_cues, text_prior_logits, visual_scene_edges
from avoc.stages.trim import split_turn_acoustically, voice_span


def _unit_cluster(rng: np.random.Generator, center: np.ndarray, n: int, noise: float = 0.08):
    pts = center + rng.normal(0.0, noise, size=(n, len(center)))
    pts /= np.linalg.norm(pts, axis=1, keepdims=True)
    return pts.astype(np.float32)


def test_kernel_softmax_separates_bimodal_character_surrounded_by_other() -> None:
    """One target character with two distinct mood sub-clusters (+x and -x) while OTHER sits at +y:
    linear softmax cannot separate both moods simultaneously, whereas the hybrid RBF-cosine kernel
    achieves near-perfect separation."""
    rng = np.random.default_rng(0)
    d = 16
    e0 = np.zeros(d)
    e0[0] = 1.0
    e1 = np.zeros(d)
    e1[1] = 1.0
    pos_calm = _unit_cluster(rng, e0, 15, noise=0.06)
    pos_shout = _unit_cluster(rng, -e0, 15, noise=0.06)
    neg_other = _unit_cluster(rng, e1, 20, noise=0.06)
    feats = np.vstack([pos_calm, pos_shout, neg_other])

    rows = list(range(len(feats)))
    choices = np.zeros((len(feats), 2), dtype=bool)
    choices[:30, 0] = True
    choices[30:, 1] = True

    scores = fit_kernel(feats, rows, choices, lam=0.01, gamma=3.0, rbf_weight=0.7)
    preds = np.argmax(scores, axis=1)
    assert (preds[:30] == 0).all()
    assert (preds[30:] == 1).all()


def test_graph_diffusion_rescues_ambiguous_clip_connected_to_target_cluster() -> None:
    rng = np.random.default_rng(1)
    d = 32
    c_a = np.zeros(d)
    c_a[0] = 1.0
    c_b = np.zeros(d)
    c_b[1] = 1.0
    cluster_a = _unit_cluster(rng, c_a, 25, noise=0.05)
    cluster_b = _unit_cluster(rng, c_b, 25, noise=0.05)
    feats = np.vstack([cluster_a, cluster_b])

    graph = build_affinity_graph(feats, scene_edges=[(0, 24)], k=10)
    # Give node 24 (in cluster A) a noisy raw score leaning B; diffusion should flip it back.
    raw = np.zeros((len(feats), 2), dtype=np.float64)
    raw[:24, 0] = 3.0
    raw[24, 1] = 0.2
    raw[25:, 1] = 3.0
    diffused = diffuse_scores(raw, graph, alpha=0.4, steps=10)
    assert diffused[24, 0] > diffused[24, 1]


def test_calibrate_temperature_returns_positive_finite_scale() -> None:
    rng = np.random.default_rng(2)
    c_a = np.eye(16)[0]
    c_b = np.eye(16)[1]
    feats = np.vstack([_unit_cluster(rng, c_a, 25, 0.15), _unit_cluster(rng, c_b, 25, 0.15)])
    choices = np.zeros((50, 2), dtype=bool)
    choices[:25, 0] = True
    choices[25:, 1] = True
    temp = calibrate_temperature(feats, choices)
    assert 0.4 <= temp <= 7.0


def test_active_learning_prefers_uncertain_dense_clip_with_diversity() -> None:
    rng = np.random.default_rng(3)
    d = 16
    dense_cluster = _unit_cluster(rng, np.eye(d)[0], 20, noise=0.04)
    isolated = _unit_cluster(rng, np.eye(d)[5], 1, noise=0.01)
    other_cluster = _unit_cluster(rng, np.eye(d)[1], 20, noise=0.04)
    feats = np.vstack([dense_cluster, isolated, other_cluster])
    graph = build_affinity_graph(feats, k=8)

    @dataclass
    class FakeGuess:
        probabilities: tuple[float, ...]

    # Both dense_cluster[0] and isolated[0] are 50/50 uncertain; dense_cluster[1] is 99/1 certain.
    guesses = {i: FakeGuess((0.99, 0.01)) for i in range(len(feats))}
    guesses[0] = FakeGuess((0.5, 0.5))
    guesses[20] = FakeGuess((0.5, 0.5))  # isolated
    guesses[21] = FakeGuess((0.5, 0.5))  # in other_cluster

    ranked = active_learning_order(
        guesses, graph, list(range(len(feats))), limit=2, diversity_penalty=0.5
    )
    top_rows = [r for r, _ in ranked]
    # Dense uncertain clips (0, 21) beat both certain clips and the isolated uncertain clip (20).
    assert set(top_rows) == {0, 21}


def test_cluster_mutual_knn_separates_three_speakers_cleanly() -> None:
    rng = np.random.default_rng(4)
    d = 24
    s0 = _unit_cluster(rng, np.eye(d)[0], 15, noise=0.08)
    s1 = _unit_cluster(rng, np.eye(d)[1], 15, noise=0.08)
    s2 = _unit_cluster(rng, np.eye(d)[2], 15, noise=0.08)
    feats = np.vstack([s0, s1, s2])
    groups = cluster_mutual_knn(feats, list(range(len(feats))), k=10, min_similarity=0.55)
    assert len(groups) == 3
    for g in groups:
        speakers = {r // 15 for r in g}
        assert len(speakers) == 1


def test_split_turn_acoustically_snaps_to_true_silence_valley() -> None:
    rate = 16_000
    t = np.arange(int(4.0 * rate)) / rate
    audio = np.zeros_like(t, dtype=np.float32)
    # Speaker 1 talks 0.2..2.4 s, silence valley 2.4..2.8 s, Speaker 2 talks 2.8..3.8 s.
    # Equal syllable weights put the prior at 2.0 s, but the real valley is around 2.6 s.
    audio[int(0.2 * rate) : int(2.4 * rate)] = 0.2 * np.sin(2 * np.pi * 220 * t[: int(2.2 * rate)])
    audio[int(2.8 * rate) : int(3.8 * rate)] = 0.2 * np.sin(2 * np.pi * 330 * t[: int(1.0 * rate)])
    parts = split_turn_acoustically(audio, rate, 0.0, 4.0, [5.0, 5.0])
    assert len(parts) == 2
    split_t = parts[0][1]
    assert 2.35 <= split_t <= 2.85


def test_voice_span_with_speech_probs_blocks_sfx_outward_snap() -> None:
    rate = 16_000
    # Loud non-speech burst right at the left boundary (0.8..1.2 s), speech inside 1.2..2.5 s.
    audio = np.zeros(int(4.0 * rate), dtype=np.float32)
    t = np.arange(len(audio)) / rate
    audio[int(0.8 * rate) : int(2.5 * rate)] = 0.25 * np.sin(
        2 * np.pi * 300 * t[int(0.8 * rate) : int(2.5 * rate)]
    )
    probs = np.zeros(400, dtype=np.float32)  # 10 ms frames
    probs[120:250] = 0.9  # only 1.2..2.5 s is actual speech
    # Without speech_probs, loud energy at 1.0 s snaps outward below 1.0 s.
    lo_no_vad, _ = voice_span(audio, rate, 1.0, 2.6)
    assert lo_no_vad < 1.0
    # With speech_probs, non-speech energy at 1.0 s does not trigger outward snap.
    lo_vad, _ = voice_span(audio, rate, 1.0, 2.6, speech_probs=probs)
    assert lo_vad >= 1.0


def test_mil_chances_catches_transient_contamination_diluted_by_global_pooling() -> None:
    import torch

    class FakeWavLM:
        def extract_features(self, wave, lengths=None, num_layers=8):
            bsz, samples = wave.shape
            n_frames = max(1, samples // 320)
            # Encode wave amplitude into feature channel 0 so dirty burst spikes cleanly.
            feat = torch.zeros(bsz, n_frames, 4, dtype=torch.float32)
            for b in range(bsz):
                for f in range(n_frames):
                    seg = wave[b, f * 320 : (f + 1) * 320]
                    feat[b, f, 0] = seg.abs().mean()
            out_lens = torch.clamp(lengths // 320, min=1) if lengths is not None else None
            return [feat for _ in range(num_layers)], out_lens

    rate = 16_000
    clean = np.full(int(3.0 * rate), 0.05, dtype=np.float32)
    # 2.5 s clean + 0.5 s loud transient spike at the end.
    dirty = clean.copy()
    dirty[int(2.5 * rate) :] = 2.0
    pairs = extract_wavlm_windows(FakeWavLM(), [clean, dirty], device="cpu")
    width = len(pairs[0][0])
    weights = np.zeros(width, dtype=np.float32)
    weights[0] = 4.0  # mean of channel 0 in layer 4
    model = Starter(
        mean=np.zeros(width, dtype=np.float32),
        scale=np.ones(width, dtype=np.float32),
        weights=weights,
        offset=-2.5,
    )
    scores_global = mil_chances(pairs, model, mil_weight=0.0)
    scores_mil = mil_chances(pairs, model, mil_weight=0.7, temperature=3.0)
    # MIL score separates the transiently contaminated clip much more strongly than global alone.
    assert scores_mil[1] > scores_global[1]
    assert scores_mil[1] > scores_mil[0]


def test_orthogonal_text_and_visual_signals_integrate_with_classifier() -> None:
    @dataclass
    class FakeClip:
        row: int
        episode: str
        scene: int
        start: float
        text: str

    cues = extract_text_cues("俺は絶対に負けないだぜ！")
    assert "fp_ore" in cues and "end_masculine" in cues

    clips = [
        FakeClip(i, "ep01", 0, float(i), "俺は行くぜ" if i < 12 else "私が行きますわよ")
        for i in range(24)
    ]
    answers = {i: frozenset({"A"}) for i in range(10)} | {
        i: frozenset({OTHER}) for i in range(12, 22)
    }
    priors = text_prior_logits(
        clips,
        24,
        ("A", OTHER),
        answers,
        target_aliases={"A": ("ルディ",)},
    )
    # Unlabeled clip 10 says "俺は行くぜ" -> positive log-prior for A.
    assert priors[10, 0] > priors[10, 1]
    # Unlabeled clip 22 says "私が行きますわよ" -> positive log-prior for OTHER.
    assert priors[22, 1] > priors[22, 0]

    # Visual scene edges link clips with matching appearance and active motion.
    v_same = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    v_diff = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    edges = visual_scene_edges(
        clips[:3],
        {0: (v_same, 0.05), 1: (v_same, 0.04), 2: (v_diff, 0.05)},
    )
    assert edges == [(0, 1)]

    # End-to-end composition in train_and_predict with prior_logits + graph.
    rng = np.random.default_rng(5)
    feats = np.vstack(
        [_unit_cluster(rng, np.eye(16)[0], 12), _unit_cluster(rng, np.eye(16)[1], 12)]
    )
    trained = train_and_predict(
        feats,
        ["A"],
        answers,
        {},
        min_labels=5,
        graph=build_affinity_graph(feats, scene_edges=edges, k=5),
        prior_logits=priors,
    )
    assert trained.guesses[10].names[0] == "A"
    assert trained.guesses[22].names[0] == OTHER


def test_end_to_end_mil_learns_localized_burst_without_threshold_shift() -> None:
    """End-to-end window-mean MIL puts LogSumExp inside the training loss: clips where only 1 of 8
    windows is contaminated separate cleanly from all-clean clips with calibrated probabilities."""
    from scipy.special import expit

    rng = np.random.default_rng(11)
    n_clips, wins_per_clip, d = 60, 8, 32
    clean_base = rng.normal(0.0, 0.3, size=(n_clips * wins_per_clip, d)).astype(np.float16)
    y = np.zeros(n_clips, dtype=bool)
    # Contaminate ONLY 1 out of 8 windows on the second half of clips.
    for i in range(n_clips // 2, n_clips):
        y[i] = True
        dirty_win = i * wins_per_clip + (i % wins_per_clip)
        clean_base[dirty_win, 0] += 4.0
        clean_base[dirty_win, 1] -= 3.5

    offsets = np.arange(0, (n_clips + 1) * wins_per_clip, wins_per_clip, dtype=np.int32)
    windows = MILWindows(clean_base, offsets)

    tr_idx = [i for i in range(n_clips) if i % 3 != 0]
    va_idx = [i for i in range(n_clips) if i % 3 == 0]
    model = fit_mil(windows.subset(tr_idx), y[tr_idx], tau=2.0, strength=0.1)
    va_probs = expit(mil_scores(model, windows.subset(va_idx)))
    va_y = y[va_idx]
    # Clean clips stay well below 0.5; single-window dirty clips score well above 0.5.
    assert float(va_probs[~va_y].max()) < 0.45
    assert float(va_probs[va_y].min()) > 0.65
