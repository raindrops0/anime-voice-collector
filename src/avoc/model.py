"""Train one small classifier on the human labels that picks among the target characters and
"other". Then rank every clip that has a voiceprint.

Users only name the target characters. Everyone else is labeled "other" (see labels.py). The
classifier is a softmax regression (multinomial logistic regression: one score per choice, turned
into chances that add up to 1), so the chances shown for a clip add up to 100%.

**Labels that leave more than one choice.** "Other" means "none of the targets at the time". When a
target is added later, an old "other" label means "this new target, or other": it leaves two
choices. A clip the person said is "not A", and left unlabeled, leaves every choice but A. So each
labeled clip comes with the set of choices it may be (`answers`), and training raises the summed
chance of that set (partial-label likelihood). A set of one choice is an ordinary label. A target
character set up before the first "other" label makes every "other" label a set of one, which tells
the machine the most.

With only one target, this is the same model as the earlier logistic regression for that target
(see `STRENGTH`). The training set is only a few hundred to a few thousand clips, and one training
run takes well under a second. So every label change retrains everything; the last answer is only
used as the starting point.

**The classifier only picks among the characters it knows.** A voice that was never labeled may
still be guessed as some target character, and the confidence can still be fairly high. So there is
an extra similarity check: among the confirmed clips of the character the clip was assigned to,
the most similar one must be similar enough. The bar is not fixed. It is measured
from the current human labels: for each confirmed clip, take its highest similarity to the other
confirmed clips of the same character, and use a low-end value of those (the `FAMILIAR_QUANTILE`
percentile). Clips assigned to "other" skip this check, because a voice never seen is "other"
anyway.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from avoc.labels import OTHER

STRENGTH = 100.0
"""Regularization strength, as scikit-learn's `C` of a two-choice logistic regression. The value
picked when episodes 1 and 2 were held out in turn was between 30 and 1000. The middle value was
used. The softmax weights are held back by `sum(W**2) / STRENGTH`: with one target and "other",
that gives exactly the earlier logistic regression with `C=STRENGTH`."""

AUTO_CONFIDENCE = 0.6
"""A confidence at or above this number counts as "confident". The interface then stops asking the
person to confirm each clip one by one.

