"""Unit tests for the frontier algorithm modules:
- Dual hybrid linear+RBF kernel softmax, sparse kNN+scene graph diffusion, and temperature scaling
- Active learning information-gain ranking and fused mutual-kNN graph clustering
- Acoustic valley turn splitting and VAD-assisted boundary tightening
- Sliding-window Multiple Instance Learning (MIL) quality scoring
- Orthogonal text and visual speaker signals
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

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


def test_cluster_mutual_knn_merges_same_speaker_islands_without_false_merges() -> None:
    rng = np.random.default_rng(7)
    d = 24
    # Speaker 0 has a main core (25 clips) plus a 4-clip mood island ~0.72 cosine from the core,
    # while Speaker 1 is orthogonal (~0.0 cosine). With k=6, the island is disconnected in the
    # raw mutual-kNN graph, and average-pairwise post-merging reunites it cleanly without touching
    # Speaker 1.
    v0 = np.eye(d)[0]
    v0_alt = 0.72 * np.eye(d)[0] + np.sqrt(1.0 - 0.72**2) * np.eye(d)[2]
    v1 = np.eye(d)[1]
    s0_core = _unit_cluster(rng, v0, 25, noise=0.05)
    s0_island = _unit_cluster(rng, v0_alt, 4, noise=0.03)
    s1 = _unit_cluster(rng, v1, 15, noise=0.05)
    feats = np.vstack([s0_core, s0_island, s1])
    raw = cluster_mutual_knn(
        feats, list(range(len(feats))), k=6, min_similarity=0.58, merge_similarity=0.0
    )
    merged = cluster_mutual_knn(
        feats, list(range(len(feats))), k=6, min_similarity=0.58, merge_similarity=0.48
    )
    assert len(raw) >= 3
    assert len(merged) == 2
    assert sum(len(g) for g in merged) == sum(len(g) for g in raw)
    for g in merged:
        is_s1 = {r >= 29 for r in g}
        assert len(is_s1) == 1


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


def test_post_diffusion_temperature_and_adaptive_kernel_lambda() -> None:
    from avoc.model import adaptive_kernel_lambda

    assert adaptive_kernel_lambda(10) == 0.25
    assert adaptive_kernel_lambda(500) == 0.06
    assert adaptive_kernel_lambda(10) > adaptive_kernel_lambda(200) > adaptive_kernel_lambda(500)

    rng = np.random.default_rng(19)
    d = 32
    a = _unit_cluster(rng, np.eye(d)[0], 20, noise=0.12)
    b = _unit_cluster(rng, np.eye(d)[1], 20, noise=0.12)
    feats = np.vstack([a, b])
    graph = build_affinity_graph(feats, k=6)
    rows = list(range(15)) + list(range(20, 35))
    choices = np.zeros((len(rows), 2), dtype=bool)
    choices[:15, 0] = True
    choices[15:, 1] = True
    temp = calibrate_temperature(
        feats[rows],
        choices,
        all_features=feats,
        train_rows=rows,
        graph=graph,
        diffusion_alpha=0.65,
        diffusion_steps=15,
        kernel_weight=0.4,
    )
    assert np.isfinite(temp) and 0.08 <= temp <= 5.0


def test_split_turn_acoustically_uses_spectral_change_on_seamless_turn() -> None:
    """When two speakers latch with no silence valley, spectral cosine jump finds the switch."""
    rate = 16_000
    t = np.arange(int(4.0 * rate)) / rate
    # Constant amplitude throughout (no silence valley!), sharp timbre change at 2.35 s.
    low_voice = 0.2 * np.sin(2 * np.pi * 220 * t) + 0.15 * np.sin(2 * np.pi * 440 * t)
    high_voice = 0.2 * np.sin(2 * np.pi * 1200 * t) + 0.15 * np.sin(2 * np.pi * 2400 * t)
    switch = int(2.35 * rate)
    audio = np.concatenate([low_voice[:switch], high_voice[switch:]]).astype(np.float32)

    parts = split_turn_acoustically(audio, rate, 0.0, 4.0, [5.0, 5.0])
    assert len(parts) == 2
    assert abs(parts[0][1] - 2.35) < 0.12


def test_detect_workspace_models_prefers_frontier_for_new_and_preserves_legacy(
    tmp_path: Path,
) -> None:
    from avoc.settings import DEFAULT_MODELS, FRONTIER_MODELS
    from avoc.workspace import detect_workspace_models

    # Brand-new workspace defaults to FRONTIER_MODELS.
    assert detect_workspace_models(tmp_path) == FRONTIER_MODELS

    # Legacy workspace with DEFAULT_MODELS caches stays on DEFAULT_MODELS.
    ep = tmp_path / "episodes" / "ep01"
    ep.mkdir(parents=True, exist_ok=True)
    (ep / "episode.json").write_text("{}", encoding="utf-8")
    for m in DEFAULT_MODELS:
        p = ep / "embeddings" / m / "vectors.npy"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"stub")
    assert detect_workspace_models(tmp_path) == DEFAULT_MODELS


def test_pick_cluster_representatives_selects_medoid_and_farthest_boundary() -> None:
    from avoc.active import pick_cluster_representatives

    # 5 vectors: 0,1,2 tightly near [1,0], 3 slightly below, 4 farthest boundary [0.7, 0.7]
    feats = np.array(
        [
            [1.0, 0.0, 0.0],
            [0.99, 0.05, 0.0],
            [0.99, -0.05, 0.0],
            [0.98, -0.15, 0.0],
            [0.70, 0.71, 0.0],
        ],
        dtype=np.float32,
    )
    reps = pick_cluster_representatives(feats, [0, 1, 2, 3, 4], count=3)
    assert len(reps) == 3
    assert reps[0] in (0, 1, 2)  # medoid near centroid
    assert reps[1] == 4  # farthest boundary clip for purity check


def test_open_set_density_ratio_reduces_unseen_speaker_target_confidence() -> None:
    rng = np.random.default_rng(29)
    d = 32
    target_a = _unit_cluster(rng, np.eye(d)[0], 20, noise=0.05)
    other_b = _unit_cluster(rng, np.eye(d)[1], 20, noise=0.05)
    # Unseen character sitting in an orthogonal direction far from target_a
    unseen = _unit_cluster(rng, np.eye(d)[10], 5, noise=0.03)
    feats = np.vstack([target_a, other_b, unseen])
    answers = {i: frozenset({"A"}) for i in range(15)} | {
        i: frozenset({OTHER}) for i in range(20, 35)
    }
    plain = train_and_predict(feats, ["A"], answers, {}, min_labels=5, kernel_weight=0.4)
    open_set = train_and_predict(
        feats, ["A"], answers, {}, min_labels=5, kernel_weight=0.4, open_set_weight=0.5
    )
    # Unseen speaker's probability of being target A is strictly lower with open-set density ratio.
    assert open_set.guesses[40].p("A") < plain.guesses[40].p("A")


def test_whiten_and_adapt_subspace_compress_nuisance_and_separate_targets() -> None:
    from avoc.model import adapt_subspace, whiten_features

    rng = np.random.default_rng(41)
    d = 24
    # Two close targets sharing a large nuisance axis (dim 0: e.g. emotion/channel drift)
    # and differing mainly on dim 1.
    n_per = 25
    nuisance = rng.normal(0.0, 1.2, size=(2 * n_per, 1))
    a = np.zeros((n_per, d), dtype=np.float32)
    b = np.zeros((n_per, d), dtype=np.float32)
    a[:, 0:1] = nuisance[:n_per]
    b[:, 0:1] = nuisance[n_per:]
    a[:, 1] = 0.6 + rng.normal(0.0, 0.05, size=n_per)
    b[:, 1] = -0.6 + rng.normal(0.0, 0.05, size=n_per)
    a[:, 2] = 1.0
    b[:, 2] = 1.0
    feats = np.vstack([a, b])
    feats /= np.linalg.norm(feats, axis=1, keepdims=True)

    whitened = whiten_features(feats, power=0.25, shrink=0.05)
    assert whitened.shape == feats.shape
    assert np.allclose(np.linalg.norm(whitened, axis=1), 1.0, atol=1e-4)

    class_rows = {"A": list(range(n_per)), "B": list(range(n_per, 2 * n_per))}
    adapted = adapt_subspace(whitened, class_rows, lam=0.05, between_boost=0.3)
    assert adapted.shape == feats.shape
    assert np.allclose(np.linalg.norm(adapted, axis=1), 1.0, atol=1e-4)

    # Fisher-adapted space must increase margin (within-class sim minus between-class sim).
    raw_within = float((feats[:n_per] @ feats[:n_per].T).mean())
    raw_between = float((feats[:n_per] @ feats[n_per:].T).mean())
    ad_within = float((adapted[:n_per] @ adapted[:n_per].T).mean())
    ad_between = float((adapted[:n_per] @ adapted[n_per:].T).mean())
    assert (ad_within - ad_between) > (raw_within - raw_between) + 0.1

    # Degenerate empty / single-item class dict must fall back safely without NaNs.
    safe = adapt_subspace(feats[:5], {"A": [0]})
    assert np.all(np.isfinite(safe))


def test_select_by_purity_budget_monotonic_prefix_and_floor() -> None:
    from avoc.model import select_by_purity_budget

    scored = [
        ("c1", 0.999),
        ("c2", 0.995),
        ("c3", 0.980),
        ("c4", 0.900),
        ("c5", 0.550),  # below AUTO_CONFIDENCE floor (0.6)
    ]
    # Strict 0.995: only clips with p >= 0.995 pass (easy clips never subsidize lower-p tail clips).
    strict = select_by_purity_budget(scored, 0.995)
    assert [x[0] for x in strict] == ["c1", "c2"]

    # Balanced 0.99: clips with p >= 0.99 pass; 0.980 is excluded.
    balanced = select_by_purity_budget(scored, 0.99)
    assert [x[0] for x in balanced] == ["c1", "c2"]

    # High recall 0.97: includes 0.980, excludes 0.900.
    recall = select_by_purity_budget(scored, 0.97)
    assert [x[0] for x in recall] == ["c1", "c2", "c3"]

    # Loose 0.90 still respects the 0.6 floor, excluding c5 (0.55).
    loose = select_by_purity_budget(scored, 0.90)
    assert [x[0] for x in loose] == ["c1", "c2", "c3", "c4"]

    # Unreachable purity target returns empty rather than violating the guarantee.
    impossible = select_by_purity_budget([("a", 0.92), ("b", 0.91)], 0.99)
    assert impossible == []


def test_quality_calibrate_corrects_balanced_prior_inflation() -> None:
    from scipy.special import expit

    from avoc.quality import calibrate, fit, logits

    rng = np.random.default_rng(7)
    # 15% low quality, 85% clean with overlapping Gaussian distributions.
    n_clean, n_low = 170, 30
    d = 16
    x_clean = rng.normal(0.0, 1.0, (n_clean, d))
    x_low = rng.normal(0.0, 1.0, (n_low, d))
    x_low[:, 0] += 2.2
    x = np.vstack([x_clean, x_low])
    y = np.array([0] * n_clean + [1] * n_low)

    # Fewer than 10 labels keeps identity calibration.
    assert calibrate(x[:8], y[:8]) == (1.0, 0.0)
    # Enough total labels but < 5 in minority class returns Beta-smoothed prior shift.
    a_small, b_small = calibrate(x[:20], y[:20])
    assert a_small == 1.0 and b_small < 0.0

    model = fit(x, y)
    a, b = calibrate(x, y, full_model=model)
    assert b < 0.0

    # On held-out test data from the same distribution, calibration cuts clean FPR at 0.5.
    xt_clean = rng.normal(0.0, 1.0, (400, d))
    raw_p = expit(logits(model, xt_clean))
    cal_p = expit(a * logits(model, xt_clean) + b)
    assert float((cal_p >= 0.5).mean()) < float((raw_p >= 0.5).mean())


def test_active_learning_asymmetric_target_risk_and_whiten_edge_cases() -> None:
    from avoc.model import Guess, whiten_features

    # Top-1 target clip should score higher than top-1 non-target clip with identical margin.
    guesses = {
        0: Guess(
            names=("Hero", "__other__"), probabilities=(0.6, 0.4), similarity=0.8, familiar=True
        ),
        1: Guess(
            names=("__other__", "Hero"), probabilities=(0.6, 0.4), similarity=0.8, familiar=True
        ),
        2: Guess(
            names=("__other__", "Hero"), probabilities=(0.9, 0.1), similarity=0.8, familiar=True
        ),
    }
    ranked = dict(active_learning_order(guesses, None, [0, 1, 2], other_name="__other__"))
    assert ranked[0] > ranked[1] > ranked[2]

    # whiten_features handles 1D and empty inputs without crashing.
    empty = whiten_features(np.zeros((0, 4), dtype=np.float32))
    assert empty.shape == (0, 4)
    one_d = whiten_features(np.array([1.0, 2.0, 3.0], dtype=np.float32))
    assert one_d.shape == (3,)


def test_fork_inherits_unmutated_parent_and_short_fork_leaves_no_orphan_row(
    tmp_path: Path,
) -> None:
    from avoc.edit_features import EditedFeatures, apply_overrides, save_cached
    from avoc.workspace import Clip, Workspace

    parent = Clip(
        id="ep01_0001",
        episode="ep01",
        start=1.0,
        end=4.0,
        line_start=1.0,
        line_end=4.0,
        text="hello",
        display="",
        scene=0,
        overlap=False,
        row=0,
    )
    orig_feat = np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32)
    orig_grp = np.array([[1.0, 0.0]], dtype=np.float32)
    orig_q = np.array([[0.5, 0.5]], dtype=np.float32)
    ws = Workspace(
        root=tmp_path,
        episodes={"ep01": {"name": "ep01"}},
        clips=[parent],
        features=orig_feat,
        grouping=orig_grp,
        models=("m1",),
        skipped=set(),
        spoken={"ep01": "ja"},
        quality=orig_q,
        quality_rows={"ep01_0001": 0},
        quality_windows=None,
        quality_window_rows={"ep01_0001": 0},
        quality_missing=set(),
    )
    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    # Pre-populate edited cache for the parent clip with completely different features.
    save_cached(
        labels_dir,
        "ep01_0001",
        1.2,
        3.8,
        ("m1",),
        "m1",
        EditedFeatures(
            too_short=False,
            features=np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
            grouping=np.array([0.0, 1.0], dtype=np.float32),
            quality=np.array([9.0, 9.0], dtype=np.float32),
        ),
    )

    edits = {
        "ep01_0001": {"start": 1.2, "end": 3.8, "text": None},
        "ep01_0001_f2": {"start": 1.0, "end": 1.2, "text": None},  # < MIN_SECONDS (0.5s)
    }
    forks = {
        "ep01_0001_f1": "ep01_0001",
        "ep01_0001_f2": "ep01_0001",
    }
    updated, missing = apply_overrides(ws, edits, labels_dir, ("m1",), "m1", forks=forks)
    assert missing == []
    # Only parent (row 0) + unedited fork f1 (row 1); short fork f2 must NOT allocate an orphan row.
    assert len(updated.features) == 2
    assert updated.by_id["ep01_0001"].row == 0
    assert updated.by_id["ep01_0001_f1"].row == 1
    assert updated.by_id["ep01_0001_f2"].row is None
    # Unedited fork f1 must keep original unmutated parent vector, not parent's edited vector.
    assert np.allclose(updated.features[0], [0.0, 1.0, 0.0, 0.0])
    assert np.allclose(updated.features[1], [1.0, 0.0, 0.0, 0.0])
    assert updated.quality is not None
    assert np.allclose(updated.quality[updated.quality_rows["ep01_0001_f1"]], [0.5, 0.5])
    assert updated.quality_window_rows["ep01_0001_f1"] == 0


def test_adaptation_reuses_additions_but_not_corrected_or_undone_labels() -> None:
    from avoc.service import _Adaptation

    answers = {i: frozenset({"A"}) for i in range(15)}
    cache = _Adaptation(1, ("A",), answers, None, None, 1.0)
    assert cache.reusable(1, ("A",), {**answers, 15: frozenset({"A"})})
    assert not cache.reusable(1, ("A",), {**answers, 3: frozenset({"B"})})
    assert not cache.reusable(1, ("A",), dict(list(answers.items())[1:]))
    assert not cache.reusable(2, ("A",), answers)
    assert not cache.reusable(1, ("B",), answers)
