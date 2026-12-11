"""Benchmark frontier algorithms against baseline on a labeled workspace.

Usage:
    uv run --no-sync python scripts/benchmark_frontier.py workspace-mushoku
"""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import pairwise
from pathlib import Path

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import pdist

from avoc.active import active_learning_order, cluster_mutual_knn
from avoc.labels import IGNORED, OTHER, LabelStore
from avoc.model import AUTO_CONFIDENCE, build_affinity_graph, train_and_predict
from avoc.signals import text_prior_logits
from avoc.workspace import DEFAULT_MODELS, GROUPING_MODEL, load_workspace


def _eval_guesses(guesses: dict, test: list, label: str) -> None:
    correct = sure_total = sure_correct = tgt_total = tgt_found = tgt_fp = 0
    ece_bins: list[list[tuple[float, float]]] = [[] for _ in range(10)]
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
        ece_bins[min(int(conf * 10), 9)].append((conf, float(ok)))
    ece = sum(
        abs(np.mean([x[0] for x in b]) - np.mean([x[1] for x in b])) * len(b) for b in ece_bins if b
    ) / max(1, len(test))
    print(
        f"  {label:38s} acc={correct / len(test):.4f}  "
        f"sure_prec={sure_correct / max(1, sure_total):.4f}  "
        f"tgt_rec={tgt_found / max(1, tgt_total):.4f}  fp={tgt_fp:2d}  ece={ece:.4f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()

    ws = load_workspace(args.workspace, DEFAULT_MODELS, GROUPING_MODEL)
    store = LabelStore(ws.labels_dir)
    targets = store.targets()
    everyone = frozenset((*targets, OTHER))
    eps = sorted({c.episode for c in ws.clips})

    ordered = sorted((c for c in ws.clips if c.row is not None), key=lambda c: (c.episode, c.start))
    scene_edges = [
        (a.row, b.row)
        for a, b in pairwise(ordered)
        if a.row is not None and b.row is not None and a.episode == b.episode and a.scene == b.scene
    ]
    graph = build_affinity_graph(ws.features, scene_edges=scene_edges)

    # 1. Cross-episode identity split
    split_at = max(1, len(eps) // 2)
    train_eps, test_eps = set(eps[:split_at]), set(eps[split_at:])
    answers, test = {}, []
    for c in ws.clips:
        if c.row is None or c.id in store.unusable:
            continue
        name = store.labels.get(c.id)
        if name in (None, IGNORED):
            continue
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
            test.append((c, name if name in targets else OTHER))

    print(f"=== Cross-Episode Identity ({len(answers)} train -> {len(test)} test) ===")
    base = train_and_predict(ws.features, targets, answers, {}, min_labels=5)
    _eval_guesses(base.guesses, test, "Baseline Linear (C=100)")

    diff = train_and_predict(
        ws.features, targets, answers, {}, min_labels=5, graph=graph, diffusion_alpha=0.35
    )
    _eval_guesses(diff.guesses, test, "Frontier Linear + Graph Diffusion")

    priors = text_prior_logits(
        ws.clips, len(ws.features), (*targets, OTHER), answers, max_logit=0.5
    )
    diff_txt = train_and_predict(
        ws.features,
        targets,
        answers,
        {},
        min_labels=5,
        graph=graph,
        diffusion_alpha=0.35,
        prior_logits=priors,
    )
    _eval_guesses(diff_txt.guesses, test, "Frontier Linear + Graph + Text Prior")

    kern = train_and_predict(
        ws.features,
        targets,
        answers,
        {},
        min_labels=5,
        graph=graph,
        diffusion_alpha=0.35,
        kernel_weight=0.3,
    )
    _eval_guesses(kern.guesses, test, "Frontier Kernel + Graph Diffusion")

    # 2. Cold-start grouping
    labeled = [
        c
        for c in ws.clips
        if c.row is not None
        and c.id not in store.unusable
        and store.labels.get(c.id) in (*targets, OTHER)
    ]
    rows = [c.row for c in labeled if c.row is not None]
    truth = {c.row: store.labels[c.id] for c in labeled if c.row is not None}

    def report_groups(groups: list[list[int]], title: str) -> None:
        cov = sum(len(g) for g in groups)
        pure = sum(Counter(truth[r] for r in g).most_common(1)[0][1] for g in groups)
        tgt_cov = sum(1 for g in groups for r in g if truth[r] in targets)
        tgt_tot = sum(1 for r in rows if truth[r] in targets)
        print(
            f"  {title:38s} groups={len(groups):3d}  cov={cov / len(rows):.3f}  "
            f"tgt_cov={tgt_cov / max(1, tgt_tot):.3f}  purity={pure / max(1, cov):.4f}"
        )

    print("\n=== Cold-Start Grouping ===")
    x_va = ws.grouping[rows].astype(np.float32)
    x_va /= np.maximum(np.linalg.norm(x_va, axis=1, keepdims=True), 1e-12)
    lbls = fcluster(
        linkage(pdist(x_va, metric="cosine"), method="average"), t=0.30, criterion="distance"
    )
    by_l: dict[int, list[int]] = {}
    for r, lbl in zip(rows, lbls, strict=True):
        by_l.setdefault(int(lbl), []).append(r)
    report_groups([g for g in by_l.values() if len(g) >= 2], "Baseline anime-va AvgLink(0.70)")
    report_groups(
        cluster_mutual_knn(ws.features, rows, k=12, min_similarity=0.58),
        "Frontier Fused Mutual-kNN(0.58)",
    )

    # 3. Active learning efficiency
    print("\n=== Active Learning (start=20 -> +30 clicks) ===")
    rng = np.random.default_rng(7)
    by_cls = {t: [r for r in rows if truth[r] == t] for t in targets}
    by_cls[OTHER] = [r for r in rows if truth[r] == OTHER]
    seed_rows = set()
    for t in targets:
        seed_rows.update(
            int(x) for x in rng.choice(by_cls[t], size=min(5, len(by_cls[t])), replace=False)
        )
    seed_rows.update(
        int(x) for x in rng.choice(by_cls[OTHER], size=min(10, len(by_cls[OTHER])), replace=False)
    )

    for mode in ("random", "active_gain"):
        lab = set(seed_rows)
        pool = [r for r in rows if r not in lab]
        checkpoints = []
        for step in range(7):
            ans = {r: frozenset({truth[r]}) for r in lab}
            tr = train_and_predict(ws.features, targets, ans, {}, min_labels=5, graph=graph)
            ev = [r for r in rows if r not in lab]
            acc = sum(1 for r in ev if tr.guesses[r].names[0] == truth[r]) / len(ev)
            tgt_ev = [r for r in ev if truth[r] in targets]
            rec = sum(
                1
                for r in tgt_ev
                if tr.guesses[r].names[0] == truth[r]
                and tr.guesses[r].confidence >= AUTO_CONFIDENCE
            ) / max(1, len(tgt_ev))
            checkpoints.append(f"n={len(lab)}:{acc:.3f}/{rec:.3f}")
            if step == 6:
                break
            if mode == "random":
                pick = [int(x) for x in rng.choice(pool, size=5, replace=False)]
            else:
                pick = [r for r, _ in active_learning_order(tr.guesses, graph, pool, limit=5)]
            lab.update(pick)
            pool = [r for r in pool if r not in lab]
        print(f"  {mode:12s} (acc/tgt_rec): " + "  ".join(checkpoints))


if __name__ == "__main__":
    main()