Measured on episode 3, back when the model chose among all characters: clips with confidence of at
least 0.6 made up 80% of clips, and 97% of those were right. Below 0.6, only a little over 30% were
right. After switching to a separate judgment for each target character, only teo was measured.
Across episodes 1 to 3, each held out in turn, at 0.6 the model missed 13 of 230 teo clips, and no
other character was wrongly accepted as teo.
"""


def select_by_purity_budget(
    scored: list[tuple[Any, float]],
    min_purity: float,
    *,
    min_confidence: float = AUTO_CONFIDENCE,
) -> list[tuple[Any, float]]:
    """Select `(item, calibrated_p)` pairs meeting both the per-clip confidence floor
    `p_i >= max(min_confidence, min_purity)` and the set purity guarantee `mean(p_i) >= min_purity`.

    Enforcing `p_i >= min_purity` per clip prevents hundreds of 0.9999 easy clips from subsidizing
    low-confidence (0.65–0.90) tail clips into a strict purity preset.
    """
    floor = max(float(min_confidence), float(min_purity))
    eligible = [(item, float(p)) for item, p in scored if float(p) >= floor - 1e-12]
    eligible.sort(key=lambda pair: -pair[1])
    return eligible


FAMILIAR_QUANTILE = 0.05
"""The percentile of each character's nearest-clip similarity used as the "similar enough" bar.
95% of confirmed clips pass this bar."""

MIN_GUESS_LABELS = 5
"""The machine starts guessing a target character once a person has confirmed this many of their
lines (and labeled at least one other line as not them). Measured with the frontier multi-model
ensemble and graph diffusion across three anime (`workspace-eromanga`, `workspace-mushoku`, and
7-target `workspace`): at 5 labels, recall already reaches 96%–99% on 2–3 target shows with
84%–99% precision at `>= 60%` and 97%–100% precision at `>= 90%`, while `MIN_FAMILIAR_LABELS` (20)
continues to gate automatic high-confidence status. At 3 labels, high-confidence precision drops
sharply on multi-target shows."""

MIN_FAMILIAR_LABELS = 20
"""If there are fewer confirmed clips than this, no reliable bar can be measured. In that case the
machine never counts as confident."""


@dataclass(frozen=True)
class Guess:
    names: tuple[str, ...]
    """All target characters plus "other", sorted from most similar to least similar."""
    probabilities: tuple[float, ...]
    """The chance of each name. They add up to 1; a target the machine does not guess yet gets 0."""
    similarity: float
    """Cosine similarity (a score for how alike two voiceprints are) to the most similar confirmed
    clip of the most similar target character."""
    familiar: bool | None
    """When the top-ranked name is a target character: whether the similarity passed the bar. If it
    did not, this may be a person not seen before. When the top-ranked name is "other", this check
    is skipped and counted as passed. It is None when there are too few labels to measure a bar."""

    @property
    def confidence(self) -> float:
        return self.probabilities[0]

    def p(self, name: str) -> float:
        return self.probabilities[self.names.index(name)] if name in self.names else 0.0


@dataclass(frozen=True)
class Weights:
    """A trained softmax regression: the names of its choices, then the weights and offsets."""

    names: tuple[str, ...]
    weights: Any
    offsets: Any


@dataclass(frozen=True)
class Trained:
    guesses: dict[int, Guess]
    threshold: float | None
    weights: Weights | None = None


def _topk_count(other_count: int) -> int:
    """How many nearest confirmed clips to average for the familiarity check: up to 5, scaling
    with the character's confirmed count so one noisy clip cannot pass or skew the bar."""
    return min(5, max(1, other_count // 10))


def _topk_mean(similarity: Any, k: int) -> Any:
    """Row-wise mean of the `k` largest similarities, clamped to at least -1.0."""
    import numpy as np

    cols = similarity.shape[1]
    if k <= 1 or cols <= 1:
        return np.maximum(similarity.max(axis=1), -1.0)
    k = min(k, cols)
    top = np.partition(similarity, cols - k, axis=1)[:, -k:]
    return np.maximum(top.mean(axis=1), -1.0)


def _role_threshold(features: Any, rows: list[int]) -> float | None:
    """Per-character familiarity bar: the `FAMILIAR_QUANTILE` percentile of each confirmed clip's
    top-k mean similarity to the other confirmed clips of the same character."""
    import numpy as np

    if len(rows) < MIN_FAMILIAR_LABELS:
        return None
    labeled = features[rows]
    similarity = labeled @ labeled.T
    np.fill_diagonal(similarity, -np.inf)
    scores = _topk_mean(similarity, _topk_count(len(rows) - 1))
    return float(np.quantile(scores, FAMILIAR_QUANTILE))


def familiar_threshold(features: Any, rows: list[int], names: list[str]) -> float | None:
    """For each confirmed clip, its top-k mean similarity to the other confirmed clips of the same
    character. Then take a low-end percentile of those values."""
    import numpy as np

    if len(rows) < MIN_FAMILIAR_LABELS:
        return None
    by_role: dict[str, list[int]] = {}
    for row, name in zip(rows, names, strict=True):
        by_role.setdefault(name, []).append(row)
    best: list[Any] = []
    for role_rows in by_role.values():
        if len(role_rows) < 2:
            continue
        labeled = features[role_rows]
        similarity = labeled @ labeled.T
        np.fill_diagonal(similarity, -np.inf)
        best.append(_topk_mean(similarity, _topk_count(len(role_rows) - 1)))
    if not best:
        return None
    pooled = np.concatenate(best)
    if len(pooled) < MIN_FAMILIAR_LABELS:
        return None
    return float(np.quantile(pooled, FAMILIAR_QUANTILE))


def guessed_targets(
    targets: list[str], answers: dict[int, frozenset[str]], min_labels: int = MIN_GUESS_LABELS
) -> list[str]:
    """The targets the machine guesses: at least `min_labels` clips are surely them, and at least
    one labeled clip is surely not them. With fewer of their lines the guesses are barely better
    than calling everyone "other"; with no one known not to be them, every line would come out as
    theirs."""
    return [
        t
        for t in targets
        if sum(s == {t} for s in answers.values()) >= min_labels
        and any(t not in s for s in answers.values())
    ]


def fit(
    features: Any,
    choices: Any,
    device: str = "cpu",
    start: tuple[Any, Any] | None = None,
) -> tuple[Any, Any]:
    """Fit a softmax regression with partial labels. `choices[i, c]` is True when row i may be
    choice c. Training lowers `-log(sum of the chances of the row's choices)`, summed over rows,
    plus `sum(W**2) / STRENGTH`. Computed with L-BFGS in 64-bit floats, on `device` ("cpu" or
    "cuda"). Returns the weights and the offsets as NumPy arrays. Without torch installed (the
    online demo, see avoc.app.demo) the same sum is lowered with SciPy on the CPU."""
    if device == "cpu":
        return _fit_scipy(features, choices, start)
    try:
        import torch
    except ImportError:
        return _fit_scipy(features, choices, start)

    x = torch.as_tensor(features, dtype=torch.float64, device=device)
    allowed = torch.as_tensor(choices, dtype=torch.bool, device=device)
    width, count = x.shape[1], allowed.shape[1]
    if start is None:
        w = torch.zeros(width, count, dtype=torch.float64, device=device)
        b = torch.zeros(count, dtype=torch.float64, device=device)
    else:
        w, b = (torch.as_tensor(a, dtype=torch.float64, device=device) for a in start)
    w.requires_grad_(True)
    b.requires_grad_(True)
    solver = torch.optim.LBFGS(
        [w, b],
        max_iter=2000,
        tolerance_grad=1e-9,
        tolerance_change=1e-12,
        history_size=20,
        line_search_fn="strong_wolfe",
    )

    def loss() -> Any:
        solver.zero_grad()
        scores = x @ w + b
        kept = torch.logsumexp(scores.masked_fill(~allowed, -torch.inf), dim=1)
        total = (torch.logsumexp(scores, dim=1) - kept).sum() + (w * w).sum() / STRENGTH
        total.backward()
        return total

    solver.step(loss)
    return w.detach().cpu().numpy(), b.detach().cpu().numpy()


def _fit_scipy(features: Any, choices: Any, start: tuple[Any, Any] | None) -> tuple[Any, Any]:
    """`fit` in NumPy and SciPy, for a server without torch."""
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import logsumexp

    x = np.asarray(features, dtype=np.float64)
    allowed = np.asarray(choices, dtype=bool)
    width, count = x.shape[1], allowed.shape[1]
    if start is None:
        theta = np.zeros((width + 1) * count)
    else:
        theta = np.concatenate([np.asarray(start[0], np.float64).ravel(), start[1]])

    def loss(theta: Any) -> tuple[float, Any]:
        w, b = theta[: width * count].reshape(width, count), theta[width * count :]
        scores = x @ w + b
        whole = logsumexp(scores, axis=1)
        masked = np.where(allowed, scores, -np.inf)
        kept = logsumexp(masked, axis=1)
        total = (whole - kept).sum() + (w * w).sum() / STRENGTH
        # The gradient by the scores: all chances, less the chances among the allowed choices.
        grad = np.exp(scores - whole[:, None]) - np.exp(masked - kept[:, None])
        return total, np.concatenate([(x.T @ grad + 2 * w / STRENGTH).ravel(), grad.sum(0)])

    found = minimize(
        loss,
        theta,
        jac=True,
        method="L-BFGS-B",
        options={"maxiter": 2000, "gtol": 1e-9, "ftol": 1e-13},
    )
    return found.x[: width * count].reshape(width, count), found.x[width * count :]


def adaptive_kernel_lambda(num_labels: int) -> float:
    """Sample-size-adaptive L2 regularization for the dual RBF-cosine kernel classifier.

    Tighter regularization (`0.25`) prevents high-dimensional overfitting at 10-30 labels,
    relaxing smoothly to `0.06` once hundreds of labels are available.
    """
    return float(max(0.06, min(0.25, 25.0 / max(1, num_labels))))


def fit_kernel(
    features: Any,
    train_rows: list[int],
    choices: Any,
    lam: float | None = None,
    gamma: float = 4.0,
    rbf_weight: float = 0.4,
) -> Any:
    """Hybrid linear + RBF-cosine kernel softmax regression solved in the dual space.

    For unit-norm voiceprints, `exp(gamma * (cos - 1))` is the exact Gaussian RBF kernel. Blending
    it with the linear cosine kernel lets one target character span multiple emotion sub-clusters
    and lets "other" surround target characters non-linearly, while keeping optimization size at
    `(len(train_rows) + 1) * classes` regardless of feature width.
    """
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import logsumexp

    reg = adaptive_kernel_lambda(len(train_rows)) if lam is None else float(lam)
    x = np.asarray(features, dtype=np.float64)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x_norm = x / np.maximum(norms, 1e-12)
    x_tr = x_norm[train_rows]
    cos_tr = np.clip(x_tr @ x_tr.T, -1.0, 1.0)
    k_tr = (1.0 - rbf_weight) * cos_tr + rbf_weight * np.exp(gamma * (cos_tr - 1.0))

    allowed = np.asarray(choices, dtype=bool)
    n, count = allowed.shape
    theta0 = np.zeros((n + 1) * count, dtype=np.float64)

    def loss(theta: Any) -> tuple[float, Any]:
        alpha = theta[: n * count].reshape(n, count)
        bias = theta[n * count :]
        scores = k_tr @ alpha + bias
        whole = logsumexp(scores, axis=1)
        masked = np.where(allowed, scores, -np.inf)
        kept = logsumexp(masked, axis=1)
        grad_s = np.exp(scores - whole[:, None]) - np.exp(masked - kept[:, None])
        ka = k_tr @ alpha
        total = float((whole - kept).sum()) + 0.5 * reg * float(np.sum(alpha * ka))
        grad_a = k_tr @ (grad_s + reg * alpha)
        grad_b = grad_s.sum(axis=0)
        return total, np.concatenate([grad_a.ravel(), grad_b])

    found = minimize(
        loss,
        theta0,
        jac=True,
        method="L-BFGS-B",
        options={"maxiter": 500, "gtol": 1e-8, "ftol": 1e-12},
    )
    alpha = found.x[: n * count].reshape(n, count)
    bias = found.x[n * count :]
    cos_all = np.clip(x_norm @ x_tr.T, -1.0, 1.0)
    k_all = (1.0 - rbf_weight) * cos_all + rbf_weight * np.exp(gamma * (cos_all - 1.0))
    return k_all @ alpha + bias


def whiten_features(
    features: Any,
    *,
    power: float = 0.25,
    shrink: float = 0.05,
) -> Any:
    """Apply unsupervised show-level shrinkage power-whitening to voiceprints.

    Computes `(X^T X / N + shrink * I)^(-power)` via economy SVD without centering (preserving
    the origin of unit-norm voiceprints) and L2-normalizes each row. Flattens shared show-wide
    recording directions so multi-character shows with similar voices separate more cleanly.
    """
    import numpy as np

    x = np.asarray(features, dtype=np.float64)
    if x.ndim != 2 or len(x) == 0 or x.shape[1] == 0:
        return np.asarray(features, dtype=np.float32)
    if len(x) < 30:
        norms = np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
        return (x / norms).astype(np.float32)
    _, s, vt = np.linalg.svd(x, full_matrices=False)
    eig = (s * s) / max(1, len(x))
    scale = (eig + shrink) ** (-power)
    base = shrink ** (-power)
    proj = x @ vt.T
    out = x * base + (proj * (scale - base)) @ vt
    norms = np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)
    return (out / norms).astype(np.float32)


def adapt_subspace(
    features: Any,
    class_rows: dict[str, list[int]],
    *,
    lam: float = 0.05,
    between_boost: float = 0.3,
) -> Any:
    """Adapt voiceprint metric space with low-rank WCCN and between-target Fisher boost.

    Compresses within-character variance across emotions and episodes via `(S_W + lam * I)^(-1/2)`
    using an exact low-rank SVD, then mildly amplifies the subspace spanned by target centroids
    when at least two targets are available. Always L2-normalizes the output rows.
    """
    import numpy as np

    x = np.asarray(features, dtype=np.float64)
    if len(x) == 0 or x.ndim != 2 or x.shape[1] == 0:
        return np.asarray(features, dtype=np.float32)

    diffs = []
    centroids = []
    for rows in class_rows.values():
        if len(rows) < 2:
            continue
        xc = x[rows]
        mu = xc.mean(axis=0, keepdims=True)
        diffs.append((xc - mu) / np.sqrt(len(rows)))
        centroids.append(mu[0])
    if not diffs:
        norms = np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
        return (x / norms).astype(np.float32)

    c_mat = np.vstack(diffs) / np.sqrt(len(diffs))
    _, s, vt = np.linalg.svd(c_mat, full_matrices=False)
    eig = s * s
    factor = 1.0 - np.sqrt(lam / (eig + lam))
    out = x - ((x @ vt.T) * factor) @ vt

    if between_boost > 0.0 and len(centroids) >= 2:
        cent = np.vstack(centroids)
        cent_w = cent - ((cent @ vt.T) * factor) @ vt
        cent_w -= cent_w.mean(axis=0, keepdims=True)
        _, sb, vb = np.linalg.svd(cent_w, full_matrices=False)
        keep = sb > 1e-6
        if keep.any():
            vb = vb[keep]
            out = out + between_boost * ((out @ vb.T) @ vb)

    norms = np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)
    return (out / norms).astype(np.float32)


