"""Tests for the 2-lane GPU/CPU overlapped season pipeline and lookahead audio prefetching."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from avoc.adding import Adding
from avoc.season_pipeline import (
    EpisodeOutcome,
    SeasonEpisode,
    _Extracted,
    _Separated,
    run_season_pipeline,
)


def _dummy_episodes(tmp_path: Path, count: int) -> list[SeasonEpisode]:
    eps: list[SeasonEpisode] = []
    for i in range(1, count + 1):
        vid = tmp_path / f"ep{i:02d}.mkv"
        sub = tmp_path / f"ep{i:02d}.ass"
        vid.write_text("v", encoding="utf-8")
        sub.write_text("s", encoding="utf-8")
        eps.append(SeasonEpisode(name=f"ep{i:02d}", video=vid, subtitles=sub))
    return eps


def test_season_pipeline_overlaps_gpu_and_cpu_with_single_gpu_lane(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    episodes = _dummy_episodes(tmp_path, 3)

    lock = threading.Lock()
    active_gpu = 0
    max_gpu = 0
    cpu_prepare_running: set[str] = set()
    sep_overlapped_with_cpu = False
    ext_overlapped_with_gpu = False
    sep_ep1_entered = threading.Event()
    cpu_ep1_entered = threading.Event()
    finished_order: list[str] = []

    def extract_fn(item: SeasonEpisode, staging: Path) -> _Extracted:
        nonlocal ext_overlapped_with_gpu
        if item.name == "ep02":
            # Wait briefly to confirm ep01 is already on GPU while ep02 extracts on CPU.
            sep_ep1_entered.wait(timeout=2.0)
            with lock:
                if active_gpu > 0:
                    ext_overlapped_with_gpu = True
        scratch = staging / item.name
        scratch.mkdir(parents=True, exist_ok=True)
        audio = scratch / "source.flac"
        audio.write_text("a", encoding="utf-8")
        return _Extracted(
            episode=item, audio=audio, sample_rate=44100, spoken="ja", scratch_dir=scratch
        )

    def separate_fn(ext: _Extracted, device: str, report: Any) -> _Separated:
        nonlocal active_gpu, max_gpu, sep_overlapped_with_cpu
        with lock:
            active_gpu += 1
            max_gpu = max(max_gpu, active_gpu)
        try:
            if ext.episode.name == "ep01":
                sep_ep1_entered.set()
                time.sleep(0.06)
            elif ext.episode.name == "ep02":
                # Wait for ep01's CPU prepare to enter so we deterministically verify overlap.
                cpu_ep1_entered.wait(timeout=2.0)
                with lock:
                    if "ep01" in cpu_prepare_running:
                        sep_overlapped_with_cpu = True
                time.sleep(0.05)
            else:
                time.sleep(0.02)
            vocals = (ext.scratch_dir or ext.audio.parent) / "vocals.flac"
            vocals.write_text("v", encoding="utf-8")
            return _Separated(
                episode=ext.episode,
                audio=ext.audio,
                vocals=vocals,
                scratch_dir=ext.scratch_dir,
                move_audio=True,
                move_vocals=True,
            )
        finally:
            with lock:
                active_gpu -= 1

    def cpu_prepare_fn(ws: Path, sep: _Separated, device: str, report: Any) -> Path:
        with lock:
            cpu_prepare_running.add(sep.episode.name)
        if sep.episode.name == "ep01":
            cpu_ep1_entered.set()
        try:
            time.sleep(0.04)
            out = ws / "episodes" / sep.episode.name
            out.mkdir(parents=True, exist_ok=True)
            (out / "episode.json").write_text("{}", encoding="utf-8")
            return out
        finally:
            with lock:
                cpu_prepare_running.discard(sep.episode.name)

    def gpu_finalize_fn(
        ws: Path, item: SeasonEpisode, out: Path, device: str, report: Any
    ) -> dict[str, Any]:
        nonlocal active_gpu, max_gpu
        with lock:
            active_gpu += 1
            max_gpu = max(max_gpu, active_gpu)
        try:
            time.sleep(0.02)
            return {"episode": item.name, "segments": 5}
        finally:
            with lock:
                active_gpu -= 1

    outcomes = run_season_pipeline(
        workspace,
        episodes,
        device="cpu",
        on_episode_done=lambda o: finished_order.append(o.name),
        extract_fn=extract_fn,
        separate_fn=separate_fn,
        cpu_prepare_fn=cpu_prepare_fn,
        gpu_finalize_fn=gpu_finalize_fn,
    )

    assert [o.name for o in outcomes] == ["ep01", "ep02", "ep03"]
    assert all(o.ok for o in outcomes)
    assert max_gpu == 1, "GPU tasks must never run concurrently (VRAM safety)"
    assert ext_overlapped_with_gpu, "ep02 CPU audio extraction should overlap with ep01 GPU sep"
    assert sep_overlapped_with_cpu, "ep02 GPU vocal separation should overlap with ep01 CPU prepare"
    assert finished_order == ["ep01", "ep02", "ep03"]
    assert not (workspace / ".prefetch").exists()


def test_season_pipeline_isolates_failure_and_honors_cancel(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    episodes = _dummy_episodes(tmp_path, 3)

    def extract_fn(item: SeasonEpisode, staging: Path) -> _Extracted:
        scratch = staging / item.name
        scratch.mkdir(parents=True, exist_ok=True)
        audio = scratch / "source.flac"
        audio.write_text("a", encoding="utf-8")
        return _Extracted(
            episode=item, audio=audio, sample_rate=44100, spoken="ja", scratch_dir=scratch
        )

    def separate_fn(ext: _Extracted, device: str, report: Any) -> _Separated:
        if ext.episode.name == "ep02":
            raise RuntimeError("corrupt audio")
        return _Separated(episode=ext.episode, audio=ext.audio, vocals=ext.audio)

    def cpu_prepare_fn(ws: Path, sep: _Separated, device: str, report: Any) -> Path:
        out = ws / "episodes" / sep.episode.name
        out.mkdir(parents=True, exist_ok=True)
        return out

    def gpu_finalize_fn(
        ws: Path, item: SeasonEpisode, out: Path, device: str, report: Any
    ) -> dict[str, Any]:
        return {"episode": item.name}

    outcomes = run_season_pipeline(
        workspace,
        episodes,
        device="cpu",
        extract_fn=extract_fn,
        separate_fn=separate_fn,
        cpu_prepare_fn=cpu_prepare_fn,
        gpu_finalize_fn=gpu_finalize_fn,
    )
    by_name = {o.name: o for o in outcomes}
    assert by_name["ep01"].ok is True
    assert by_name["ep02"].ok is False and "corrupt audio" in (by_name["ep02"].error or "")
    assert by_name["ep03"].ok is True

    # Cancellation after ep01 prevents ep02/ep03 from completing.
    cancel = threading.Event()
    done: list[EpisodeOutcome] = []

    def on_done(o: EpisodeOutcome) -> None:
        done.append(o)
        cancel.set()

    ws2 = tmp_path / "ws2"
    outcomes2 = run_season_pipeline(
        ws2,
        episodes,
        device="cpu",
        cancel=cancel,
        on_episode_done=on_done,
        extract_fn=extract_fn,
        separate_fn=separate_fn,
        cpu_prepare_fn=cpu_prepare_fn,
        gpu_finalize_fn=gpu_finalize_fn,
    )
    assert len(outcomes2) < 3


def test_adding_prefetches_next_episode_audio_while_current_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("avoc.adding.shutil.which", lambda _: "found")
    fake = tmp_path / "fake_add.py"
    fake.write_text(
        """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
