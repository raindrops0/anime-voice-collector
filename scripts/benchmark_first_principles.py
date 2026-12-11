"""Unified first-principles benchmark across multiple real workspaces.

Evaluates identity inference (accuracy, calibrated ECE, recall at fixed purity, FP count),
active learning & micro-cluster labeling efficiency, and interactive retrain latency on both
2-target (`workspace-mushoku`) and 7-target high-confusion (`workspace`, usagi) regimes.

Usage:
    uv run --no-sync python scripts/benchmark_first_principles.py workspace-mushoku workspace
"""

from __future__ import annotations

import argparse
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np

from avoc.active import active_learning_order, cluster_mutual_knn
from avoc.labels import IGNORED, OTHER, LabelStore
from avoc.model import AUTO_CONFIDENCE, build_affinity_graph, train_and_predict
from avoc.signals import text_prior_logits
from avoc.workspace import DEFAULT_MODELS, GROUPING_MODEL, load_workspace


def _scene_edges(ws: Any) -> list[tuple[int, int]]:
    ordered = sorted((c for c in ws.clips if c.row is not None), key=lambda c: (c.episode, c.start))
    return [
        (a.row, b.row)
        for a, b in pairwise(ordered)
        if a.row is not None and b.row is not None and a.episode == b.episode and a.scene == b.scene
    ]


def _eval_identity(guesses: dict[int, Any], test: list[tuple[Any, str]]) -> dict[str, float]:
    correct = sure_total = sure_correct = tgt_total = tgt_found = tgt_fp = 0
    ece_bins: list[list[tuple[float, float]]] = [[] for _ in range(10)]
    target_preds: list[tuple[float, bool]] = []

    for clip, truth in test:
        g = guesses[clip.row]
        pred, conf = g.names[0], g.confidence
        ok = pred == truth
        correct += int(ok)
        sure = conf >= AUTO_CONFIDENCE and (pred == OTHER or bool(g.familiar))
        if sure:
            sure_total += 1
            sure_correct += int(ok)
            if pred != OTHER and not ok:
                tgt_fp += 1
        if truth != OTHER:
            tgt_total += 1
            if sure and ok:
                tgt_found += 1
        if pred != OTHER:
            # Score for precision-recall curve on target exports
            target_preds.append((conf if bool(g.familiar) else conf * 0.5, ok))
        ece_bins[min(int(conf * 10), 9)].append((conf, float(ok)))

    ece = sum(
        abs(float(np.mean([x[0] for x in b])) - float(np.mean([x[1] for x in b]))) * len(b)
        for b in ece_bins
        if b
    ) / max(1, len(test))

    # Target recall achievable at >= 99.0% export precision
    target_preds.sort(key=lambda x: -x[0])
    tp = fp = 0
    rec_at_99 = 0.0
    for _, ok in target_preds:
        tp += int(ok)
        fp += int(not ok)
        prec = tp / (tp + fp)
        if prec >= 0.99:
            rec_at_99 = max(rec_at_99, tp / max(1, tgt_total))

    return {
        "acc": correct / max(1, len(test)),
        "sure_prec": sure_correct / max(1, sure_total),
        "tgt_rec": tgt_found / max(1, tgt_total),
        "rec_at_99": rec_at_99,
        "fp": float(tgt_fp),
        "ece": ece,
    }


def _print_row(name: str, m: dict[str, float], ms: float) -> None:
    print(
        f"  {name:40s} acc={m['acc']:.4f}  sure_prec={m['sure_prec']:.4f}  "
        f"tgt_rec={m['tgt_rec']:.4f}  rec@99p={m['rec_at_99']:.4f}  "
        f"fp={int(m['fp']):2d}  ece={m['ece']:.4f}  ({ms:5.1f} ms)"
    )


