"""Season-batch overlapped pipeline: overlap GPU vocal separation of episode N+1 with CPU
audio extraction, Silero VAD, trimming, and subtitle alignment of episode N.

Strictly one GPU task runs at a time (either vocal separation or voiceprint/quality extraction),
preventing VRAM contention on 8 GB GPUs while keeping the GPU busy across consecutive episodes.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avoc import quality
from avoc.language import say
from avoc.project import load_episode, read_episode, resolve_device, validate_name


@dataclass(frozen=True)
class SeasonEpisode:
    """One episode specification for overlapped season import."""

    name: str
    video: Path
    subtitles: Path
    display_subtitles: Path | None = None
    vocals: Path | None = None
    offset: float | None = None
    styles: list[str] | None = None
    spoken: str | None = None
    skip_separation: bool = False
    move_vocals: bool = False


@dataclass
class _Extracted:
    episode: SeasonEpisode
    audio: Path
    sample_rate: int
    spoken: str | None
    scratch_dir: Path | None = None


@dataclass
class _Separated:
    episode: SeasonEpisode
    audio: Path
    vocals: Path | None
    scratch_dir: Path | None = None
    move_audio: bool = False
    move_vocals: bool = False


@dataclass
class EpisodeOutcome:
    """Outcome of one episode in a season batch."""

    name: str
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None


def _default_extract(item: SeasonEpisode, staging_root: Path) -> _Extracted:
    from avoc.audio import audio_info, audio_tracks, can_read, extract_audio
    from avoc.pipeline import choose_track

    scratch = Path(tempfile.mkdtemp(prefix=f".avoc-stage-{item.name}-", dir=staging_root))
    try:
        tracks = audio_tracks(item.video)
        if not tracks and not can_read(item.video):
            raise ValueError(
                say(
                    f"FFmpeg 读不了这个文件，它是视频吗：{item.video}",
                    f"FFmpeg cannot read this file. Is it a video? {item.video}",
                )
            )
        if not tracks:
            raise ValueError(
                say(f"视频里没有音轨：{item.video}", f"the video has no audio track: {item.video}")
            )
        track, spoken, _ = choose_track(tracks, item.spoken)
        extracted = scratch / "source.flac"
        extract_audio(item.video, extracted, track or 0)
        info = audio_info(extracted)
        return _Extracted(
            episode=item,
            audio=extracted,
            sample_rate=info.sample_rate,
            spoken=spoken,
            scratch_dir=scratch,
        )
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def _default_separate(
    extracted: _Extracted,
    device: str,
    report: Callable[[str], None],
) -> _Separated:
    from avoc.audio import (
        MODELS_DIR,
        SEPARATION_MODEL,
        SEPARATION_MODEL_CPU,
        download_separation_model,
        separate_vocals,
    )

    item = extracted.episode
    if item.skip_separation or item.vocals is not None:
        return _Separated(
            episode=item,
            audio=extracted.audio,
            vocals=item.vocals,
            scratch_dir=extracted.scratch_dir,
            move_audio=True,
            move_vocals=item.move_vocals,
        )

    sep_model = SEPARATION_MODEL if device == "cuda" else SEPARATION_MODEL_CPU
    precision = "fp16" if device == "cuda" else "fp32"
    download_separation_model(report, MODELS_DIR, sep_model)
    report(
        say(
            f"{item.name}：正在分离人声",
            f"{item.name}: separating vocals",
        )
    )
    sep_out = (extracted.scratch_dir or extracted.audio.parent) / "separated"
    vocals = separate_vocals(
        extracted.audio,
        sep_out,
        MODELS_DIR,
        extracted.sample_rate,
        model_filename=sep_model,
        precision=precision,
    )
    return _Separated(
        episode=item,
        audio=extracted.audio,
        vocals=vocals,
        scratch_dir=extracted.scratch_dir,
        move_audio=True,
        move_vocals=True,
    )


def _default_cpu_prepare(
    workspace: Path,
    separated: _Separated,
    device: str,
    report: Callable[[str], None],
) -> Path:
    from avoc.adding import _remove
    from avoc.pipeline import attach_display_subtitles, prepare

    item = separated.episode
    out = workspace / "episodes" / item.name
    report(
        say(
            f"{item.name}：正在后台对齐字幕与裁剪片段（CPU）",
            f"{item.name}: aligning subtitles and trimming clips on CPU",
        )
    )
    try:
        prepare(
            video=item.video,
            subtitles=item.subtitles,
            out=out,
            name=item.name,
            vocals=separated.vocals,
            offset=item.offset,
            device=device,
            audio=separated.audio,
            styles=item.styles,
            spoken=item.spoken,
            skip_separation=item.skip_separation,
            move_vocals=separated.move_vocals,
            move_audio=separated.move_audio,
        )
    except BaseException:
        if out.exists():
            _remove(out)
        raise
    finally:
        if separated.scratch_dir is not None:
            shutil.rmtree(separated.scratch_dir, ignore_errors=True)

    if item.display_subtitles is not None:
        try:
            attach_display_subtitles(out, item.display_subtitles)
        except ValueError as exc:
            report(
                say(
                    f"注意：{item.name} 辅助字幕没配上：{exc}",
                    f"Note: {item.name} secondary subtitles were not attached: {exc}",
                )
            )
    return out


def _default_gpu_finalize(
    workspace: Path,
    item: SeasonEpisode,
    out: Path,
    device: str,
    report: Callable[[str], None],
) -> dict[str, Any]:
    from avoc.pipeline import embed, missing_text_note
    from avoc.settings import GROUPING_MODEL
    from avoc.workspace import detect_workspace_models

    models = list(dict.fromkeys((*detect_workspace_models(workspace), GROUPING_MODEL)))
    for model in models:
        report(
            say(f"{item.name}：计算声纹：{model}", f"{item.name}: computing voiceprints: {model}")
        )
        embed(out, model, device)
    if not quality.cached(out):
        report(
            say(
                f"{item.name}：计算质量特征（WavLM）",
                f"{item.name}: computing quality features (WavLM)",
            )
        )
        quality.compute(out, device)
    if note := missing_text_note(read_episode(out)):
        report(note)
    _, rows = load_episode(out)
    return {"episode": item.name, "directory": str(out), "segments": len(rows), "models": models}


def run_season_pipeline(
    workspace: Path,
    episodes: list[SeasonEpisode],
    *,
    device: str = "auto",
    report: Callable[[str], None] = lambda _: None,
    on_episode_done: Callable[[EpisodeOutcome], None] | None = None,
    cancel: threading.Event | None = None,
    extract_fn: Callable[[SeasonEpisode, Path], _Extracted] | None = None,
    separate_fn: Callable[[_Extracted, str, Callable[[str], None]], _Separated] | None = None,
    cpu_prepare_fn: Callable[[Path, _Separated, str, Callable[[str], None]], Path] | None = None,
    gpu_finalize_fn: Callable[
        [Path, SeasonEpisode, Path, str, Callable[[str], None]], dict[str, Any]
    ]
    | None = None,
) -> list[EpisodeOutcome]:
    """Import a batch of episodes with 2-lane GPU/CPU overlap:

    - CPU lane 1 (pre-extract): extracts episode N+1's audio while episode N uses the GPU.
    - GPU lane (main thread, strictly 1 GPU task at a time): runs vocal separation for episode N,
      immediately hands off to CPU lane 2 for VAD/alignment/trimming, starts vocal separation for
      episode N+1, and prioritizes GPU voiceprint/quality finalization of completed CPU-prepared
      episodes so each episode finishes as early as possible.
    """
    if not episodes:
        return []
    for ep in episodes:
        validate_name(ep.name)

    resolved_device = resolve_device(device)
    staging_root = workspace / ".prefetch"
    staging_root.mkdir(parents=True, exist_ok=True)

    do_extract = extract_fn or _default_extract
    do_separate = separate_fn or _default_separate
    do_cpu_prepare = cpu_prepare_fn or _default_cpu_prepare
    do_gpu_finalize = gpu_finalize_fn or _default_gpu_finalize

    outcomes: dict[str, EpisodeOutcome] = {}
    pending_cpu: list[tuple[SeasonEpisode, Future[Path]]] = []

    def _record(outcome: EpisodeOutcome) -> None:
        outcomes[outcome.name] = outcome
        if on_episode_done is not None:
            on_episode_done(outcome)

    def _drain_cpu_ready(*, wait_all: bool) -> None:
        """Finalize any episode whose CPU prepare has finished; if wait_all=True, drain all."""
        while pending_cpu:
            if not wait_all and not pending_cpu[0][1].done():
                break
            ep, fut = pending_cpu.pop(0)
            if cancel is not None and cancel.is_set():
                fut.cancel()
                continue
            try:
                out_dir = fut.result()
                res = do_gpu_finalize(workspace, ep, out_dir, resolved_device, report)
                _record(EpisodeOutcome(name=ep.name, ok=True, result=res))
            except Exception as exc:
                _record(EpisodeOutcome(name=ep.name, ok=False, error=str(exc)))

    try:
        with (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="avoc-season-extract") as ext_pool,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="avoc-season-cpu") as cpu_pool,
        ):
            next_ext: Future[_Extracted] | None = None
            if not (cancel is not None and cancel.is_set()):
                first = episodes[0]
                if not (workspace / "episodes" / first.name / "episode.json").exists():
                    next_ext = ext_pool.submit(do_extract, first, staging_root)

            try:
                for idx, ep in enumerate(episodes):
                    if cancel is not None and cancel.is_set():
                        break

                    # Finalize any already-CPU-prepared episode before starting new GPU sep.
                    _drain_cpu_ready(wait_all=False)

                    ep_dir = workspace / "episodes" / ep.name
                    already_cut = (ep_dir / "episode.json").exists()

                    # Pre-extract episode N+1 audio on CPU right before episode N uses GPU.
                    cur_ext = next_ext
                    next_ext = None
                    if idx + 1 < len(episodes) and not (cancel is not None and cancel.is_set()):
                        nxt = episodes[idx + 1]
                        if not (workspace / "episodes" / nxt.name / "episode.json").exists():
                            next_ext = ext_pool.submit(do_extract, nxt, staging_root)

                    if already_cut:
                        try:
                            res = do_gpu_finalize(workspace, ep, ep_dir, resolved_device, report)
                            _record(EpisodeOutcome(name=ep.name, ok=True, result=res))
                        except Exception as exc:
                            _record(EpisodeOutcome(name=ep.name, ok=False, error=str(exc)))
                        continue

                    if cur_ext is None:
                        cur_ext = ext_pool.submit(do_extract, ep, staging_root)

                    try:
                        extracted = cur_ext.result()
                    except Exception as exc:
                        _record(EpisodeOutcome(name=ep.name, ok=False, error=str(exc)))
                        continue

                    if cancel is not None and cancel.is_set():
                        if extracted.scratch_dir is not None:
                            shutil.rmtree(extracted.scratch_dir, ignore_errors=True)
                        break

                    try:
                        separated = do_separate(extracted, resolved_device, report)
                    except Exception as exc:
                        if extracted.scratch_dir is not None:
                            shutil.rmtree(extracted.scratch_dir, ignore_errors=True)
                        _record(EpisodeOutcome(name=ep.name, ok=False, error=str(exc)))
                        continue

                    if cancel is not None and cancel.is_set():
                        if separated.scratch_dir is not None:
                            shutil.rmtree(separated.scratch_dir, ignore_errors=True)
                        break

                    # Hand off CPU VAD + subtitle alignment + trimming while GPU moves on.
                    cpu_fut = cpu_pool.submit(
                        do_cpu_prepare, workspace, separated, resolved_device, report
                    )
                    pending_cpu.append((ep, cpu_fut))

                _drain_cpu_ready(wait_all=True)
            finally:
                if next_ext is not None and not next_ext.cancel():
                    try:
                        leftover = next_ext.result()
                        if leftover.scratch_dir is not None:
                            shutil.rmtree(leftover.scratch_dir, ignore_errors=True)
                    except BaseException:
                        pass
                for _, fut in pending_cpu:
                    fut.cancel()
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)

    return [outcomes[ep.name] for ep in episodes if ep.name in outcomes]