def build_affinity_graph(
    features: Any,
    scene_edges: list[tuple[int, int]] | None = None,
    k: int = 15,
    power: float = 3.0,
    scene_weight: float = 0.05,
    min_similarity: float = 0.25,
) -> Any:
    """Build a symmetric normalized sparse affinity matrix over all voiceprints.

    Each clip connects to its `k` nearest cosine neighbors above `min_similarity` (weighted by
    `cos ** power`), plus optional weak edges between consecutive lines in the same scene.
    Dropping edges below `min_similarity` keeps isolated outliers from getting artificially
    connected by degree normalization.
    """
    import numpy as np
    from scipy.sparse import coo_matrix, csr_matrix, diags

    n = len(features)
    if n < 2:
        return csr_matrix((n, n), dtype=np.float32)
    x = np.asarray(features, dtype=np.float32)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    x = x / np.maximum(norms, 1e-12)

    k_eff = min(k, n - 1)
    # Process in chunks to keep peak memory small on large multi-season workspaces.
    row_parts: list[Any] = []
    col_parts: list[Any] = []
    val_parts: list[Any] = []
    chunk = 1024
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        sim = x[start:end] @ x.T
        local_rows = np.arange(end - start)
        sim[local_rows, start + local_rows] = -np.inf
        top_idx = np.argpartition(sim, n - k_eff, axis=1)[:, -k_eff:]
        top_sim = sim[local_rows[:, None], top_idx]
        weights = np.where(top_sim >= min_similarity, np.maximum(top_sim, 0.0) ** power, 0.0)
        row_ids = np.repeat(np.arange(start, end, dtype=np.int32), k_eff)
        flat_w = weights.astype(np.float32).ravel()
        keep = flat_w > 0.0
        if keep.any():
            row_parts.append(row_ids[keep])
            col_parts.append(top_idx.astype(np.int32).ravel()[keep])
            val_parts.append(flat_w[keep])

    if scene_edges and scene_weight > 0.0:
        valid = [(a, b) for a, b in scene_edges if 0 <= a < n and 0 <= b < n and a != b]
        if valid:
            a_arr = np.array([a for a, _ in valid], dtype=np.int32)
            b_arr = np.array([b for _, b in valid], dtype=np.int32)
            w_arr = np.full(len(valid), scene_weight, dtype=np.float32)
            row_parts.extend([a_arr, b_arr])
            col_parts.extend([b_arr, a_arr])
            val_parts.extend([w_arr, w_arr])

    if not val_parts:
        return csr_matrix((n, n), dtype=np.float32)

    w = coo_matrix(
        (np.concatenate(val_parts), (np.concatenate(row_parts), np.concatenate(col_parts))),
        shape=(n, n),
        dtype=np.float32,
    ).tocsr()
    w = (w + w.T) * 0.5
    deg = np.asarray(w.sum(axis=1)).ravel()
    inv_sqrt = np.where(deg > 1e-12, 1.0 / np.sqrt(np.maximum(deg, 1e-12)), 0.0).astype(np.float32)
    d = diags(inv_sqrt)
    return (d @ w @ d).tocsr()


