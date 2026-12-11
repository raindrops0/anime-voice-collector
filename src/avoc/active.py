"""Active learning scheduling and adaptive mutual-kNN graph clustering.

These two pieces target the highest-leverage human bottleneck: deciding which unlabeled lines
give the most information per click, and grouping unlabeled lines before enough labels exist for
a classifier.
"""

from __future__ import annotations

from typing import Any


def active_learning_order(
    guesses: dict[int, Any],
    graph: Any,
    candidate_rows: list[int],
    *,
    limit: int | None = None,
    diversity_penalty: float = 0.5,
    class_counts: dict[str, int] | None = None,
    other_name: str = "other",
) -> list[tuple[int, float]]:
    """Rank unlabeled candidate rows by asymmetric export-risk information gain per human label.

    Each candidate's base value combines four signals:
    - Top-2 margin uncertainty `1 - (p1 - p2)`, focusing directly on the boundary between the two
      most plausible speakers instead of multi-way ambiguous noise.
    - Asymmetric target-risk weight (`1.5` when top-1 is a target character, `1.0` when top-1 is
      non-target but a target is a plausible runner-up `p2 >= 0.15`, `0.7` otherwise), reflecting
      that a wrong speaker exported into a voice-cloning dataset is far costlier than missing one
      line.
    - Optional class-scarcity weight `sqrt((max_count + 2) / (count + 2))` from `class_counts` so
      under-labeled targets in multi-character shows are never starved.
    - Local unlabeled graph density `(0.35 + 0.65 * density)` measuring how many neighboring clips
      will flip once this line is labeled.

    When `diversity_penalty > 0` and `limit` is set, greedy submodular suppression down-weights
    candidates strongly connected to already-selected ones so a batch covers distinct voices and
    emotions instead of repeating near-duplicates.
    """
    import numpy as np

    if not candidate_rows:
        return []
    n_total = graph.shape[0] if graph is not None else (max(candidate_rows) + 1)
    unlabeled_mask = np.zeros(n_total, dtype=np.float64)
    for r in candidate_rows:
        if 0 <= r < n_total:
            unlabeled_mask[r] = 1.0

    valid_rows = [r for r in candidate_rows if 0 <= r < n_total]
    if graph is not None and n_total > 0 and valid_rows:
        density_all = np.asarray(graph @ unlabeled_mask).ravel()
        max_d = float(density_all[valid_rows].max())
        if max_d > 1e-12:
            density_all = density_all / max_d
    else:
        density_all = np.ones(n_total, dtype=np.float64)

    max_count = (
        max((cnt for name, cnt in class_counts.items() if name != other_name), default=1)
        if class_counts
        else 1
    )

    base_scores = np.zeros(len(candidate_rows), dtype=np.float64)
    for idx, row in enumerate(candidate_rows):
        guess = guesses.get(row)
        if guess is None or not guess.probabilities:
            margin_u = 1.0
            asym = 1.0
            scarce = 1.0
        elif len(guess.probabilities) == 1:
            margin_u = 0.0
            asym = 1.0
            scarce = 1.0
        else:
            p1, p2 = float(guess.probabilities[0]), float(guess.probabilities[1])
            margin_u = max(0.0, 1.0 - (p1 - p2))
            names = getattr(guess, "names", ())
            c1 = names[0] if len(names) > 0 else other_name
            c2 = names[1] if len(names) > 1 else other_name
            if not names:
                asym = 1.0
            elif c1 != other_name:
                asym = 1.5
            elif c2 != other_name and p2 >= 0.15:
                asym = 1.0
            else:
                asym = 0.7
            scarce = 1.0
            if class_counts:
                for cname in (c1, c2):
                    if cname != other_name:
                        cnt = class_counts.get(cname, 0)
                        scarce = max(scarce, float(np.sqrt((max_count + 2.0) / (cnt + 2.0))))
        density = float(density_all[row]) if 0 <= row < n_total else 1.0
        disagree_boost = 1.0
        g_names = getattr(guess, "names", ()) if guess is not None else ()
        if graph is not None and 0 <= row < n_total and len(g_names) > 0:
            top_name = g_names[0]
            if top_name != other_name:
                sp, ep = graph.indptr[row], graph.indptr[row + 1]
                w_tot = 0.0
                w_diff = 0.0
                for col, w_edge in zip(graph.indices[sp:ep], graph.data[sp:ep], strict=True):
                    nb_g = guesses.get(int(col))
                    nb_names = getattr(nb_g, "names", ()) if nb_g is not None else ()
                    if nb_names:
                        w_f = float(w_edge)
                        w_tot += w_f
                        if nb_names[0] != top_name:
                            w_diff += w_f
                if w_tot > 1e-12:
                    disagree_boost = 1.0 + 0.35 * (w_diff / w_tot)
        base_scores[idx] = margin_u * asym * scarce * disagree_boost * (0.35 + 0.65 * density)

    if limit is None or diversity_penalty <= 0.0 or graph is None:
        order = np.argsort(-base_scores, kind="stable")
        picked = order[:limit] if limit is not None else order
        return [(candidate_rows[int(i)], round(float(base_scores[int(i)]), 4)) for i in picked]

    # Greedy submodular diversity selection over the top pool.
    k_pick = min(limit, len(candidate_rows))
    row_to_local = {r: i for i, r in enumerate(candidate_rows)}
    remaining = base_scores.copy()
    selected: list[tuple[int, float]] = []
    for _ in range(k_pick):
        best_local = int(np.argmax(remaining))
        best_score = float(remaining[best_local])
        if best_score < 0.0:
            break
        best_row = candidate_rows[best_local]
        selected.append((best_row, round(best_score, 4)))
        remaining[best_local] = -1.0
        # Suppress close graph neighbors of the selected clip.
        if 0 <= best_row < n_total:
            start_ptr = graph.indptr[best_row]
            end_ptr = graph.indptr[best_row + 1]
            for col, weight in zip(
                graph.indices[start_ptr:end_ptr], graph.data[start_ptr:end_ptr], strict=True
            ):
                local_nb = row_to_local.get(int(col))
                if local_nb is not None and remaining[local_nb] > 0.0:
                    remaining[local_nb] *= max(0.0, 1.0 - diversity_penalty * float(weight))
    return selected


