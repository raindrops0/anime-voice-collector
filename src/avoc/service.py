"""Workspace operations shared by the web app, command line and agent tools."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import math
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from avoc import edit_features, quality
from avoc.active import active_learning_order, cluster_mutual_knn, pick_cluster_representatives
from avoc.adding import Adding
from avoc.labels import IGNORED, OTHER, LabelStore
from avoc.language import Words, say
from avoc.model import (
    AUTO_CONFIDENCE,
    MIN_GUESS_LABELS,
    Guess,
    Weights,
    adapt_subspace,
    build_affinity_graph,
    calibrate_temperature,
    guessed_targets,
    select_by_purity_budget,
    train_and_predict,
    whiten_features,
)
from avoc.project import free_export_folder as free_export_folder
from avoc.project import read_json, resolve_device, write_json
from avoc.signals import text_prior_logits
from avoc.video import (
    PICTURE_PAD,
    copy_ready,
)
from avoc.workspace import DEFAULT_MODELS, GROUPING_MODEL, Clip, load_workspace

PURPOSES = ("tts", "audio")
"""What the voices can be collected for; see `AppState.purpose`."""
GROUP_THRESHOLD = 0.70
"""The Groups view uses anime-va's threshold."""
MAYBE_FLOOR = 0.15
"""The "possibly missed" list in the Characters view only includes clips whose chance of being the
target is at least this number."""
MAYBE_SIMILARITY_FLOOR = 0.35
"""Minimum voiceprint similarity for the cold-start "possibly missed" list before
`MIN_GUESS_LABELS`."""
UNUSABLE = Words("人标了质量低", "marked low quality")
"""Why a clip someone marked low quality was skipped on export, as written in rejected.tsv."""
MAYBE_LIMIT = 100
"""The "possibly missed" list shows at most this many clips, most likely first."""


_CODE_STAMP_CACHE: tuple[float, float] | None = None
_CODE_STAMP_TTL = 5.0


def _code_stamp() -> float:
    """When the program's own Python files last changed. The page files are read from disk on
    every request, so after an update (git pull) a running server would serve the new page with
    its old code; comparing this stamp with the one at start tells the page to ask for a
    restart."""
    global _CODE_STAMP_CACHE
    now = time.monotonic()
    if _CODE_STAMP_CACHE is not None and now - _CODE_STAMP_CACHE[0] < _CODE_STAMP_TTL:
        return _CODE_STAMP_CACHE[1]
    stamp = max(p.stat().st_mtime for p in Path(__file__).parent.rglob("*.py"))
    _CODE_STAMP_CACHE = (now, stamp)
    return stamp