def diffuse_scores(scores: Any, graph: Any, alpha: float = 0.35, steps: int = 10) -> Any:
    """Propagate per-clip class scores across the affinity graph via power iteration."""
    import numpy as np

    if graph is None or alpha <= 0.0 or steps <= 0:
        return scores
    base = np.asarray(scores, dtype=np.float64)
    current = base.copy()
    keep = 1.0 - alpha
    for _ in range(steps):
        current = alpha * (graph @ current) + keep * base
    return current


def calibrate_temperature(
    features: Any,
    choices: Any,
    device: str = "cpu",
    folds: int = 5,
    *,
    all_features: Any = None,
    train_rows: list[int] | None = None,
    graph: Any = None,
    prior_logits: Any = None,
    diffusion_alpha: float = 0.65,
    diffusion_steps: int = 15,
    kernel_weight: float = 0.0,
) -> float:
    """Estimate a scalar temperature `T` by out-of-fold partial-label negative log-likelihood.

    When `graph` and `all_features` / `train_rows` are provided, calibration runs *after* text
    priors and graph diffusion so `T` compensates for diffusion variance shrinkage. A weak L2 prior
    on `log(T)` keeps calibration stable in few-shot regimes. Returns `1.0` when there are too few
    labels to fold cleanly.
    """
    import numpy as np
    from scipy.optimize import minimize_scalar
    from scipy.special import logsumexp

    n = len(choices)
    if n < max(15, folds * 3):
        return 1.0
    oof_scores = np.zeros((n, choices.shape[1]), dtype=np.float64)
    # Deterministic per-class stratified round-robin folds so small targets stay represented.
    fold_id = np.empty(n, dtype=np.int32)
    single_mask = choices.sum(axis=1) == 1
    for c in range(choices.shape[1]):
        idx = np.flatnonzero(single_mask & choices[:, c])
        fold_id[idx] = np.arange(len(idx)) % folds
    multi_idx = np.flatnonzero(~single_mask)
    if len(multi_idx):
        fold_id[multi_idx] = np.arange(len(multi_idx)) % folds
    use_full = all_features is not None and train_rows is not None
    for fold in range(folds):
        val_mask = fold_id == fold
        tr_mask = ~val_mask
        if not tr_mask.any() or not val_mask.any():
            continue
        if use_full:
            tr_rows = [train_rows[i] for i in np.flatnonzero(tr_mask)]
            val_rows = [train_rows[i] for i in np.flatnonzero(val_mask)]
            if kernel_weight > 0.0:
                scores = fit_kernel(
                    all_features, tr_rows, choices[tr_mask], rbf_weight=kernel_weight
                )
            else:
                w_f, b_f = fit(all_features[tr_rows], choices[tr_mask], device=device)
                scores = all_features @ w_f + b_f
            if prior_logits is not None:
                scores = scores + np.asarray(prior_logits, dtype=np.float64)
            if graph is not None and diffusion_alpha > 0.0:
                scores = diffuse_scores(scores, graph, alpha=diffusion_alpha, steps=diffusion_steps)
            oof_scores[val_mask] = scores[val_rows]
        else:
            w_f, b_f = fit(features[tr_mask], choices[tr_mask], device=device)
            oof_scores[val_mask] = features[val_mask] @ w_f + b_f

    allowed = np.asarray(choices, dtype=bool)

    def nll(log_t: float) -> float:
        temp = float(np.exp(log_t))
        scaled = oof_scores / temp
        whole = logsumexp(scaled, axis=1)
        kept = logsumexp(np.where(allowed, scaled, -np.inf), axis=1)
        return float((whole - kept).sum()) + 0.5 * (log_t * log_t)

    res = minimize_scalar(nll, bounds=(-2.5, 1.5), method="bounded")
    return float(np.exp(res.x))


