"""Empirical benchmark of candidate voiceprint backbones on a labeled workspace.

Compares existing models (redimnet2-b6, anime-char, anime-va) against:
  - lab260/redimnet2-plus (drop-in ReDimNet2-B6 LMFT weights)
  - spellbrush/kyaraembed (variable-length & fixed-10s-padded)
  - WavLM-large higher layers (mean of layers 16..24, mean of layers 12,16,20,24)

Evaluates:
  1. Pairwise same-character cosine AUC (all labeled clips & short 0.5-1.0s clips)
  2. Cross-episode linear classifier (ep01..08 -> ep09..16 and ep01..06 -> ep07..16)
  3. Multi-model ensemble combinations & substitutions
"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from huggingface_hub import hf_hub_download
from sklearn.metrics import roc_auc_score

from avoc.embeddings.cache import load_embeddings
from avoc.embeddings.extract import ANIME_CHAR, ANIME_VA, FRONTIER, SAMPLE_RATE
from avoc.labels import IGNORED, OTHER, LabelStore
from avoc.model import AUTO_CONFIDENCE, train_and_predict
from avoc.workspace import DEFAULT_MODELS, GROUPING_MODEL, load_workspace


def _load_clip_audio(workspace_dir: Path, clips: list) -> list[np.ndarray]:
    """Load 16 kHz mono audio chunks for the selected workspace clips."""
    by_ep: dict[str, list[tuple[int, object]]] = {}
    for pos, clip in enumerate(clips):
        by_ep.setdefault(clip.episode, []).append((pos, clip))

    chunks: list[np.ndarray | None] = [None] * len(clips)
    for ep, items in by_ep.items():
        wav_path = workspace_dir / "episodes" / ep / "analysis_16k.wav"
        samples, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        assert sr == SAMPLE_RATE
        mono = samples[:, 0]
        for pos, clip in items:
            s = int(float(clip.start) * sr)
            e = int(float(clip.end) * sr)
            chunks[pos] = np.ascontiguousarray(mono[s:e])
    return [c for c in chunks if c is not None]


def _extract_redimnet2_plus(chunks: list[np.ndarray], device: str = "cuda") -> np.ndarray:
    t0 = time.perf_counter()
    r2p_path = hf_hub_download("lab260/redimnet2-plus", "pytorch_model_fsdp.bin")
    sd = torch.load(r2p_path, map_location="cpu", weights_only=False)
    clean_sd = {}
    for k, v in sd.items():
        k2 = k.replace("_orig_mod.", "").replace("module.", "")
        if k2.startswith("encoder.model."):
            k2 = k2[len("encoder.model.") :]
        elif k2.startswith("encoder.spec_frontend."):
            k2 = "spec." + k2[len("encoder.spec_frontend.") :]
        else:
            continue
        clean_sd[k2] = v

    model = torch.hub.load(
        "PalabraAI/redimnet2",
        "redimnet2",
        model_name="b6",
        train_type="lm",
        pretrained=True,
        trust_repo=True,
    )
    missing, _ = model.load_state_dict(clean_sd, strict=False)
    assert not missing, f"Missing keys: {missing}"
    model = model.to(device).eval()

    vecs = []
    with torch.inference_mode():
        for chunk in chunks:
            wave = torch.from_numpy(chunk).unsqueeze(0).to(device)
            v = model(wave).squeeze(0).float().cpu().numpy()
            vecs.append(v / max(float(np.linalg.norm(v)), 1e-12))
    out = np.stack(vecs).astype(np.float32)
    print(f"[redimnet2-plus] extracted {len(out)} clips in {time.perf_counter() - t0:.1f}s")
    return out


def _extract_kyaraembed(
    chunks: list[np.ndarray], device: str = "cuda", pad_seconds: float | None = None
) -> np.ndarray:
    t0 = time.perf_counter()
    from anime_speaker_embedding import AnimeSpeakerEmbedding

    kyara_path = hf_hub_download("spellbrush/kyaraembed", "kyaraembed_v1.0.pt")
    model = AnimeSpeakerEmbedding(device=device, variant="char")
    model.load_state_dict(torch.load(kyara_path, map_location=device, weights_only=True))
    model.eval()

    target_len = int(pad_seconds * SAMPLE_RATE) if pad_seconds is not None else None
    vecs = []
    with torch.inference_mode():
        for chunk in chunks:
            if target_len is not None:
                buf = np.zeros(target_len, dtype=np.float32)
                n = min(len(chunk), target_len)
                buf[:n] = chunk[:n]
                wave = torch.from_numpy(buf).unsqueeze(0).to(device)
            else:
                wave = torch.from_numpy(chunk).unsqueeze(0).to(device)
            v = model(wave).squeeze(0).squeeze(0).float().cpu().numpy()
            vecs.append(v / max(float(np.linalg.norm(v)), 1e-12))
    tag = f"kyara-{pad_seconds}s" if pad_seconds is not None else "kyara-var"
    out = np.stack(vecs).astype(np.float32)
    print(f"[{tag}] extracted {len(out)} clips in {time.perf_counter() - t0:.1f}s")
    return out


def _extract_wavlm_speaker(chunks: list[np.ndarray], device: str = "cuda") -> dict[str, np.ndarray]:
    import torchaudio

    t0 = time.perf_counter()
    model = torchaudio.pipelines.WAVLM_LARGE.get_model().to(device).eval()
    v_top_mean = []
    v_mid_top = []
    with torch.inference_mode():
        for chunk in chunks:
            wave = torch.from_numpy(chunk).unsqueeze(0).to(device)
            with torch.amp.autocast(device_type="cuda", dtype=torch.float16):
                feats, _ = model.extract_features(wave, num_layers=24)
            # layers 16..24 mean (1-indexed -> indices 15..23)
            stacked = torch.stack([f.squeeze(0).float() for f in feats[15:24]], dim=0)
            m1 = stacked.mean(dim=(0, 1)).cpu().numpy()
            v_top_mean.append(m1 / max(float(np.linalg.norm(m1)), 1e-12))

            # layers 12, 16, 20, 24 mean (indices 11, 15, 19, 23)
            parts = [feats[i].squeeze(0).float().mean(dim=0) for i in (11, 15, 19, 23)]
            m2 = torch.cat(parts, dim=0).cpu().numpy()
            v_mid_top.append(m2 / max(float(np.linalg.norm(m2)), 1e-12))

    print(f"[wavlm-large] extracted {len(chunks)} clips in {time.perf_counter() - t0:.1f}s")
    return {
        "wavlm-top9-mean": np.stack(v_top_mean).astype(np.float32),
        "wavlm-L12-24": np.stack(v_mid_top).astype(np.float32),
    }


def _pairwise_auc(vecs: np.ndarray, labels: list[str], mask: np.ndarray | None = None) -> float:
    """Pairwise AUC: same target character vs (target, non-target) or different characters."""
    if mask is not None:
        vecs = vecs[mask]
        labels = [lbl for lbl, m in zip(labels, mask, strict=True) if m]
    n = len(labels)
    if n < 10:
        return float("nan")
    sim = vecs @ vecs.T
    y_true = []
    y_score = []
    for i in range(n):
        for j in range(i + 1, n):
            li, lj = labels[i], labels[j]
            if li == OTHER and lj == OTHER:
                continue
            y_true.append(1 if li == lj else 0)
            y_score.append(float(sim[i, j]))
    if len(set(y_true)) < 2:
        return float("nan")
    return float(roc_auc_score(y_true, y_score))


def _eval_split(
    features: np.ndarray,
    clips: list,
    labels: list[str],
    store: LabelStore,
    train_eps: set[str],
    targets: list[str],
) -> dict[str, float]:
    everyone = frozenset((*targets, OTHER))
    answers: dict[int, frozenset[str]] = {}
    test_idx: list[int] = []
    for i, (clip, lbl) in enumerate(zip(clips, labels, strict=True)):
        if clip.episode in train_eps:
            if lbl in targets:
                answers[i] = frozenset({lbl})
            elif lbl == OTHER:
                may = everyone - store.against.get(clip.id, set())
                if may and may != everyone:
                    answers[i] = may
        else:
            test_idx.append(i)

    mat_norm = features / np.maximum(np.linalg.norm(features, axis=1, keepdims=True), 1e-12)
    trained = train_and_predict(mat_norm, targets, answers, {})
    guesses = trained.guesses
    correct = sure_total = sure_correct = tgt_total = tgt_hit = fp = 0
    for i in test_idx:
        truth = labels[i]
        g = guesses[i]
        pred = g.names[0]
        ok = pred == truth
        correct += int(ok)
        sure = g.confidence >= AUTO_CONFIDENCE and (pred == OTHER or bool(g.familiar))
        if sure:
            sure_total += 1
            sure_correct += int(ok)
            if pred != OTHER and not ok:
                fp += 1
        if truth != OTHER:
            tgt_total += 1
            if sure and ok:
                tgt_hit += 1

    return {
        "acc": correct / len(test_idx),
        "sure_prec": sure_correct / max(sure_total, 1),
        "tgt_rec": tgt_hit / max(tgt_total, 1),
        "fp": float(fp),
    }


def main() -> None:
    ws_dir = Path("workspace-mushoku")
    ws = load_workspace(ws_dir, DEFAULT_MODELS, GROUPING_MODEL)
    store = LabelStore(ws.labels_dir)
    targets = store.targets()

    labeled_clips = []
    labeled_truth = []
    for c in ws.clips:
        if c.row is None or c.id in store.unusable:
            continue
        name = store.labels.get(c.id)
        if name in (None, IGNORED):
            continue
        if name not in targets and name != OTHER:
            continue
        labeled_clips.append(c)
        labeled_truth.append(name)

    durations = np.array([float(c.end) - float(c.start) for c in labeled_clips])
    short_mask = durations < 1.5
    print(
        f"Loaded workspace: {len(ws.clips)} total clips, {len(labeled_clips)} usable labeled "
        f"(short <1.5s: {int(short_mask.sum())}, min={durations.min():.2f}s, "
        f"median={np.median(durations):.2f}s), targets={targets}"
    )

    existing: dict[str, np.ndarray] = {}
    for m_name in (FRONTIER, ANIME_CHAR, ANIME_VA):
        vecs_by_id: dict[str, np.ndarray] = {}
        for ep in sorted({c.episode for c in labeled_clips}):
            recs, vecs = load_embeddings(ws_dir / "episodes" / ep, m_name)
            for rec, vec in zip(recs, vecs, strict=True):
                vecs_by_id[rec["id"]] = vec
        existing[m_name] = np.stack([vecs_by_id[c.id] for c in labeled_clips]).astype(np.float32)
        print(f"[cached {m_name}] shape={existing[m_name].shape}")

    cache_path = Path("out/backbone-bench/mushoku_721.npz")
    models: dict[str, np.ndarray] = dict(existing)
    if cache_path.exists():
        cached = np.load(cache_path, allow_pickle=False)
        for k in cached.files:
            models[k] = cached[k]
        print(f"[cache hit] loaded {list(cached.files)} from {cache_path}")
    else:
        chunks = _load_clip_audio(ws_dir, labeled_clips)
        extra: dict[str, np.ndarray] = {}
        extra["redimnet2-plus"] = _extract_redimnet2_plus(chunks)
        extra["kyara-var"] = _extract_kyaraembed(chunks, pad_seconds=None)
        extra["kyara-10s"] = _extract_kyaraembed(chunks, pad_seconds=10.0)
        extra.update(_extract_wavlm_speaker(chunks))
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache_path, **extra)
        models.update(extra)

    all_eps = sorted({c.episode for c in labeled_clips})
    split8 = set(all_eps[:8])
    split6 = set(all_eps[:6])

    print("\n=== 1. SINGLE-MODEL COMPARISON ===")
    print(
        f"{'Model':<18} | {'PairAUC':>7} | {'ShortAUC':>8} | "
        f"{'8->8 Acc':>8} {'TgtRec':>7} {'FP':>3} | "
        f"{'6->10 Acc':>9} {'TgtRec':>7} {'FP':>3}"
    )
    print("-" * 88)
    for name, mat in models.items():
        auc_all = _pairwise_auc(mat, labeled_truth)
        auc_short = _pairwise_auc(mat, labeled_truth, short_mask)
        r8 = _eval_split(mat, labeled_clips, labeled_truth, store, split8, targets)
        r6 = _eval_split(mat, labeled_clips, labeled_truth, store, split6, targets)
        print(
            f"{name:<18} | {auc_all:7.4f} | {auc_short:8.4f} | "
            f"{r8['acc'] * 100:7.2f}% {r8['tgt_rec'] * 100:6.2f}% {int(r8['fp']):3d} | "
            f"{r6['acc'] * 100:8.2f}% {r6['tgt_rec'] * 100:6.2f}% {int(r6['fp']):3d}"
        )

    combos: list[tuple[str, list[str]]] = [
        ("BASELINE (r2b6+char+va)", [FRONTIER, ANIME_CHAR, ANIME_VA]),
        ("SWAP r2+ (r2p+char+va)", ["redimnet2-plus", ANIME_CHAR, ANIME_VA]),
        ("SWAP kyara-var (r2b6+kv+va)", [FRONTIER, "kyara-var", ANIME_VA]),
        ("SWAP kyara-10s (r2b6+k10+va)", [FRONTIER, "kyara-10s", ANIME_VA]),
        ("SWAP BOTH (r2p+kv+va)", ["redimnet2-plus", "kyara-var", ANIME_VA]),
        ("SWAP BOTH-10s (r2p+k10+va)", ["redimnet2-plus", "kyara-10s", ANIME_VA]),
        ("4-MODEL (r2p+kv+char+va)", ["redimnet2-plus", "kyara-var", ANIME_CHAR, ANIME_VA]),
        ("BASE + wavlm-top9", [FRONTIER, ANIME_CHAR, ANIME_VA, "wavlm-top9-mean"]),
        ("r2p+kv+va + wavlm-top9", ["redimnet2-plus", "kyara-var", ANIME_VA, "wavlm-top9-mean"]),
        ("2-MODEL (r2p+kv)", ["redimnet2-plus", "kyara-var"]),
        ("2-MODEL (r2p+va)", ["redimnet2-plus", ANIME_VA]),
    ]

    print("\n=== 2. ENSEMBLE COMBINATIONS (L2-concat) ===")
    print(
        f"{'Ensemble':<28} | {'PairAUC':>7} | {'ShortAUC':>8} | "
        f"{'8->8 Acc':>8} {'SureP':>7} {'TgtRec':>7} {'FP':>3} | "
        f"{'6->10 Acc':>9} {'SureP':>7} {'TgtRec':>7} {'FP':>3}"
    )
    print("-" * 116)
    for label, names in combos:
        mat = np.concatenate([models[n] for n in names], axis=1)
        mat_norm = mat / np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-12)
        auc_all = _pairwise_auc(mat_norm, labeled_truth)
        auc_short = _pairwise_auc(mat_norm, labeled_truth, short_mask)
        r8 = _eval_split(mat, labeled_clips, labeled_truth, store, split8, targets)
        r6 = _eval_split(mat, labeled_clips, labeled_truth, store, split6, targets)
        r8_str = (
            f"{r8['acc'] * 100:7.2f}% {r8['sure_prec'] * 100:6.2f}% "
            f"{r8['tgt_rec'] * 100:6.2f}% {int(r8['fp']):3d}"
        )
        r6_str = (
            f"{r6['acc'] * 100:8.2f}% {r6['sure_prec'] * 100:6.2f}% "
            f"{r6['tgt_rec'] * 100:6.2f}% {int(r6['fp']):3d}"
        )
        print(f"{label:<28} | {auc_all:7.4f} | {auc_short:8.4f} | {r8_str} | {r6_str}")


if __name__ == "__main__":
    main()