workspace, video, name = Path(args[1]), args[2], args[args.index("--name") + 1]
if name == "ep01":
    time.sleep(0.25)
folder = workspace / "episodes" / name
folder.mkdir(parents=True, exist_ok=True)
(folder / "episode.json").write_text(json.dumps({"name": name, "args": args}))
print("\\x1fdone", flush=True)
""",
        encoding="utf-8",
    )
    v1, v2 = tmp_path / "ep01.mkv", tmp_path / "ep02.mkv"
    s1, s2 = tmp_path / "ep01.ass", tmp_path / "ep02.ass"
    for p in (v1, v2):
        p.write_text("v", encoding="utf-8")
    for p in (s1, s2):
        p.write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n", encoding="utf-8")

    ws = tmp_path / "work"
    loaded: list[str] = []
    job = Adding(ws, loaded.append)
    job.program = [sys.executable, str(fake)]

    prefetched_calls: list[str] = []

    def fake_prefetch(name: str, video: Path, spoken: str | None) -> Path:
        prefetched_calls.append(name)
        dest = ws / ".prefetch" / f"{name}.source.flac"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("flac", encoding="utf-8")
        return dest

    monkeypatch.setattr(job, "_prefetch_audio", fake_prefetch)
    job.enqueue(
        [
            {"name": "ep01", "video": v1, "subtitles": s1},
            {"name": "ep02", "video": v2, "subtitles": s2},
        ],
        offset=0.0,
    )
    assert job.all_ended.wait(timeout=30)
    assert loaded == ["ep01", "ep02"]
    assert prefetched_calls == ["ep02"]
    meta2 = json.loads((ws / "episodes" / "ep02" / "episode.json").read_text(encoding="utf-8"))
    assert "--audio" in meta2["args"]
    assert "--move-audio" in meta2["args"]