def benchmark_workspace(ws_path: Path) -> None:
    ws = load_workspace(ws_path, DEFAULT_MODELS, GROUPING_MODEL)
    store = LabelStore(ws.labels_dir)
    targets = store.targets()
    everyone = frozenset((*targets, OTHER))
    eps = sorted({c.episode for c in ws.clips})
    graph = build_affinity_graph(ws.features, scene_edges=_scene_edges(ws))

    print(
        f"\n================ {ws_path.name} "
        f"(eps={len(eps)}, clips={len(ws.clips)}, targets={len(targets)}) ================"
    )

    split_at = max(1, len(eps) // 2)
    train_eps, test_eps = set(eps[:split_at]), set(eps[split_at:])
    answers: dict[int, frozenset[str]] = {}
    test: list[tuple[Any, str]] = []
    all_truth: dict[int, str] = {}

    for c in ws.clips:
        if c.row is None or c.id in store.unusable:
            continue
        name = store.labels.get(c.id)
        if name in (None, IGNORED):
            continue
        truth = name if name in targets else OTHER
        all_truth[c.row] = truth
        if c.episode in train_eps:
            if name in targets:
                answers[c.row] = frozenset({name})
            elif name == OTHER:
                may = everyone - store.against.get(c.id, set())
                if may and may != everyone:
                    answers[c.row] = may
            else:
                answers[c.row] = frozenset({OTHER})
        elif c.episode in test_eps:
            test.append((c, truth))

    print(f"--- Cross-Episode Identity ({len(answers)} train -> {len(test)} test) ---")
    priors = text_prior_logits(
        ws.clips, len(ws.features), (*targets, OTHER), answers, max_logit=0.5
    )

    configs = [
        ("v0.2.3 Linear (C=100, no graph)", dict(graph=None, prior_logits=None)),
        ("v0.2.3 Linear + Graph + Text (prod)", dict(graph=graph, prior_logits=priors)),
        (
            "v0.2.3 Linear + Graph + Text + Calib",
            dict(graph=graph, prior_logits=priors, calibrate=True),
        ),
        (
            "v0.2.3 Kernel + Graph + Text",
            dict(graph=graph, prior_logits=priors, kernel_weight=0.3),
        ),
    ]
    for label, kwargs in configs:
        t0 = time.perf_counter()
        res = train_and_predict(ws.features, targets, answers, {}, min_labels=5, **kwargs)
        ms = (time.perf_counter() - t0) * 1000.0
        _print_row(label, _eval_identity(res.guesses, test), ms)

    # Active learning simulation (random vs current active_gain)
    labeled_rows = sorted(all_truth.keys())
    rng = np.random.default_rng(42)
    by_class: dict[str, list[int]] = {}
    for r in labeled_rows:
        by_class.setdefault(all_truth[r], []).append(r)
    seed: list[int] = []
    for cls in sorted(by_class):
        pool = list(by_class[cls])
        rng.shuffle(pool)
        seed.extend(pool[: min(6, len(pool))])

    print(f"--- Active Learning (seed={len(seed)} -> +40 clicks) ---")
    for mode in ("random", "active_gain"):
        known = list(seed)
        known_set = set(known)
        remaining = [r for r in labeled_rows if r not in known_set]
        curve = []
        for step in range(41):
            ans = {r: frozenset({all_truth[r]}) for r in known}
            res = train_and_predict(ws.features, targets, ans, {}, min_labels=5, graph=graph)
            if step % 10 == 0:
                eval_rows = [(type("C", (), {"row": r})(), all_truth[r]) for r in remaining]
                m = _eval_identity(res.guesses, eval_rows)
                curve.append(
                    f"+{step:2d}:acc={m['acc']:.3f}/rec={m['tgt_rec']:.3f}/fp={int(m['fp'])}"
                )
            if step == 40 or not remaining:
                break
            if mode == "random":
                pick = int(rng.choice(remaining))
            else:
                ranked = active_learning_order(res.guesses, graph, remaining, limit=1)
                pick = ranked[0][0]
            known.append(pick)
            known_set.add(pick)
            remaining.remove(pick)
        print(f"  {mode:12s} " + "  ".join(curve))

    # Micro-cluster batch confirmation potential on unlabeled pool (estimated human time)
    min_sim = 0.64 if len(targets) >= 3 else 0.58
    k_cl = 10 if len(targets) >= 3 else 12
    groups = cluster_mutual_knn(ws.features, labeled_rows, k=k_cl, min_similarity=min_sim)
    pure = sum(len(g) for g in groups if len({all_truth[r] for r in g}) == 1)
    total_in_g = sum(len(g) for g in groups)
    # Assume 2.5 s per single-clip listen, 5.0 s (2 representative listens) per micro-cluster batch
    single_sec = total_in_g * 2.5
    batch_sec = len(groups) * 5.0
    saved_sec = max(0.0, single_sec - batch_sec)
    saved_pct = 1.0 - batch_sec / max(1.0, single_sec)
    print(
        f"--- Mutual-kNN Micro-Clusters (min_sim={min_sim}) ---\n"
        f"  groups={len(groups)}  covered={total_in_g}/{len(labeled_rows)} "
        f"({total_in_g / max(1, len(labeled_rows)):.1%})  "
        f"pure_clips={pure}/{total_in_g} ({pure / max(1, total_in_g):.2%})\n"
        f"  est_human_time: single={single_sec:.0f}s -> micro_cluster={batch_sec:.0f}s "
        f"(saved {saved_sec:.0f}s / {saved_pct:.0%})"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("workspaces", nargs="+", type=Path)
    args = parser.parse_args()
    for ws_path in args.workspaces:
        benchmark_workspace(ws_path)


if __name__ == "__main__":
    main()