@dataclass
class _Adaptation:
    """Keep the fitted voice features, graph and confidence scale together."""

    workspace_version: int
    targets: tuple[str, ...]
    answers: dict[int, frozenset[str]]
    features: Any
    graph: Any
    temperature: float | None

    def reusable(
        self, version: int, targets: tuple[str, ...], answers: dict[int, frozenset[str]]
    ) -> bool:
        # Batch new examples, but never train on withdrawn or corrected answers.
        return (
            version == self.workspace_version
            and targets == self.targets
            and len(answers) - len(self.answers) < max(10, len(self.answers) // 5)
            and self.answers.items() <= answers.items()
        )


class WorkspaceService:
    def __init__(
        self,
        root: Path,
        models: tuple[str, ...] = DEFAULT_MODELS,
        grouping: str = GROUPING_MODEL,
        device: str = "cpu",
        background: bool = False,
    ) -> None:
        """`background` turns on the jobs that run by themselves: downloading the low-quality
        hint's starter (`_quality_setup`) and making whole-episode copies (`_copy_loop`). Off in
        tests, which have nothing to download and no real video."""
        self.models, self.grouping_model = models, grouping
        self.device = resolve_device(device)
        """Where the classifier is trained: "cuda" or "cpu"."""
        self.code_stamp = _code_stamp()
        self._base_workspace = load_workspace(root, models, grouping)
        self.workspace = self._base_workspace
        self._workspace_version = 1
        self._workspace_epoch = 1
        self.store = LabelStore(self.workspace.labels_dir)
        self.background = background
        self.demo = False
        """Set by the online demo (avoc.app.demo): adding episodes and exporting are turned off,
        and the page says it is a demo."""
        self.adding = Adding(root, self._on_episode_added)
        self.adding.drop_records(set(self.workspace.episodes))
        self.lock = threading.RLock()
        self._reembed_cond = threading.Condition(threading.Lock())
        self._reembed_pending: dict[str, tuple[float, float]] = {}
        self._reembed_started = False
        self._reembed_stop = False
        self._reembed_proc: subprocess.Popen[str] | None = None
        from avoc.operations import Operations

        self.operations = Operations(self)
        from avoc.jobs import Jobs

        self.jobs = Jobs(self.store.path, self.adding if background else None)
        self._starter: quality.Starter | None = None
        self._reset_model_and_caches()
        from avoc.playback import Playback

        self.playback = Playback(self)
        if self.background and not self.demo:
            from avoc.workspaces import remember_workspace

            with contextlib.suppress(OSError):
                remember_workspace(root)
        self._apply_edit_overrides()
        self.retrain()
        if background:
            threading.Thread(target=self._quality_setup, daemon=True).start()

    def _on_episode_added(self, name: str) -> None:
        self.reload()
        if self.background and name in self.workspace.episodes:
            self.playback.want_copy(name)

    def _reset_model_and_caches(self) -> None:
        self._weights: Weights | None = None
        self._trained_revision = -1
        self.guesses: dict[int, Guess] = {}
        self.trained: dict[str, Any] = {}
        self.tags: dict[str, str | None] = {}
        self.low: dict[str, float] = {}
        self._quality_model: quality.Starter | None = None
        self._mil_model: quality.MILModel | None = None
        self._quality_cal: tuple[float, float] = (1.0, 0.0)
        self._quality_cal_count: int = -1
        self._quality_cal_mil: bool = False
        self._whitened_cache: tuple[int, Any] | None = None
        self._subspace_cache: _Adaptation | None = None
        self._quality_key: Any = None
        self._text_cache: dict[tuple[str, str | None], tuple[str, str | None]] = {}
        self._groups_cache: tuple[Any, list[list[str]]] | None = None
        self._graph_cache: tuple[int, Any] | None = None
        self.quality_info: dict[str, Any] = {}

    def _check_idle_for_switch(self) -> None:
        if self.adding.status()["state"] == "running" or bool(self.adding.waiting):
            raise ValueError(
                say(
                    "正在导入剧集，请等待完成或先停止后再切换工作区",
                    "An episode is being added; wait for it to finish or stop it before switching",
                )
            )
        for job in self.jobs.all():
            if job.get("state") in ("queued", "running", "cancelling"):
                raise ValueError(
                    say(
                        "有后台任务正在运行，请等待完成后再切换工作区",
                        "A background job is running; wait for it to finish before switching",
                    )
                )

    def switch_workspace(self, new_root: Path) -> dict[str, Any]:
        """Switch the running server in-place to another workspace folder. Refuses if an episode
        import or background job is currently active so work is never silently interrupted."""
        from avoc.jobs import Jobs
        from avoc.playback import Playback
        from avoc.workspace import detect_workspace_models
        from avoc.workspaces import remember_workspace

        if self.demo:
            raise ValueError(say("试用版不支持切换工作区", "The demo cannot switch workspaces"))
        with self.lock:
            self._check_idle_for_switch()
            resolved = new_root.expanduser().resolve()
            if not resolved.is_dir():
                raise ValueError(
                    say(
                        f"工作区文件夹不存在：{resolved}",
                        f"Workspace folder does not exist: {resolved}",
                    )
                )
            if resolved == self.workspace.root.resolve():
                with contextlib.suppress(OSError):
                    remember_workspace(resolved)
                return self.summary()

        models = detect_workspace_models(resolved)
        base = load_workspace(resolved, models, self.grouping_model)
        with self.lock:
            self._check_idle_for_switch()
            with self._reembed_cond:
                self._workspace_epoch += 1
                self._reembed_pending.clear()
                proc = self._reembed_proc
            if proc is not None:
                proc.terminate()
            self.playback.close()
            self.models = models
            self._base_workspace = base
            self.workspace = base
            self._workspace_version += 1
            self.store = LabelStore(self.workspace.labels_dir)
            self.adding = Adding(resolved, self._on_episode_added)
            self.adding.drop_records(set(self.workspace.episodes))
            self.jobs = Jobs(self.store.path, self.adding if self.background else None)
            self.playback = Playback(self)
            self._reset_model_and_caches()
            self._apply_edit_overrides()
            self.retrain()
            summary = self.summary()
        with contextlib.suppress(OSError):
            remember_workspace(resolved)
        return summary

    def reload(self) -> None:
        """Load the workspace again after an episode was added. Labels are kept as they are."""
        base = load_workspace(self.workspace.root, self.models, self.grouping_model)
        with self.lock:
            self._base_workspace = base
            self._apply_edit_overrides()
            self.retrain()
        self.adding.drop_records(set(base.episodes))

    def _apply_edit_overrides(self, *, requeue: bool = True) -> None:
        updated, missing = edit_features.apply_overrides(
            self._base_workspace,
            self.store.edits,
            self.workspace.labels_dir,
            self.models,
            self.grouping_model,
            forks=self.store.forks,
        )
        self.workspace = updated
        self._workspace_version += 1
        self._text_cache.clear()
        self._groups_cache = None
        self._graph_cache = None
        self._whitened_cache = None
        self._subspace_cache = None
        if requeue and missing and self.background and not self.demo:
            self._queue_reembed(missing)

    def _queue_reembed(self, items: list[tuple[str, float, float]]) -> None:
        with self._reembed_cond:
            if self._reembed_stop:
                return
            for clip_id, start, end in items:
                self._reembed_pending[clip_id] = (start, end)
            if not self._reembed_started:
                self._reembed_started = True
                threading.Thread(target=self._reembed_loop, daemon=True).start()
            self._reembed_cond.notify()

    def _reembed_loop(self) -> None:
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        while True:
            with self._reembed_cond:
                while not self._reembed_pending and not self._reembed_stop:
                    self._reembed_cond.wait()
                if self._reembed_stop:
                    return
                batch = dict(self._reembed_pending)
                self._reembed_pending.clear()
                epoch = self._workspace_epoch
            items: list[dict[str, Any]] = []
            with self.lock:
                if epoch != self._workspace_epoch:
                    continue
                missing_quality = set(self._base_workspace.quality_missing)
                for clip_id, (start, end) in batch.items():
                    clip = self.workspace.by_id.get(clip_id) or self._base_workspace.by_id.get(
                        clip_id
                    )
                    if clip is None:
                        continue
                    episode = self._base_workspace.episodes.get(clip.episode)
                    analysis = episode.get("analysis") if episode else None
                    if not analysis or not Path(analysis).is_file():
                        continue
                    items.append(
                        {
                            "id": clip_id,
                            "analysis": analysis,
                            "start": start,
                            "end": end,
                            "quality": clip.episode not in missing_quality
                            and self._base_workspace.quality is not None,
                        }
                    )
                payload = {
                    "labels_dir": str(self._base_workspace.labels_dir),
                    "items": items,
                    "models": list(self.models),
                    "grouping": self.grouping_model,
                    "device": self.device,
                }
            if not items:
                continue
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "avoc.edit_features"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=creationflags,
                )
            except OSError:
                continue
            with self._reembed_cond:
                if self._reembed_stop or epoch != self._workspace_epoch:
                    proc.terminate()
                    if self._reembed_stop:
                        return
                    continue
                self._reembed_proc = proc
            try:
                proc.communicate(json.dumps(payload))
            except OSError:
                continue
            finally:
                with self._reembed_cond:
                    if self._reembed_proc is proc:
                        self._reembed_proc = None
            if self._reembed_stop or proc.returncode != 0:
                continue
            with self.lock:
                if epoch != self._workspace_epoch:
                    continue
                self._apply_edit_overrides(requeue=False)
                self.retrain()

    # Model

    def _scene_edges(self) -> list[tuple[int, int]]:
        ws = self.workspace
        ordered = sorted(
            (c for c in ws.clips if c.row is not None),
            key=lambda c: (c.episode, c.start),
        )
        return [
            (a.row, b.row)
            for a, b in pairwise(ordered)
            if a.row is not None
            and b.row is not None
            and a.episode == b.episode
            and a.scene == b.scene
        ]

    def _affinity_graph(self) -> Any:
        """Cached sparse kNN + same-scene affinity matrix for transductive score diffusion.

        Built once per workspace load when there are enough voiceprints (>= 30) to form a
        meaningful manifold; smaller synthetic workspaces skip diffusion.
        """
        ws = self.workspace
        if len(ws.features) < 30:
            return None
        ws_ver = self._workspace_version
        if self._graph_cache is not None and self._graph_cache[0] == ws_ver:
            return self._graph_cache[1]
        graph = build_affinity_graph(ws.features, scene_edges=self._scene_edges())
        self._graph_cache = (ws_ver, graph)
        return graph

    def _whitened_features(self) -> Any:
        ws = self.workspace
        ws_ver = self._workspace_version
        if self._whitened_cache is not None and self._whitened_cache[0] == ws_ver:
            return self._whitened_cache[1]
        whitened = whiten_features(ws.features)
        self._whitened_cache = (ws_ver, whitened)
        return whitened

    def retrain_if_changed(self) -> None:
        if self.store.refresh():
            self._base_workspace = load_workspace(
                self.workspace.root, self.models, self.grouping_model
            )
            self._apply_edit_overrides()
        if self._trained_revision != self.store.revision:
            self.retrain()

    def retrain(self) -> None:
        """Each labeled clip gives the names it may be (see `train_and_predict`): its target, or
        "other" plus the targets added since it was labeled "other". A clip labeled as a
        character who is not a target is surely "other". "Not this character" takes that name
        out. Clips marked "low quality" are not used in training."""
        targets = self.store.targets()
        everyone = frozenset((*targets, OTHER))
        answers: dict[int, frozenset[str]] = {}
        rejects: dict[int, set[str]] = {}
        for clip_id, clip in self.workspace.by_id.items():
            if clip.row is None:
                continue
            rejected = self.store.rejects.get(clip_id, set())
            if rejected:
                rejects[clip.row] = set(rejected)
            name = self.store.labels.get(clip_id)
            if clip_id in self.store.unusable or name == IGNORED or (name is None and not rejected):
                continue
            if name is None:
                may = everyone
            elif name in targets:
                may = frozenset({name})
            elif name == OTHER:
                may = everyone - self.store.against.get(clip_id, set())
            else:
                may = frozenset({OTHER})
            may -= rejected
            if may and may != everyone:
                answers[clip.row] = may
        began = time.perf_counter()
        graph = self._affinity_graph()
        guessed = guessed_targets(targets, answers, MIN_GUESS_LABELS)
        use_frontier = graph is not None and bool(guessed)
        prior_logits = (
            text_prior_logits(
                self.workspace.clips,
                len(self.workspace.features),
                (*guessed, OTHER),
                answers,
                max_logit=0.5,
            )
            if use_frontier
            else None
        )
        kernel_w = 0.4 if use_frontier else 0.0
        diff_alpha = 0.65 if use_frontier else 0.35
        diff_steps = 15 if use_frontier else 10
        temperature: float | None = None
        active_features = self.workspace.features
        active_graph = graph
        if use_frontier:
            ws_ver = self._workspace_version
            guessed_key = tuple(guessed)
            n_ans = len(answers)
            cached = self._subspace_cache
            if cached is not None and not cached.reusable(ws_ver, guessed_key, answers):
                self._subspace_cache = None
            if self._subspace_cache is None and n_ans >= 15:
                import numpy as np

                # 1-step transductive WCCN + Fisher adaptation on show-whitened voiceprints.
                pass0 = train_and_predict(
                    self.workspace.features,
                    targets,
                    answers,
                    rejects,
                    MIN_GUESS_LABELS,
                    self.device,
                    None,
                    graph=graph,
                    diffusion_alpha=diff_alpha,
                    diffusion_steps=diff_steps,
                    kernel_weight=kernel_w,
                    open_set_weight=0.3,
                    prior_logits=prior_logits,
                )
                pseudo_cls: dict[str, list[int]] = {t: [] for t in guessed}
                for row, may in answers.items():
                    if len(may) == 1:
                        nm = next(iter(may))
                        if nm in pseudo_cls:
                            pseudo_cls[nm].append(row)
                seen_rows = set(answers)
                for row, guess in pass0.guesses.items():
                    if (
                        row not in seen_rows
                        and guess.names[0] in pseudo_cls
                        and guess.confidence >= 0.85
                        and bool(guess.familiar)
                    ):
                        pseudo_cls[guess.names[0]].append(row)
                adapted = adapt_subspace(
                    self._whitened_features(),
                    pseudo_cls,
                    lam=0.05,
                    between_boost=0.3,
                )
                adapted_graph = build_affinity_graph(adapted, scene_edges=self._scene_edges())

                cal_rows, cal_choices = [], []
                for row, may in answers.items():
                    allowed = [name in may for name in guessed]
                    allowed.append(OTHER in may or any(n not in guessed for n in may))
                    if not all(allowed):
                        cal_rows.append(row)
                        cal_choices.append(allowed)
                if len(cal_rows) >= 15:
                    temperature = calibrate_temperature(
                        adapted[cal_rows],
                        np.array(cal_choices, dtype=bool),
                        device=self.device,
                        all_features=adapted,
                        train_rows=cal_rows,
                        graph=adapted_graph,
                        prior_logits=prior_logits,
                        diffusion_alpha=diff_alpha,
                        diffusion_steps=diff_steps,
                        kernel_weight=kernel_w,
                    )
                self._subspace_cache = _Adaptation(
                    ws_ver, guessed_key, answers, adapted, adapted_graph, temperature
                )
            if self._subspace_cache is not None:
                active_features = self._subspace_cache.features
                active_graph = self._subspace_cache.graph
                temperature = self._subspace_cache.temperature
        trained = train_and_predict(
            active_features,
            targets,
            answers,
            rejects,
            MIN_GUESS_LABELS,
            self.device,
            self._weights,
            graph=active_graph,
            diffusion_alpha=diff_alpha,
            diffusion_steps=diff_steps,
            kernel_weight=kernel_w,
            temperature=temperature,
            open_set_weight=0.3 if use_frontier else 0.0,
            prior_logits=prior_logits,
        )
        self.guesses, self._weights = trained.guesses, trained.weights
        guessed_set = set(guessed)
        self.trained = {
            "labels": len(answers),
            "roles": len(targets),
            "seconds": round(time.perf_counter() - began, 2),
            "device": self.device,
            "familiar_threshold": trained.threshold,
            "min_labels": MIN_GUESS_LABELS,
            # Targets the machine does not guess yet, with what it has of them so far.
            "waiting": {
                t: {
                    "lines": sum(s == {t} for s in answers.values()),
                    "others": sum(t not in s for s in answers.values()),
                }
                for t in targets
                if t not in guessed_set
            },
        }
        self._find_tags(set(targets))
        self._train_quality()
        self._trained_revision = self.store.revision

    def _quality_setup(self) -> None:
        """In the background: download the starter weights, then train the hint again. Episodes
        added before the hint existed get their features from `avoc quality`, not here: WavLM
        takes several GB of memory, too much for every running app to load on its own."""
        starter = quality.read_starter(quality.starter_path())
        with self.lock:
            self._starter = starter
            self._train_quality()

    def _train_quality(self) -> None:
        """Train the "low quality" hint on the clips labeled as a character: "clean", or "low"
        when marked low quality. Lines labeled "not a target" or "ignored" are left out. With the
        starter weights it works from the first label; without, it waits for `quality.MIN_EACH`
        of each kind."""
        ws = self.workspace
        names = {r["name"] for r in self.store.roles}
        picked_full = sorted(
            (row, clip_id, clip_id in self.store.unusable)
            for clip_id, name in self.store.labels.items()
            if name in names and (row := ws.quality_rows.get(clip_id)) is not None
        )
        picked = [(row, low) for row, _, low in picked_full]
        # Train again only when the workspace, the labels used or the starter changed.
        last = self._quality_key
        if last and last[0] is ws and last[1] == picked and last[2] is self._starter:
            return
        self._quality_key = (ws, picked, self._starter)
        lows = sum(low for _, low in picked)
        cleans = len(picked) - lows
        ready = ws.quality is not None and (
            self._starter is not None or min(lows, cleans) >= quality.MIN_EACH
        )
        self.quality_info.update(
            clean=cleans,
            low=lows,
            starter=self._starter is not None,
            ready=ready,
            min_each=quality.MIN_EACH,
            missing=list(ws.quality_missing),
        )
        if not ready:
            self.low = {}
            return
        model = self._starter
        rows = [row for row, _ in picked]
        labels_low = [low for _, low in picked]
        if picked:
            model = quality.fit(
                ws.quality[rows],
                labels_low,
                self._starter,
                start=self._quality_model,
            )
        assert model is not None
        self._quality_model = model
        from scipy.special import expit

        global_logits = quality.logits(model, ws.quality)
        mil_all = None
        if ws.quality_windows is not None and ws.quality_window_rows:
            mil_picked = sorted(
                (w_row, clip_id in self.store.unusable)
                for clip_id, name in self.store.labels.items()
                if name in names and (w_row := ws.quality_window_rows.get(clip_id)) is not None
            )
            mil_lows = sum(low for _, low in mil_picked)
            mil_cleans = len(mil_picked) - mil_lows
            if min(mil_lows, mil_cleans) >= quality.MIN_EACH:
                self._mil_model = quality.fit_mil(
                    ws.quality_windows.subset([r for r, _ in mil_picked]),
                    [low for _, low in mil_picked],
                    start=self._mil_model,
                )
                mil_all = quality.mil_scores(self._mil_model, ws.quality_windows)

        has_mil = mil_all is not None
        need_cal = (
            self._quality_cal_count < 0
            or has_mil != self._quality_cal_mil
            or min(lows, cleans) < 5
            or abs(len(picked) - self._quality_cal_count) >= max(10, self._quality_cal_count // 10)
        )
        if need_cal:
            cal_windows = None
            if has_mil and ws.quality_windows is not None and ws.quality_window_rows:
                w_rows = [ws.quality_window_rows.get(cid) for _, cid, _ in picked_full]
                if all(r is not None for r in w_rows):
                    cal_windows = ws.quality_windows.subset(
                        [int(r) for r in w_rows if r is not None]
                    )
            self._quality_cal = quality.calibrate(
                ws.quality[rows] if picked else ws.quality[:0],
                labels_low,
                starter=self._starter,
                windows=cal_windows,
                full_model=model,
                full_mil=self._mil_model if has_mil else None,
            )
            self._quality_cal_count = len(picked)
            self._quality_cal_mil = has_mil

        cal_a, cal_b = self._quality_cal
        if mil_all is not None:
            self.low = {
                clip_id: float(
                    expit(
                        cal_a
                        * (
                            0.5 * global_logits[row] + 0.5 * mil_all[w_row]
                            if (w_row := ws.quality_window_rows.get(clip_id)) is not None
                            else global_logits[row]
                        )
                        + cal_b
                    )
                )
                for clip_id, row in ws.quality_rows.items()
            }
        else:
            chances = expit(cal_a * global_logits + cal_b)
            self.low = {clip_id: float(chances[row]) for clip_id, row in ws.quality_rows.items()}

    def _find_tags(self, targets: set[str]) -> None:
        """Each target character's name in the subtitles, from the lines their clips touch. It
        tells their lines from someone else's in a clip; see `own_tag`."""
        from avoc.stages.text_subtitle import own_tag

        hits: dict[str, list[Any]] = {t: [] for t in targets}
        for clip in self.workspace.clips:
            role = self.role_of(clip, targets)
            if role is not None and clip.spoken_hits:
                hits[role].extend(clip.spoken_hits)
        self.tags = {role: own_tag(found) for role, found in hits.items()}

    def role_of(self, clip: Clip, targets: set[str] | None = None) -> str | None:
        """The target character a clip belongs to, by a person's label or else the machine's top
        guess. None for "other" and for clips nobody has an answer for."""
        targets = set(self.store.targets()) if targets is None else targets
        label = self.store.labels.get(clip.id)
        if label is not None:
            return label if label in targets else None
        guess = self.guesses.get(clip.row) if clip.row is not None else None
        return guess.names[0] if guess and guess.names[0] in targets else None

    def spoken_of(self, clip: Clip, role: str | None) -> tuple[str, str | None]:
        """The clip's text in the spoken language, and why it cannot be exported (None if it
        can). `role` picks whose name in the subtitles counts as their own."""
        return self.text_of(clip, self.tags.get(role) if role else None)

    def clip_bounds(self, clip: Clip) -> tuple[float, float]:
        """Effective start and end of a clip, applying any manual trim override."""
        edit = self.store.edits.get(clip.id)
        if edit is None:
            return clip.start, clip.end
        start = clip.start if edit["start"] is None else float(edit["start"])
        end = clip.end if edit["end"] is None else float(edit["end"])
        return start, end

    def clip_duration(self, clip: Clip) -> float:
        start, end = self.clip_bounds(clip)
        return end - start

    def edit_clip(
        self,
        clip_id: str,
        start: float | None = None,
        end: float | None = None,
        text: str | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        """Save or clear manual boundary and text adjustments for one clip."""
        clip = self.workspace.by_id.get(clip_id)
        if clip is None:
            raise ValueError(say(f"找不到片段：{clip_id}", f"clip not found: {clip_id}"))
        if reset:
            old_bounds = self.clip_bounds(clip)
            was_trained = self._trained_revision == self.store.revision
            self.store.set_clip_edit(clip_id, None, None, None)
            if self.clip_bounds(clip) != old_bounds:
                self.playback.invalidate(clip_id)
                self._apply_edit_overrides()
                self.retrain()
            elif was_trained:
                self._trained_revision = self.store.revision
            return {"clip": self.view(self.workspace.by_id[clip_id]), "state": self.summary()}
        existing = self.store.edits.get(clip_id) or {"start": None, "end": None, "text": None}
        cur_start, cur_end = self.clip_bounds(clip)
        eff_start = cur_start if start is None else round(float(start), 3)
        eff_end = cur_end if end is None else round(float(end), 3)
        if not (math.isfinite(eff_start) and math.isfinite(eff_end)):
            raise ValueError(say("起止时间必须是有限的数", "start and end times must be finite"))
        if eff_start < 0:
            raise ValueError(say("开始时间不能小于 0", "start time cannot be negative"))
        episode = self.workspace.episodes.get(clip.episode)
        if episode is not None:
            from avoc.audio import audio_info

            for key in ("vocals", "analysis"):
                audio_path = Path(episode[key]) if episode.get(key) else None
                if audio_path and audio_path.is_file():
                    limit = audio_info(audio_path).duration
                    if eff_end > limit + 0.05:
                        raise ValueError(
                            say(
                                f"结束时间超过了这一集的时长（{limit:.2f} 秒）",
                                f"end time exceeds the episode duration ({limit:.2f} s)",
                            )
                        )
                    eff_end = min(eff_end, math.floor(limit * 1000 + 1e-9) / 1000)
                    break
        if eff_end - eff_start < 0.05 - 1e-9:
            raise ValueError(
                say("片段时长至少要 0.05 秒", "clip duration must be at least 0.05 seconds")
            )
        same_bounds = abs(eff_start - clip.start) < 0.001 and abs(eff_end - clip.end) < 0.001
        save_start = None if same_bounds else eff_start
        save_end = None if same_bounds else eff_end
        if text is None:
            save_text = existing["text"]
        else:
            cleaned = text.strip()
            role = self.role_of(clip)
            orig_spoken, orig_problem = self._raw_text_of(
                clip, self.tags.get(role) if role else None
            )
            if not cleaned or (orig_problem is None and cleaned == orig_spoken):
                save_text = None
            else:
                save_text = cleaned
        was_trained = self._trained_revision == self.store.revision
        self.store.set_clip_edit(clip_id, save_start, save_end, save_text)
        if self.clip_bounds(clip) != (cur_start, cur_end):
            self.playback.invalidate(clip_id)
            self._apply_edit_overrides()
            self.retrain()
        elif was_trained:
            self._trained_revision = self.store.revision
        return {"clip": self.view(self.workspace.by_id[clip_id]), "state": self.summary()}

    def fork_clip(self, clip_id: str) -> dict[str, Any]:
        """Duplicate one clip in place (like process fork) so two clean segments around a noise
        can be trimmed and edited independently. Fully undoable via Z / History."""
        clip = self.workspace.by_id.get(clip_id)
        if clip is None:
            raise ValueError(say(f"找不到片段：{clip_id}", f"clip not found: {clip_id}"))
        fork_id = self.store.fork_clip(clip_id)
        self._apply_edit_overrides()
        self.retrain()
        return {"clip": self.view(self.workspace.by_id[fork_id]), "state": self.summary()}

    def _raw_text_of(self, clip: Clip, tag: str | None) -> tuple[str, str | None]:
        """Unedited spoken text from the subtitles, ignoring any manual override."""
        from avoc.stages.text_subtitle import match_hits

        key = (clip.id, tag)
        cached = self._text_cache.get(key)
        if cached is not None:
            return cached
        if clip.spoken_hits is None:
            said = self.workspace.spoken.get(clip.episode)
            result = (
                "",
                str(said.problem) if said and said.problem else say("没有台词", "no text"),
            )
        else:
            result = match_hits(clip.spoken_hits, *clip.line, tag)
        self._text_cache[key] = result
        return result

    def text_of(self, clip: Clip, tag: str | None) -> tuple[str, str | None]:
        """`spoken_of`, with the character's name in the subtitles given (see `own_tag`)."""
        edit = self.store.edits.get(clip.id)
        if edit is not None and edit.get("text"):
            return str(edit["text"]), None
        return self._raw_text_of(clip, tag)

    # Views

    def status(self, clip: Clip) -> str:
        if self.store.labels.get(clip.id) == IGNORED:
            return "ignored"
        if clip.id in self.store.labels:
            return "confirmed"
        if clip.skipped:
            return "skipped"
        if self.low.get(clip.id, 0.0) >= quality.SET_ASIDE:
            return "likely_low"
        # No voiceprint is almost always a short line, skipped above; the rare long one is silent,
        # or missing from a cache. Either way the machine has no guess.
        guess = self.guesses.get(clip.row) if clip.row is not None else None
        if guess is None:
            return "unlabeled"
        return (
            "auto" if guess.confidence >= AUTO_CONFIDENCE and guess.familiar is True else "review"
        )

    def view(self, clip: Clip) -> dict[str, Any]:
        guess = self.guesses.get(clip.row) if clip.row is not None else None
        role = self.role_of(clip)
        spoken, problem = self.spoken_of(clip, role)
        start, end = self.clip_bounds(clip)
        edit = self.store.edits.get(clip.id)
        shown_text = str(edit["text"]) if edit is not None and edit.get("text") else clip.text
        return {
            "spoken": spoken,
            "spoken_problem": problem,
            "role": role,
            "id": clip.id,
            "episode": clip.episode,
            "start": round(start, 3),
            "end": round(end, 3),
            "duration": round(end - start, 2),
            "orig_start": round(clip.start, 3),
            "orig_end": round(clip.end, 3),
            "edited": edit is not None,
            "short": clip.skipped,
            "overlap": clip.overlap,
            "text": shown_text,
            "display": clip.display,
            "scene": clip.scene,
            "voiced": clip.row is not None,
            "label": self.store.labels.get(clip.id),
            "rejects": sorted(self.store.rejects.get(clip.id, ())),
            "unusable": clip.id in self.store.unusable,
            # The chance of low quality, sent only when it is high enough to show the hint.
            "low": round(low, 3) if (low := self.low.get(clip.id, 0.0)) >= quality.HINT else None,
            "guess": [
                {"name": n, "p": p} for n, p in zip(guess.names, guess.probabilities, strict=True)
            ]
            if guess
            else [],
            "familiar": guess.familiar if guess else None,
            "status": self.status(clip),
        }

    def _unfinished(self, not_cut: list[str]) -> dict[str, str]:
        """Episodes not loaded, and why: ones with clips but not all voiceprints, and ones whose
        clips were never cut, known only from the record of episodes being added."""
        unfinished = {name: str(why) for name, why in self.workspace.skipped.items()}
        for name in not_cut:
            unfinished.setdefault(
                name,
                say(
                    "上次导入未完成，片段尚未切分；继续处理将重新开始切分",
                    "not finished last time, and its clips were never cut. Carrying on starts "
                    "the cutting over, the slowest step",
                ),
            )
        return unfinished

    def summary(self) -> dict[str, Any]:
        self.retrain_if_changed()
        per_episode: dict[str, Counter[str]] = {e: Counter() for e in self.workspace.episodes}
        work: Counter[str] = Counter()
        confirmed: Counter[str] = Counter()
        predicted: Counter[str] = Counter()
        to_check: Counter[str] = Counter()
        seconds: defaultdict[str, float] = defaultdict(float)
        low_seconds: defaultdict[str, float] = defaultdict(float)
        for clip in self.workspace.clips:
            state = self.status(clip)
            per_episode[clip.episode][state] += 1
            hinted = self.low.get(clip.id, 0.0) >= quality.HINT
            if state in ("review", "unlabeled") and not hinted:
                work[clip.episode] += 1
            label = self.store.labels.get(clip.id)
            if state == "confirmed" and label:
                confirmed[label] += 1
                dur = self.clip_duration(clip)
                seconds[label] += dur
                if clip.id in self.store.unusable:
                    low_seconds[label] += dur
            elif state in ("auto", "review") and clip.row is not None:
                name = self.guesses[clip.row].names[0]
                predicted[name] += 1
                if not hinted:
                    to_check[name] += 1

        def counts(name: str) -> dict[str, Any]:
            """How many lines were confirmed and how many the machine assigned. `to_check` is the
            part of those without the "maybe low quality" hint: what "Confirm the rest" in the
            Characters view confirms. Also the total seconds of confirmed lines, and the seconds of
            those marked "low quality"."""
            return {
                "confirmed": confirmed[name],
                "predicted": predicted[name],
                "to_check": to_check[name],
                "seconds": round(seconds[name], 1),
                "low_seconds": round(low_seconds[name], 1),
            }

        # Target characters are always listed, even with no lines yet. Characters that are no
        # longer targets are listed too when they have labels, so they can be added back.
        roles = [
            {**role, **counts(role["name"])}
            for role in self.store.roles
            if role.get("target") or confirmed[role["name"]]
        ]
        roles.sort(key=lambda r: (not r.get("target"), -(r["confirmed"] + r["predicted"])))
        blocked = self._blocked()
        not_cut = self.adding.not_cut()
        return {
            "episodes": [
                {
                    "name": name,
                    "video": bool(meta.get("video")),
                    "offset": meta.get("subtitle_offset"),
                    # More than one when the subtitle timing jumped within the episode; then
                    # the add form does not fill in its offset for the next one.
                    "offset_parts": len(meta.get("subtitle_offsets") or [None]),
                    "counts": dict(per_episode[name]),
                    # Lines still to do: not confident or not guessed, without the "maybe low
                    # quality" hint. What Scenes lists under To do.
                    "work": work[name],
                    # The whole-episode copy is ready to play.
                    "player": copy_ready(Path(meta["directory"]), meta),
                    "spoken": self._spoken_summary(name, blocked[name]),
                }
                for name, meta in self.workspace.episodes.items()
            ],
            "workspace": str(self.workspace.root.resolve()),
            "revision": self.store.revision,
            "export_folder": str(free_export_folder(self.workspace.root)),
            "skipped": self._unfinished(not_cut),
            "not_cut": not_cut,
            "roles": roles,
            "other": counts(OTHER),
            "model": {**self.trained, "auto_confidence": AUTO_CONFIDENCE},
            "quality": {**self.quality_info, "hint": quality.HINT, "set_aside": quality.SET_ASIDE},
            # Seconds of picture before and after each line, with the vocals muted there.
            "picture_pad": PICTURE_PAD,
            "can_undo": self.store.can_undo(),
            "outdated": _code_stamp() > self.code_stamp,
            "purpose": self.purpose(),
            "demo": self.demo,
        }

    # What the voices are for

    @property
    def _purpose_file(self) -> Path:
        return self.workspace.labels_dir / "purpose.json"

    def purpose(self) -> str | None:
        """What the voices are collected for: "tts" (reading text aloud, so each line's text is
        needed too) or "audio" (sound only). Chosen once, at the start; None until then."""
        path = self._purpose_file
        return read_json(path)["purpose"] if path.exists() else None

    def set_purpose(self, purpose: str) -> None:
        """Record the choice. It is made once: switching midway is not supported yet."""
        if purpose not in PURPOSES:
            raise ValueError(say(f"不认识的用途：{purpose}", f"unknown purpose: {purpose}"))
        chosen = self.purpose()
        if chosen is not None and chosen != purpose:
            raise ValueError(
                say(
                    "收集声音做什么用，开始时已经选定，中途换还不支持",
                    "what the voices are for was chosen at the start; switching midway is not "
                    "supported yet",
                )
            )
        write_json(self._purpose_file, {"purpose": purpose})

    def _blocked(self) -> Counter[str]:
        """Per episode, how many clips of target characters cannot be exported with text."""
        targets = set(self.store.targets())
        blocked: Counter[str] = Counter()
        for clip in self.workspace.clips:
            if role := self.role_of(clip, targets):
                blocked[clip.episode] += self.spoken_of(clip, role)[1] is not None
        return blocked

    def _spoken_summary(self, episode: str, blocked: int) -> dict[str, Any]:
        """The episode's spoken language and where its text comes from."""
        said = self.workspace.spoken[episode]
        return {
            "language": said.language,
            "assumed": said.assumed,
            "source": said.source,
            "problem": str(said.problem) if said.problem else None,
            "blocked": blocked,
        }

    # Changes

    def _clip_key(self, clip: Clip) -> tuple[Any, ...]:
        """Lightweight fingerprint of every dynamic field in `view(clip)`."""
        guess = self.guesses.get(clip.row) if clip.row is not None else None
        role = self.role_of(clip)
        tag = self.tags.get(role) if role else None
        edit = self.store.edits.get(clip.id)
        edit_key = None if edit is None else (edit.get("start"), edit.get("end"), edit.get("text"))
        low = self.low.get(clip.id, 0.0)
        return (
            role,
            tag,
            edit_key,
            clip.overlap,
            clip.row is not None,
            self.store.labels.get(clip.id),
            frozenset(self.store.rejects.get(clip.id, ())),
            clip.id in self.store.unusable,
            round(low, 3) if low >= quality.HINT else None,
            guess.names if guess else (),
            guess.probabilities if guess else (),
            guess.familiar if guess else None,
            self.status(clip),
        )

    def _snapshot(self) -> dict[str, tuple[Any, ...]]:
        """Lightweight state snapshot for diffing clips changed by a mutation."""
        return {clip.id: self._clip_key(clip) for clip in self.workspace.clips}

    def change(self, batch_maker: Any) -> dict[str, Any]:
        """Make one change and retrain. Returns the clips it changed directly, the clips whose
        predictions changed as a side effect, and the new overview."""
        with self.lock:
            before = self._snapshot()
            batch = batch_maker()
            if batch is None:
                return {"batch": None, "updated": [], "ripple": 0, "state": self.summary()}
            edited = False
            for change in batch["changes"]:
                if "edit" in change:
                    prior = change.get("before") or {}
                    updated = change.get("after") or {}
                    if all(prior.get(k) == updated.get(k) for k in ("start", "end")):
                        continue
                if "edit" in change or "fork" in change:
                    self.playback.invalidate(change["clip"])
                    edited = True
            if edited:
                self._apply_edit_overrides()
            self.retrain()
            after = self._snapshot()
            touched = {c["clip"] for c in batch["changes"]}
            moved = [i for i in after if after[i] != before.get(i) and i not in touched]
            by_id = self.workspace.by_id
            return {
                "batch": batch["batch"],
                "undo": batch.get("undo_of") is not None,
                "updated": [self.view(by_id[i]) for i in [*touched, *moved] if i in by_id],
                "ripple": len(moved),
                "state": self.summary(),
            }

    # Groups view

    def groups(self, episode: str | None, include_other: bool = False) -> list[dict[str, Any]]:
        import numpy as np
        from scipy.cluster.hierarchy import fcluster, linkage
        from scipy.spatial.distance import squareform

        # Only lines still to do, as in "Only to do" in Scenes: not labeled, not skipped, with
        # a voiceprint, not a guess the machine is confident about, and without the "maybe low
        # quality" hint. When `include_other` is set, unconfirmed lines confidently guessed as
        # "other" are grouped too so a new character introduced in a later episode can still be
        # discovered and named as a group.
        def in_pool(clip: Clip) -> bool:
            if (episode is not None and clip.episode != episode) or clip.row is None:
                return False
            if self.low.get(clip.id, 0.0) >= quality.HINT:
                return False
            st = self.status(clip)
            if st in ("review", "unlabeled"):
                return True
            return (
                include_other
                and st == "auto"
                and clip.row in self.guesses
                and self.guesses[clip.row].names[0] == OTHER
            )

        pool = [c for c in self.workspace.clips if in_pool(c)]
        if len(pool) < 2:
            return []

        multi_target = len(self.store.targets()) >= 3
        cache_key = (self._workspace_version, multi_target, tuple(c.id for c in pool))
        cached = self._groups_cache
        if cached is not None and cached[0] == cache_key:
            grouped_ids = cached[1]
        elif len(pool) >= 30:
            row_to_clip = {c.row: c for c in pool if c.row is not None}
            row_groups = cluster_mutual_knn(
                self.workspace.features,
                [c.row for c in pool if c.row is not None],
                k=10 if multi_target else 12,
                min_similarity=0.64 if multi_target else 0.58,
                merge_similarity=0.50 if multi_target else 0.48,
            )
            grouped_ids = []
            for group_rows in row_groups:
                clips = [row_to_clip[r] for r in group_rows if r in row_to_clip]
                if len(clips) < 2:
                    continue
                clips.sort(key=lambda c: (c.episode, c.start))
                grouped_ids.append([c.id for c in clips])
            grouped_ids.sort(key=lambda ids: -len(ids))
            self._groups_cache = (cache_key, grouped_ids)
        else:
            vectors = np.asarray(self.workspace.grouping[[c.row for c in pool]], dtype=np.float32)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            vectors = vectors / np.maximum(norms, 1e-12)
            dist = np.clip(1.0 - vectors @ vectors.T, 0.0, 2.0)
            np.fill_diagonal(dist, 0.0)
            tree = linkage(squareform(dist, checks=False), method="average")
            found = fcluster(tree, t=GROUP_THRESHOLD, criterion="distance")
            members: dict[int, list[Clip]] = {}
            for clip, group in zip(pool, found, strict=True):
                members.setdefault(int(group), []).append(clip)
            grouped_ids = []
            for clips in members.values():
                if len(clips) < 2:
                    continue
                clips.sort(key=lambda c: (c.episode, c.start))
                grouped_ids.append([c.id for c in clips])
            grouped_ids.sort(key=lambda ids: -len(ids))
            self._groups_cache = (cache_key, grouped_ids)

        # Voiceprint centroids for all target characters with at least 1 confirmed line, so newly
        # created targets with fewer than MIN_GUESS_LABELS lines (not yet in self.guesses) still
        # appear as group hints when their voice is closest to a group.
        target_centroids: dict[str, Any] = {}
        waiting_targets = set(self.trained.get("waiting", ()))
        if len(self.workspace.features) > 0:
            for target_name in self.store.targets():
                clean_rows = [
                    c.row
                    for c in self.workspace.clips
                    if c.row is not None
                    and self.store.labels.get(c.id) == target_name
                    and c.id not in self.store.unusable
                ]
                pos_rows = clean_rows or [
                    c.row
                    for c in self.workspace.clips
                    if c.row is not None and self.store.labels.get(c.id) == target_name
                ]
                if not pos_rows:
                    continue
                vecs = np.asarray(self.workspace.features[pos_rows], dtype=np.float32)
                vecs = vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
                cent = vecs.mean(axis=0)
                cent = cent / max(float(np.linalg.norm(cent)), 1e-12)
                target_centroids[target_name] = cent

        result: list[dict[str, Any]] = []
        by_id = self.workspace.by_id
        for ids in grouped_ids:
            clips = [by_id[cid] for cid in ids if cid in by_id]
            if len(clips) < 2:
                continue
            hints = Counter(
                self.guesses[c.row].names[0]
                for c in clips
                if c.row in self.guesses and self.guesses[c.row].names[0] != OTHER
            ).most_common(1)
            hint: dict[str, Any] | None = (
                {"name": hints[0][0], "share": round(hints[0][1] / len(clips), 2)}
                if hints
                else None
            )
            rows_in_group = [c.row for c in clips if c.row is not None]
            if target_centroids and rows_in_group:
                g_vecs = np.asarray(self.workspace.features[rows_in_group], dtype=np.float32)
                g_vecs = g_vecs / np.maximum(np.linalg.norm(g_vecs, axis=1, keepdims=True), 1e-12)
                g_cent = g_vecs.mean(axis=0)
                g_cent = g_cent / max(float(np.linalg.norm(g_cent)), 1e-12)
                sims = {
                    name: float(np.dot(g_cent, cent)) for name, cent in target_centroids.items()
                }
                best_name, best_sim = max(sims.items(), key=lambda kv: kv[1])
                if best_sim >= 0.45 and (
                    hint is None
                    or (
                        best_name != hint["name"]
                        and best_name in waiting_targets
                        and best_sim > sims.get(hint["name"], -1.0)
                    )
                ):
                    hint = {"name": best_name, "share": round(best_sim, 2)}
            rep_rows = pick_cluster_representatives(self.workspace.features, rows_in_group)
            row_to_cid = {c.row: c.id for c in clips if c.row is not None}
            rep_ids = [row_to_cid[r] for r in rep_rows if r in row_to_cid]
            result.append(
                {
                    "size": len(clips),
                    "seconds": round(sum(self.clip_duration(c) for c in clips), 1),
                    "hint": hint,
                    "representatives": rep_ids,
                    "clips": [self.view(c) for c in clips],
                }
            )
        return result

    def active_queue(self, limit: int = 20, episode: str | None = None) -> list[dict[str, Any]]:
        """Unlabeled clips ranked by expected information gain per human label.

        Prioritizes uncertain clips sitting in dense unlabeled regions of the voiceprint graph,
        with submodular diversity suppression so a batch covers distinct voices and moods.
        """
        self.retrain_if_changed()
        candidates = [
            c
            for c in self.workspace.clips
            if c.row is not None
            and (episode is None or c.episode == episode)
            and self.status(c) in ("unlabeled", "review")
            and self.low.get(c.id, 0.0) < quality.HINT
        ]
        if not candidates:
            return []
        by_row = {c.row: c for c in candidates if c.row is not None}
        class_counts: dict[str, int] = {}
        for clip_id, label in self.store.labels.items():
            if clip_id not in self.store.unusable and label not in (None, IGNORED):
                class_counts[label] = class_counts.get(label, 0) + 1
        ranked = active_learning_order(
            self.guesses,
            self._affinity_graph(),
            list(by_row),
            limit=limit,
            diversity_penalty=0.5,
            class_counts=class_counts,
            other_name=OTHER,
        )
        return [
            {**self.view(by_row[row]), "active_score": score}
            for row, score in ranked
            if row in by_row
        ]

    def _waiting_maybe(self, role: str) -> list[dict[str, Any]]:
        """Voiceprint-similarity candidates for a target character who has fewer than
        `MIN_GUESS_LABELS` confirmed lines (so the classifier is not guessing them yet). Clean
        candidates come first, each ordered by a blend of centroid similarity and top-2 confirmed
        clip similarity so multi-mood characters stay discoverable."""
        import numpy as np

        if len(self.workspace.features) == 0:
            return []
        clean_pos = [
            c.row
            for c in self.workspace.clips
            if c.row is not None
            and self.store.labels.get(c.id) == role
            and c.id not in self.store.unusable
        ]
        pos = clean_pos or [
            c.row
            for c in self.workspace.clips
            if c.row is not None and self.store.labels.get(c.id) == role
        ]
        if not pos:
            return []
        pos_vecs = self.workspace.features[pos]
        centroid = pos_vecs.mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            centroid = centroid / norm
        sim_centroid = self.workspace.features @ centroid
        if len(pos) == 1:
            sims = sim_centroid
        else:
            pair_sims = self.workspace.features @ pos_vecs.T
            k = min(2, len(pos))
            top_mean = np.partition(pair_sims, len(pos) - k, axis=1)[:, -k:].mean(axis=1)
            sims = 0.5 * sim_centroid + 0.5 * top_mean
        candidates: list[tuple[bool, float, Clip]] = []
        for clip in self.workspace.clips:
            if clip.row is None:
                continue
            label = self.store.labels.get(clip.id)
            if label == role or role in self.store.rejects.get(clip.id, ()):
                continue
            if (label is None and clip.skipped) or label == IGNORED:
                continue
            unchecked = label is None or (
                label == OTHER and role not in self.store.against.get(clip.id, ())
            )
            if not unchecked:
                continue
            sim = float(sims[clip.row])
            if sim < MAYBE_SIMILARITY_FLOOR:
                continue
            hinted = self.low.get(clip.id, 0.0) >= quality.HINT
            candidates.append((hinted, -sim, clip))
        candidates.sort(key=lambda item: (item[0], item[1]))
        return [
            {
                **self.view(c),
                "maybe": True,
                "maybe_similarity": round(max(0.0, -neg_sim), 3),
            }
            for _, neg_sim, c in candidates[:MAYBE_LIMIT]
        ]

    def role_clips(self, role: str, only_maybe: bool = False) -> list[dict[str, Any]]:
        """Characters view: clips confirmed for this character, clips the machine assigned to
        them (skipped ones included), and the "possibly missed" clips (`maybe`).

        Possibly missed clips are ones the machine did not assign to them, but whose chance of being
        them is not low. These are clips not labeled yet, and clips labeled "other" while that
        character was not yet a target character. After a new target character is added, the
        earlier "other" labels are checked again from here. When a target character does not yet
        have enough confirmed lines for the classifier to guess them, candidates are ranked by
        voiceprint similarity to their confirmed lines instead.
        "Other" has no possibly-missed list. A clip the machine did not give to "other" was given to
        some target character, and it is checked within that character.
        Confirmed "other" clips are sorted starting from the ones closest to a target character,
        so wrong labels show up first. Sorting happens once when the list is fetched, so a clip
        does not jump after it is labeled.
        With `only_maybe`, only the possibly missed clips: after each change the web app fetches
        them again, so updating the list can add and take out the ones that changed.
        """
        waiting = role != OTHER and role in self.trained.get("waiting", {})
        if only_maybe and waiting:
            return self._waiting_maybe(role)
        mine: list[Clip] = []
        maybe: list[tuple[float, Clip]] = []
        for clip in self.workspace.clips:
            label = self.store.labels.get(clip.id)
            if label == role:
                mine.append(clip)
                continue
            guess = self.guesses.get(clip.row) if clip.row is not None else None
            if guess is None or role in self.store.rejects.get(clip.id, ()):
                continue
            # Short lines nobody labeled, and lines a person ignored, are listed under Ignored
            # when the machine gives them to this character, never as possibly missed.
            if (label is None and clip.skipped) or label == IGNORED:
                if guess.names[0] == role:
                    mine.append(clip)
                continue
            unchecked = label is None or (
                label == OTHER and role not in self.store.against.get(clip.id, ())
            )
            if label is None and guess.names[0] == role:
                mine.append(clip)
            elif not waiting and role != OTHER and unchecked and guess.p(role) >= MAYBE_FLOOR:
                maybe.append((guess.p(role), clip))
        if waiting:
            missed = self._waiting_maybe(role)
        else:
            maybe.sort(key=lambda pair: -pair[0])
            missed = [{**self.view(c), "maybe": True} for _, c in maybe[:MAYBE_LIMIT]]
        if only_maybe:
            return missed
        views = [self.view(c) for c in mine]
        if role == OTHER:
            views.sort(
                key=lambda c: -max((g["p"] for g in c["guess"] if g["name"] != OTHER), default=0)
            )
        return views + missed

    def references(self, name: str) -> list[dict[str, Any]]:
        """The few clips that work best as reference audio for this character. Clips confirmed by a
        person and between 1.5 and 6 seconds long come first."""
        own = [
            c
            for c in self.workspace.clips
            if self.store.labels.get(c.id) == name and c.row is not None
        ]
        own.sort(key=lambda c: (not 1.5 <= self.clip_duration(c) <= 6.0, -self.clip_duration(c)))
        return [self.view(c) for c in own[:3]]

    # Media

    def media(self, kind: str, clip_id: str, context: int = 0, fresh: bool = False) -> Path:
        return self.playback.media(kind, clip_id, context, fresh)

    def prefetch(self, clip_id: str, seconds: float = 60.0) -> int:
        return self.playback.prefetch(clip_id, seconds)

    def player(self, name: str) -> dict[str, Any]:
        return self.playback.player(name)

    def want_copy(self, name: str) -> None:
        self.playback.want_copy(name)

    def close(self) -> None:
        with self._reembed_cond:
            self._reembed_stop = True
            proc = self._reembed_proc
            self._reembed_cond.notify_all()
        if proc is not None:
            proc.terminate()
        self.playback.close()
        if self.adding.status()["state"] == "running":
            self.adding.stop()

    def save_avatar(self, name: str, data_url: str) -> dict[str, Any]:
        head, _, body = data_url.partition(",")
        if head not in ("data:image/jpeg;base64", "data:image/png;base64"):
            raise ValueError(say("头像只收 JPEG 或 PNG", "the picture must be JPEG or PNG"))
        if len(body) > 2_800_000:
            raise ValueError(say("头像太大", "the picture is too large"))
        raw = base64.b64decode(body, validate=True)
        if len(raw) > 2_000_000:
            raise ValueError(say("头像太大", "the picture is too large"))
        if self.store.role(name) is None:
            raise ValueError(say(f"没有 {name} 这个角色", f"there is no character named {name}"))
        file = hashlib.sha256(raw).hexdigest()[:16] + (".jpg" if "jpeg" in head else ".png")
        folder = self.workspace.labels_dir / "avatars"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / file).write_bytes(raw)
        return self.store.update_role(name, avatar=file)

    # Export

    def set_spoken(self, episode: str, code: str) -> dict[str, Any]:
        from avoc.pipeline import set_spoken_language

        meta = self.workspace.episodes.get(episode)
        if meta is None:
            raise ValueError(say(f"没有 {episode} 这一集", f"there is no episode {episode}"))
        result = set_spoken_language(Path(meta["directory"]), code)
        self.reload()
        return result

    def _text_for_export(
        self, assigned: dict[str, list[Clip]], form: str, texts: dict[str, str],
        rejected: list[dict[str, Any]],
    ) -> str:  # fmt: skip
        """Fill `texts` with each clip's spoken text, move the clips without it from `assigned`
        to `rejected`, and return the languages wanted, for a message when none is left."""
        from avoc.stages.text_language import name_of
        from avoc.stages.text_subtitle import own_tag

        wanted: set[str] = set()
        for role, clips in assigned.items():
            # Whose name in the subtitles is this character's, from the clips exported for them.
            tag = own_tag(x for c in clips for x in c.spoken_hits or ())
            kept = []
            for clip in clips:
                language = self.workspace.spoken[clip.episode].language
                wanted.add(language)
                text, reason = self.text_of(clip, tag)
                if reason is None:
                    texts[clip.id] = text
                    kept.append(clip)
                else:
                    rejected.append({"role": role, "clip": clip, "reason": reason, "text": text})
            clips[:] = kept
        return say("、", ", ").join(name_of(code) for code in sorted(wanted))

    def _auto_clips_for_roles(
        self, roles: list[str], min_purity: float | None
    ) -> dict[str, list[tuple[Clip, float]]]:
        """Collect auto-predicted clips per role, optionally filtered by a calibrated purity
        budget (`mean(p_i) >= min_purity`)."""
        role_set = set(roles)
        raw: dict[str, list[tuple[Clip, float]]] = {name: [] for name in roles}
        for clip in self.workspace.clips:
            if self.status(clip) != "auto" or clip.row is None or clip.id in self.store.unusable:
                continue
            guess = self.guesses.get(clip.row)
            if guess is None:
                continue
            top = guess.names[0]
            if top in role_set:
                raw[top].append((clip, float(guess.confidence)))
        if min_purity is None:
            return raw
        return {name: select_by_purity_budget(items, min_purity) for name, items in raw.items()}

    def preview_export(
        self,
        roles: list[str],
        include_auto: bool,
        min_purity: float | None = None,
        form: str = "gpt-sovits",
    ) -> dict[str, Any]:
        """Estimate exported clip counts, duration, expected false positives, and pre-export
        Dataset QA (voiceprint centroid outliers, duration spread, missing spoken text) without
        touching disk."""
        import numpy as np

        self.retrain_if_changed()
        role_set = set(roles)
        confirmed_by_role: dict[str, list[Clip]] = {name: [] for name in roles}
        for clip in self.workspace.clips:
            if clip.id in self.store.unusable:
                continue
            label = self.store.labels.get(clip.id)
            if self.status(clip) == "confirmed" and label in role_set:
                confirmed_by_role[label].append(clip)

        auto_by_role = (
            self._auto_clips_for_roles(roles, min_purity)
            if include_auto
            else {name: [] for name in roles}
        )

        by_role: dict[str, dict[str, Any]] = {}
        total_confirmed = 0
        total_confirmed_sec = 0.0
        total_auto = 0
        total_auto_sec = 0.0
        total_fp = 0.0
        min_conf: float | None = None
        all_durations: list[float] = []
        missing_text = 0
        outliers: list[dict[str, Any]] = []
        feats = self.workspace.features

        for name in roles:
            conf_clips = confirmed_by_role[name]
            auto_pairs = auto_by_role[name]
            conf_sec = sum(self.clip_duration(c) for c in conf_clips)
            auto_sec = sum(self.clip_duration(c) for c, _ in auto_pairs)
            fp = sum(max(0.0, 1.0 - p) for _, p in auto_pairs)
            if auto_pairs:
                role_min = min(p for _, p in auto_pairs)
                min_conf = role_min if min_conf is None else min(min_conf, role_min)
            total_confirmed += len(conf_clips)
            total_confirmed_sec += conf_sec
            total_auto += len(auto_pairs)
            total_auto_sec += auto_sec
            total_fp += fp
            by_role[name] = {
                "confirmed": len(conf_clips),
                "auto": len(auto_pairs),
                "seconds": round(conf_sec + auto_sec, 1),
                "expected_fp": round(fp, 2),
            }

            selected_role: list[tuple[Clip, bool]] = [(c, True) for c in conf_clips] + [
                (c, False) for c, _ in auto_pairs
            ]
            for c, _ in selected_role:
                all_durations.append(self.clip_duration(c))
            if form != "folder" and selected_role:
                from avoc.stages.text_subtitle import own_tag

                tag = own_tag(x for c, _ in selected_role for x in c.spoken_hits or ())
                for c, _ in selected_role:
                    _, reason = self.text_of(c, tag)
                    if reason is not None:
                        missing_text += 1

            # Voiceprint centroid outlier audit catches accidental human mislabels before training.
            voiced = [(c, is_conf) for c, is_conf in selected_role if c.row is not None]
            if len(voiced) >= 5 and len(feats) > 0:
                rows = [c.row for c, _ in voiced if c.row is not None]
                vecs = np.asarray(feats[rows], dtype=np.float32)
                vecs = vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
                centroid = vecs.mean(axis=0)
                centroid = centroid / max(float(np.linalg.norm(centroid)), 1e-12)
                sims = vecs @ centroid
                med_sim = float(np.median(sims))
                mad_sim = float(np.median(np.abs(sims - med_sim)))
                robust_std = max(1.4826 * mad_sim, 0.05)
                cutoff = min(0.45, med_sim - 2.5 * robust_std)
                for (c, is_conf), sim in zip(voiced, sims, strict=True):
                    if float(sim) < cutoff:
                        edit = self.store.edits.get(c.id)
                        text = str(edit["text"]) if edit and edit.get("text") else c.text
                        start, _ = self.clip_bounds(c)
                        outliers.append(
                            {
                                "id": c.id,
                                "role": name,
                                "episode": c.episode,
                                "start": round(start, 2),
                                "text": text,
                                "similarity": round(float(sim), 3),
                                "confirmed": is_conf,
                            }
                        )

        outliers.sort(key=lambda item: float(item["similarity"]))
        if all_durations:
            dur_arr = np.asarray(all_durations, dtype=np.float64)
            qa: dict[str, Any] = {
                "short_under_1_5s": int((dur_arr < 1.5).sum()),
                "long_over_12s": int((dur_arr > 12.0).sum()),
                "median_seconds": round(float(np.median(dur_arr)), 2),
                "min_seconds": round(float(dur_arr.min()), 2),
                "max_seconds": round(float(dur_arr.max()), 2),
                "missing_text": missing_text,
                "outliers": outliers[:10],
            }
        else:
            qa = {
                "short_under_1_5s": 0,
                "long_over_12s": 0,
                "median_seconds": 0.0,
                "min_seconds": 0.0,
                "max_seconds": 0.0,
                "missing_text": 0,
                "outliers": [],
            }

        return {
            "confirmed": total_confirmed,
            "confirmed_seconds": round(total_confirmed_sec, 1),
            "auto": total_auto,
            "auto_seconds": round(total_auto_sec, 1),
            "expected_fp": round(total_fp, 2),
            "expected_purity": round(1.0 - total_fp / total_auto, 4) if total_auto > 0 else 1.0,
            "min_confidence": round(min_conf, 3) if min_conf is not None else None,
            "by_role": by_role,
            "qa": qa,
        }

    def export_viz(self, roles: list[str]) -> dict[str, Any]:
        """Confidence distribution, duration data, and 2D speaker-cluster projection for Export."""
        import numpy as np

        self.retrain_if_changed()
        wanted = set(roles)
        role_index = {name: i for i, name in enumerate(roles)}
        confirmed_by_role: dict[str, list[Clip]] = {name: [] for name in roles}
        other_confirmed: list[Clip] = []
        for clip in self.workspace.clips:
            if clip.id in self.store.unusable:
                continue
            if self.status(clip) != "confirmed":
                continue
            label = self.store.labels.get(clip.id)
            if label in wanted and label is not None:
                confirmed_by_role[label].append(clip)
            elif label == OTHER and clip.row is not None:
                other_confirmed.append(clip)

        auto_by_role = self._auto_clips_for_roles(roles, min_purity=None)
        role_summaries = [
            {
                "name": name,
                "confirmed": len(confirmed_by_role[name]),
                "confirmed_seconds": round(
                    sum(self.clip_duration(c) for c in confirmed_by_role[name]), 1
                ),
            }
            for name in roles
        ]
        candidates: list[dict[str, Any]] = []
        for name in roles:
            r_idx = role_index[name]
            for clip, p in auto_by_role[name]:
                candidates.append(
                    {
                        "r": r_idx,
                        "p": round(float(p), 4),
                        "d": round(self.clip_duration(clip), 2),
                    }
                )
        confirmed_durations = [
            round(self.clip_duration(c), 2) for name in roles for c in confirmed_by_role[name]
        ]

        # Build 2D projection of voiceprint clusters (deterministic subsampling for large sets).
        feats = self.workspace.features
        scatter: list[dict[str, Any]] = []
        centroids_out: list[dict[str, Any]] = []
        projection = "pca"

        if len(feats) > 0 and roles:
            # Tuple: (row, role_idx (-1 for other), is_confirmed, conf, clip)
            sample_items: list[tuple[int, int, bool, float, Clip]] = []

            def take_evenly(items: list[Any], cap: int) -> list[Any]:
                if len(items) <= cap:
                    return items
                step = len(items) / cap
                return [items[int(i * step)] for i in range(cap)]

            max_per_role_conf = max(60, 480 // max(1, len(roles)))
            max_per_role_auto = max(80, 600 // max(1, len(roles)))
            for name in roles:
                r_idx = role_index[name]
                conf_voiced = [c for c in confirmed_by_role[name] if c.row is not None]
                for c in take_evenly(conf_voiced, max_per_role_conf):
                    assert c.row is not None
                    sample_items.append((c.row, r_idx, True, 1.0, c))
                auto_voiced = [(c, p) for c, p in auto_by_role[name] if c.row is not None]
                # Sort by confidence so even sampling covers the full confidence tail + core.
                auto_voiced.sort(key=lambda item: item[1])
                for c, p in take_evenly(auto_voiced, max_per_role_auto):
                    assert c.row is not None
                    sample_items.append((c.row, r_idx, False, float(p), c))

            for c in take_evenly(other_confirmed, 120):
                assert c.row is not None
                sample_items.append((c.row, -1, True, 1.0, c))

            if len(sample_items) >= 3:
                rows = [item[0] for item in sample_items]
                vecs = np.asarray(feats[rows], dtype=np.float32)
                vecs = vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
                mean_v = vecs.mean(axis=0)
                xc = vecs - mean_v

                # Compute class centroids in feature space for clean cluster separation.
                class_ids = sorted({item[1] for item in sample_items})
                class_centroids: dict[int, Any] = {}
                for cid in class_ids:
                    mask = np.array([item[1] == cid for item in sample_items], dtype=bool)
                    c_vec = vecs[mask].mean(axis=0)
                    c_vec = c_vec / max(float(np.linalg.norm(c_vec)), 1e-12)
                    class_centroids[cid] = c_vec

                def top_pcs(mat: Any, k: int) -> Any:
                    # Gram eigendecomposition is O(n^2 d) and fast for n <= 1200.
                    gram = mat @ mat.T
                    vals, eigvecs = np.linalg.eigh(gram)
                    order = np.argsort(vals)[::-1][:k]
                    dirs = []
                    for idx in order:
                        if vals[idx] <= 1e-12:
                            continue
                        u = mat.T @ eigvecs[:, idx]
                        norm = float(np.linalg.norm(u))
                        if norm > 1e-12:
                            dirs.append(u / norm)
                    while len(dirs) < k:
                        basis = np.zeros(mat.shape[1], dtype=np.float32)
                        basis[min(len(dirs), mat.shape[1] - 1)] = 1.0
                        dirs.append(basis)
                    return np.stack(dirs, axis=0)

                if len(class_centroids) >= 3:
                    projection = "centroid_pca"
                    c_mat = np.stack([class_centroids[cid] for cid in class_ids], axis=0)
                    c_centered = c_mat - c_mat.mean(axis=0)
                    axes = top_pcs(c_centered, 2)
                elif len(class_centroids) == 2:
                    projection = "centroid_pca"
                    c0, c1 = class_centroids[class_ids[0]], class_centroids[class_ids[1]]
                    diff = c1 - c0
                    d_norm = float(np.linalg.norm(diff))
                    if d_norm > 1e-12:
                        u1 = diff / d_norm
                        res = xc - (xc @ u1)[:, None] * u1[None, :]
                        u2 = top_pcs(res, 1)[0]
                        axes = np.stack([u1, u2], axis=0)
                    else:
                        axes = top_pcs(xc, 2)
                else:
                    axes = top_pcs(xc, 2)

                coords = xc @ axes.T
                scale = (
                    float(np.percentile(np.abs(coords), 99))
                    if len(coords) > 10
                    else float(np.max(np.abs(coords)))
                )
                scale = max(scale, 1e-6)
                coords = np.clip(coords / scale, -1.25, 1.25)

                for (x_val, y_val), (_, r_idx, is_conf, conf, clip) in zip(
                    coords, sample_items, strict=True
                ):
                    edit = self.store.edits.get(clip.id)
                    raw_text = str(edit["text"]) if edit and edit.get("text") else clip.text
                    snippet = raw_text[:40] + ("…" if len(raw_text) > 40 else "")
                    scatter.append(
                        {
                            "x": round(float(x_val), 3),
                            "y": round(float(y_val), 3),
                            "r": r_idx,
                            "c": is_conf,
                            "p": round(conf, 4),
                            "d": round(self.clip_duration(clip), 2),
                            "ep": clip.episode,
                            "t": snippet,
                        }
                    )

                for cid in class_ids:
                    if cid < 0:
                        continue
                    c_proj = (class_centroids[cid] - mean_v) @ axes.T / scale
                    centroids_out.append(
                        {
                            "r": cid,
                            "name": roles[cid],
                            "x": round(float(np.clip(c_proj[0], -1.2, 1.2)), 3),
                            "y": round(float(np.clip(c_proj[1], -1.2, 1.2)), 3),
                        }
                    )

        return {
            "auto_confidence": AUTO_CONFIDENCE,
            "roles": role_summaries,
            "candidates": candidates,
            "confirmed_durations": confirmed_durations,
            "scatter": scatter,
            "centroids": centroids_out,
            "projection": projection,
        }

    def plan_export(
        self,
        roles: list[str],
        include_auto: bool,
        form: str,
        out: Path,
        min_purity: float | None = None,
        sample_rate: int | None = None,
    ) -> dict[str, Any]:
        """Capture exactly which clips and text to export before the slow file writes."""
        self.retrain_if_changed()
        if form not in ("gpt-sovits", "fish-speech", "jsonl", "folder"):
            raise ValueError(say("不认识的导出格式", "unknown export format"))
        if sample_rate is not None and sample_rate not in (24_000, 32_000, 44_100):
            raise ValueError(say("不支持的采样率", "unsupported sample rate"))
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            raise ValueError(
                say(
                    f"{out} 已存在且不是空目录，换一个目录",
                    f"{out} already exists and is not an empty folder. Pick another folder",
                )
            )
        assigned: dict[str, list[Clip]] = {name: [] for name in roles}
        rejected: list[dict[str, Any]] = []
        auto_allowed: set[str] | None = None
        if include_auto and min_purity is not None:
            auto_by_role = self._auto_clips_for_roles(roles, min_purity)
            auto_allowed = {clip.id for pairs in auto_by_role.values() for clip, _ in pairs}
        for clip in self.workspace.clips:
            label = self.store.labels.get(clip.id)
            state = self.status(clip)
            role = None
            if state == "confirmed" and label in assigned:
                role = label
            elif include_auto and state == "auto" and clip.row is not None:
                if auto_allowed is not None and clip.id not in auto_allowed:
                    continue
                top = self.guesses[clip.row].names[0]
                role = top if top in assigned else None
            if role is None:
                continue
            if clip.id in self.store.unusable:
                rejected.append({"role": role, "clip": clip, "reason": str(UNUSABLE), "text": ""})
            else:
                assigned[role].append(clip)
        if not any(assigned.values()):
            raise ValueError(
                say(
                    f"没有可导出的片段：{len(rejected)} 条都标了质量低",
                    f"nothing to export: all {len(rejected)} clips are marked low quality",
                )
                if rejected
                else say("没有可导出的片段", "nothing to export")
            )
        texts: dict[str, str] = {}
        if form != "folder":
            problems = self._text_for_export(assigned, form, texts, rejected)
            if not any(assigned.values()):
                raise ValueError(
                    say(
                        f"一条也没导出：没有一条片段有{problems}台词。这些集是用别的语言的字幕切的，"
                        "只能导出音频；要文字就用这种语言的字幕重新加这几集",
                        f"nothing was exported: no clip has {problems} text. These episodes were "
                        "cut from subtitles in another language, so only audio can be exported; "
                        "for text, add them again with subtitles in that language",
                    )
                )

        def record(clip: Clip) -> dict[str, Any]:
            start, end = self.clip_bounds(clip)
            return {"id": clip.id, "episode": clip.episode, "start": start, "end": end}

        return {
            "revision": self.store.revision,
            "workspace": str(self.workspace.root.resolve()),
            "assigned": {
                name: [record(c) for c in clips] for name, clips in assigned.items() if clips
            },
            "vocals": {name: meta["vocals"] for name, meta in self.workspace.episodes.items()},
            "languages": {name: said.language for name, said in self.workspace.spoken.items()},
            "texts": texts,
            "rejected": [
                {
                    **r,
                    "clip": {
                        **record(r["clip"]),
                        "text": str(edit["text"])
                        if (edit := self.store.edits.get(r["clip"].id)) and edit.get("text")
                        else r["clip"].text,
                    },
                }
                for r in rejected
            ],
            "folders": {
                name: role["id"] for name in assigned if (role := self.store.role(name)) is not None
            },
            "form": form,
            "sample_rate": sample_rate,
            "out": str(out.resolve()),
        }

    def export(
        self,
        roles: list[str],
        include_auto: bool,
        form: str,
        out: Path,
        min_purity: float | None = None,
        sample_rate: int | None = None,
    ) -> dict[str, Any]:
        """The synchronous entry point; callers need not hold the workspace lock."""
        from avoc.exporting import run_export

        with self.lock:
            root = self.workspace.root
            plan = self.plan_export(
                roles,
                include_auto,
                form,
                out,
                min_purity=min_purity,
                sample_rate=sample_rate,
            )
        result = run_export(plan)
        return {**result, "next": str(free_export_folder(root))}