def train_and_predict(
    features: Any,
    targets: list[str],
    answers: dict[int, frozenset[str]],
    rejects: dict[int, set[str]],
    min_labels: int = MIN_GUESS_LABELS,
    device: str = "cpu",
    start: Weights | None = None,
    *,
    graph: Any = None,
    diffusion_alpha: float = 0.35,
    diffusion_steps: int = 10,
    kernel_weight: float = 0.0,
    calibrate: bool = False,
    temperature: float | None = None,
    open_set_weight: float = 0.0,
    prior_logits: Any = None,
) -> Trained:
    """Give a prediction for each row of the voiceprint table.

    `answers` maps each labeled row to the names it may be: target characters and `OTHER`. One
    name is an ordinary label; more than one is what an old "other" label or a "not this
    character" leaves open. `rejects` lists the rows and characters where the person said "not
    this character". On those rows, that character's chance is 0 and the rest are scaled back up
    to 1. Only the targets of `guessed_targets` are choices; a clip that may be a target not
    guessed yet may be "other" in their place. `start` is the last training's answer; it is used
    as the starting point when the choices are the same.

    Optional frontier extensions (all composable in log-odds space):
    - `kernel_weight > 0`: uses dual-space hybrid linear + RBF-cosine kernel softmax.
    - `calibrate=True`: scales logits by out-of-fold temperature `T`.
    - `prior_logits`: additive `(N, len(guessed) + 1)` log-prior from orthogonal cues (text/visual).
    - `graph`: precomputed sparse kNN + scene affinity matrix for transductive score diffusion.
    """
    import numpy as np

    if not targets or len(features) == 0:
        return Trained({}, None)
    positives = {t: [r for r, s in answers.items() if s == {t}] for t in targets}
    threshold = familiar_threshold(
        features,
        [r for t in targets for r in positives[t]],
        [t for t in targets for _ in positives[t]],
    )
    guessed = guessed_targets(targets, answers, min_labels)
    if not guessed:
        return Trained({}, threshold)

    names = (*guessed, OTHER)
    rows, choices = [], []
    for row, may in answers.items():
        allowed = [name in may for name in guessed]
        allowed.append(OTHER in may or any(n not in guessed for n in may))
        if not all(allowed):
            rows.append(row)
            choices.append(allowed)
    choice_arr = np.array(choices, dtype=bool)
    begin = (start.weights, start.offsets) if start and start.names == names else None
    if kernel_weight > 0.0:
        scores = fit_kernel(features, rows, choice_arr, rbf_weight=kernel_weight)
        w, b = None, None
    else:
        w, b = fit(features[rows], choice_arr, device, begin)
        scores = features @ w + b
    if prior_logits is not None:
        scores = scores + np.asarray(prior_logits, dtype=np.float64)
    if graph is not None and diffusion_alpha > 0.0:
        scores = diffuse_scores(scores, graph, alpha=diffusion_alpha, steps=diffusion_steps)
    if temperature is not None and temperature > 0.0:
        scores = scores / float(temperature)
    elif calibrate:
        temp = calibrate_temperature(
            features[rows],
            choice_arr,
            device=device,
            all_features=features,
            train_rows=rows,
            graph=graph,
            prior_logits=prior_logits,
            diffusion_alpha=diffusion_alpha,
            diffusion_steps=diffusion_steps,
            kernel_weight=kernel_weight,
        )
        scores = scores / temp
    # Top-k mean similarity of each row to the closest confirmed clips of each guessed target.
    # A confirmed clip is not compared with itself. Each target with enough confirmed clips gets
    # its own bar so an expressive character and a steady one do not skew each other; smaller
    # targets fall back to the pooled bar.
    x_f = np.asarray(features, dtype=np.float32)
    x_f = x_f / np.maximum(np.linalg.norm(x_f, axis=1, keepdims=True), 1e-12)
    nearest = np.full((len(features), len(guessed)), -1.0)
    per_target: dict[str, float] = {}
    pos_stds: list[float] = []
    for k, target in enumerate(guessed):
        pos = positives[target]
        similarity = x_f @ x_f[pos].T
        similarity[pos, np.arange(len(pos))] = -np.inf
        topk = _topk_count(len(pos) - 1) if len(pos) > 1 else 1
        nearest[:, k] = _topk_mean(similarity, topk)
        pos_stds.append(max(0.05, float(np.std(nearest[pos, k]))))
        if len(pos) >= MIN_FAMILIAR_LABELS:
            per_target[target] = float(np.quantile(nearest[pos, k], FAMILIAR_QUANTILE))

    if open_set_weight > 0.0 and len(features) >= 20:
        # Fold local target-manifold deficit and background density ratio directly into logits
        # so unseen speakers naturally receive lower target posterior probability.
        bg_k = min(15, len(x_f) - 1)
        bg_sim = np.empty(len(x_f), dtype=np.float64)
        for st in range(0, len(x_f), 1024):
            en = min(len(x_f), st + 1024)
            sm = x_f[st:en] @ x_f.T
            sm[np.arange(en - st), np.arange(st, en)] = -np.inf
            bg_sim[st:en] = _topk_mean(sm, bg_k)
        z_open = np.zeros_like(scores, dtype=np.float64)
        for k, target in enumerate(guessed):
            bar_k = per_target.get(target, threshold)
            if bar_k is not None:
                deficit = np.minimum(0.0, (nearest[:, k] - bar_k) / pos_stds[k])
            else:
                deficit = 0.0
            z_open[:, k] = deficit + 0.5 * (nearest[:, k] - bg_sim)
        scores = scores + float(open_set_weight) * z_open

    scores = scores - scores.max(axis=1, keepdims=True)
    chances = np.exp(scores)
    chances /= chances.sum(axis=1, keepdims=True)

    if rejects:
        guessed_idx = {name: i for i, name in enumerate(guessed)}
        for row, rejected_names in rejects.items():
            if row < len(chances):
                for name in rejected_names:
                    idx = guessed_idx.get(name)
                    if idx is not None:
                        chances[row, idx] = 0.0
                total = float(chances[row].sum())
                if total > 0.0:
                    chances[row] /= total

    best_idx = np.argmax(chances[:, :-1], axis=1)
    order = np.argsort(-chances, axis=1, kind="stable")
    unguessed = tuple(t for t in targets if t not in guessed)
    zero_pad = (0.0,) * len(unguessed)
    bars = [per_target.get(t, threshold) for t in guessed]

    guesses = {}
    for row in range(len(features)):
        row_order = order[row]
        row_probs = chances[row]
        top_names = tuple(names[i] for i in row_order) + unguessed
        top_probs = tuple(round(float(row_probs[i]), 4) for i in row_order) + zero_pad
        best = int(best_idx[row])
        close = float(nearest[row, best])
        bar = bars[best]
        familiar = None if bar is None else (top_names[0] == OTHER or close >= bar)
        guesses[row] = Guess(
            names=top_names,
            probabilities=top_probs,
            similarity=round(close, 4),
            familiar=familiar,
        )
    weights = Weights(names, w, b) if w is not None and b is not None else None
    return Trained(guesses, threshold, weights)