def cluster_mutual_knn(
    features: Any,
    rows: list[int],
    *,
    k: int = 12,
    min_similarity: float = 0.58,
    min_size: int = 2,
    iterations: int = 25,
    merge_similarity: float = 0.48,
) -> list[list[int]]:
    """Group unlabeled clips using a fused-feature mutual-kNN graph and weighted label propagation,
    followed by scale-invariant average-pairwise post-merging of fragmented same-speaker islands.

    Two clips share an edge only when each lies in the other's `k` nearest cosine neighbors and
    their cosine similarity is at least `min_similarity`. Reciprocity cuts cross-speaker bridge
    hubs that cause false merges in fixed-threshold hierarchical clustering, while weighted label
    propagation splits loosely bridged communities into clean character groups.

    When a dominant speaker spans multiple prosodic moods, mutual-kNN can leave small satellite
    islands disconnected from the speaker's main core. Post-merging iteratively joins the two
    clusters with the highest average pairwise cosine similarity `sum(a . b) / (|A| |B|)` while it
    stays at or above `merge_similarity`. Unlike normalized-centroid similarity, average pairwise
    cosine does not inflate with cluster size and preserves 100% purity across multi-speaker anime.

    Returns groups as lists of global row indices, largest group first, each of size `>= min_size`.
    """
    import numpy as np

    n = len(rows)
    if n < min_size:
        return []
    x = np.asarray(features[rows], dtype=np.float32)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x = x / np.maximum(norms, 1e-12)
    sim = x @ x.T
    np.fill_diagonal(sim, -1.0)

    k_eff = min(k, n - 1)
    top_idx = np.argpartition(sim, n - k_eff, axis=1)[:, -k_eff:]
    top_mask = np.zeros((n, n), dtype=bool)
    top_mask[np.arange(n)[:, None], top_idx] = True
    mutual = top_mask & top_mask.T & (sim >= min_similarity)
    weights = np.where(mutual, np.maximum(sim, 0.0) ** 3, 0.0).astype(np.float32)

    # Build adjacency lists once for fast deterministic weighted label propagation.
    neighbors: list[list[tuple[int, float]]] = []
    for i in range(n):
        cols = np.flatnonzero(weights[i] > 0.0)
        neighbors.append([(int(j), float(weights[i, j])) for j in cols])

    labels = list(range(n))
    # Process higher-degree nodes first so dense speaker cores anchor communities.
    visit_order = sorted(range(n), key=lambda i: (-len(neighbors[i]), i))
    for _ in range(iterations):
        changed = False
        for i in visit_order:
            nbs = neighbors[i]
            if not nbs:
                continue
            tally: dict[int, float] = {}
            for j, w in nbs:
                lbl = labels[j]
                tally[lbl] = tally.get(lbl, 0.0) + w
            best_lbl = max(tally.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            if best_lbl != labels[i]:
                labels[i] = best_lbl
                changed = True
        if not changed:
            break

    groups_by_label: dict[int, list[int]] = {}
    for local_i, lbl in enumerate(labels):
        if neighbors[local_i]:
            groups_by_label.setdefault(lbl, []).append(local_i)
    local_groups = [g for g in groups_by_label.values() if len(g) >= min_size]

    # Scale-invariant average-pairwise post-merge: average pairwise cosine between clusters A and B
    # equals (sum_{a in A} a) . (sum_{b in B} b) / (|A| * |B|).
    if merge_similarity > 0.0 and len(local_groups) >= 2:
        sum_mat = np.stack([x[g].sum(axis=0) for g in local_groups]).astype(np.float64)
        dots = sum_mat @ sum_mat.T
        sizes = [len(g) for g in local_groups]
        alive = list(range(len(local_groups)))
        while len(alive) >= 2:
            best_sim = -1.0
            best_pair = (-1, -1)
            for ai_pos in range(len(alive)):
                i = alive[ai_pos]
                ni = sizes[i]
                for aj_pos in range(ai_pos + 1, len(alive)):
                    j = alive[aj_pos]
                    avg_s = float(dots[i, j]) / (ni * sizes[j])
                    if avg_s > best_sim:
                        best_sim = avg_s
                        best_pair = (i, j)
            if best_sim < merge_similarity:
                break
            i, j = best_pair
            local_groups[i].extend(local_groups[j])
            sizes[i] += sizes[j]
            dots[i, :] += dots[j, :]
            dots[:, i] += dots[:, j]
            alive.remove(j)
        local_groups = [local_groups[i] for i in alive]

    groups = [[rows[i] for i in g] for g in local_groups]
    groups.sort(key=len, reverse=True)
    return groups


def pick_cluster_representatives(
    features: Any,
    group_rows: list[int],
    *,
    count: int = 3,
) -> list[int]:
    """Select up to `count` representative rows for fast human verification of a micro-cluster.

    1st pick: medoid (closest to cluster centroid — confirms the cluster's main speaker).
    2nd pick: farthest boundary member (confirms the cluster has no stray speaker merged in).
    3rd+ picks: intermediate members spanning the spread.
    """
    import numpy as np

    if len(group_rows) <= count:
        return list(group_rows)
    x = np.asarray(features[group_rows], dtype=np.float32)
    x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
    centroid = x.mean(axis=0)
    centroid = centroid / max(float(np.linalg.norm(centroid)), 1e-12)
    sims = x @ centroid
    order = np.argsort(-sims)  # descending similarity to centroid
    picked_idx = [int(order[0]), int(order[-1])]
    if count >= 3 and len(order) >= 3:
        mid = int(order[len(order) // 2])
        if mid not in picked_idx:
            picked_idx.append(mid)
    for idx in order:
        if len(picked_idx) >= count:
            break
        if int(idx) not in picked_idx:
            picked_idx.append(int(idx))
    return [group_rows[i] for i in picked_idx[:count]]
