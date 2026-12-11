"""Regression tests.

Covers: the voiceprint cache, preparing and adding episodes, and the command list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from typer.testing import CliRunner

from avoc import pipeline
from avoc.cli import app
from avoc.project import (
    cache_signature,
    read_episode,
    read_json,
    save_episode,
    segment_rows,
    write_json,
)


@pytest.fixture(autouse=True)
def no_quality_features(monkeypatch: Any) -> None:
    """The fixture episodes have no real audio for WavLM to read."""
    monkeypatch.setattr(pipeline.quality, "compute", lambda *args, **kwargs: 0)


def episode(root: Path, name: str) -> Path:
    directory = root / name
    directory.mkdir()
    vocals = directory / f"{name}.wav"
    sf.write(vocals, np.sin(np.arange(44100 * 6) * 0.05) * 0.1, 44100)
    analysis = directory / "analysis.wav"
    analysis.write_bytes(b"fixture for cache fingerprint")
    write_json(
        directory / "episode.json",
        {
            "schema": "episode.v1",
            "name": name,
            "vocals": str(vocals),
            "analysis": str(analysis),
            "source": str(vocals),
            "sample_rate": 44100,
        },
    )
    rows = segment_rows(
        name, [{"start": 0, "end": 2}, {"start": 2, "end": 4}, {"start": 5, "end": 5.5}]
    )
    write_json(directory / "segments.json", rows)
    cache = directory / "embeddings/redimnet2-b6"
    cache.mkdir(parents=True)
    np.save(cache / "vectors.npy", np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32))
    write_json(cache / "metadata.json", rows[:2])
    write_json(cache / "cache.json", cache_signature(directory, "redimnet2-b6"))
    return directory


def tone_copy(voice: tuple[float, float] | None = None) -> Any:
    """A stand-in for `make_analysis_copy`: a 16 kHz track, a steady tone everywhere, or only from
    `voice[0]` to `voice[1]` seconds with silence around it."""

    def make(src: Path, dst: Path) -> None:
        rate = 16000
        samples = np.sin(np.arange(rate * 6) * 0.3) * 0.1
        if voice is not None:
            quiet = np.ones_like(samples, dtype=bool)
            quiet[int(voice[0] * rate) : int(voice[1] * rate)] = False
            samples[quiet] = 0.0
        sf.write(dst, samples, rate)

    return make


def test_cached_embed_does_not_load_models(tmp_path: Path, monkeypatch: Any) -> None:
    directory = episode(tmp_path, "ep1")

    def fail(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Reusing the cache should not call the voiceprint model")

    monkeypatch.setattr(pipeline, "embed_segments", fail)
    assert pipeline.embed(directory)["cached"]


@pytest.mark.parametrize("changed", ["audio", "segments", "metadata"])
def test_cache_drift_is_detected(tmp_path: Path, changed: str) -> None:
    directory = episode(tmp_path, "ep1")
    if changed == "audio":
        (directory / "analysis.wav").write_bytes(b"changed")
    elif changed == "segments":
        write_json(directory / "segments.json", segment_rows("ep1", [{"start": 0, "end": 1.9}]))
    else:
        p = directory / "embeddings/redimnet2-b6/metadata.json"
        rows = read_json(p)
        rows[0]["end"] = 1.9
        write_json(p, rows)
    with pytest.raises(ValueError):
        pipeline.load_embeddings(directory, "redimnet2-b6")


def test_prepare_uses_subtitle_boundaries_keeps_short_lines(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from avoc import audio

    directory = episode(tmp_path, "ep1")
    source = directory / "ep1.wav"
    subtitles = tmp_path / "test.srt"
    subtitles.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHi\n\n2\n00:00:04,000 --> 00:00:04,500\nOh\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(audio, "make_analysis_copy", tone_copy())

    def fail(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("An explicit offset should not load the alignment model")

    monkeypatch.setattr(audio, "detect_speech", fail)
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(pipeline, "video_seconds", lambda path: audio.audio_info(source).duration)
    out = tmp_path / "prepared"
    pipeline.prepare(video, subtitles, out, "new", source, -0.5, audio=source)
    rows = read_json(out / "segments.json")
    assert [(r["start"], r["end"]) for r in rows] == [(0.5, 2.5), (3.5, 4.0)]
    assert [(r["line_start"], r["line_end"]) for r in rows] == [(0.5, 2.5), (3.5, 4.0)]
    assert not (out / "quality.json").exists()
    assert read_episode(out)["video"] == str(video.resolve())


def test_a_workspace_still_finds_its_files_after_being_moved(tmp_path: Path) -> None:
    import shutil

    before, after = tmp_path / "cloud" / "work", tmp_path / "home" / "work"
    folder = before / "episodes" / "ep01"
    folder.mkdir(parents=True)
    video = before / "input" / "ep01.mkv"
    outside = tmp_path / "ep01.ja.srt"
    meta = {"name": "ep01", "video": str(video), "vocals": str(folder / "vocals.flac")}
    save_episode(folder, {**meta, "subtitles": str(outside)})
    saved = read_json(folder / "episode.json")
    assert saved["video"] == "../../input/ep01.mkv"
    assert saved["vocals"] == "vocals.flac"
    assert saved["subtitles"] == str(outside)
    after.parent.mkdir()
    shutil.move(before, after)
    moved = read_episode(after / "episodes" / "ep01")
    assert moved["video"] == str((after / "input" / "ep01.mkv").resolve())
    assert moved["vocals"] == str((after / "episodes" / "ep01" / "vocals.flac").resolve())
    assert moved["subtitles"] == str(outside)


def test_prepare_tightens_a_line_to_its_voice_and_keeps_its_id(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from avoc import audio
    from avoc.stages.trim import KEEP_AFTER, KEEP_BEFORE

    directory = episode(tmp_path, "ep1")
    source = directory / "ep1.wav"
    subtitles = tmp_path / "test.srt"
    subtitles.write_text("1\n00:00:01,000 --> 00:00:04,000\nHi\n", encoding="utf-8")
    # The subtitle shows from 1 to 4 seconds; the voice is only from 2 to 3.
    monkeypatch.setattr(audio, "make_analysis_copy", tone_copy((2.0, 3.0)))
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(pipeline, "video_seconds", lambda path: audio.audio_info(source).duration)
    out = tmp_path / "prepared"
    pipeline.prepare(video, subtitles, out, "new", source, 0.0, audio=source)
    (row,) = read_json(out / "segments.json")
    assert row["start"] == pytest.approx(2.0 - KEEP_BEFORE, abs=0.011)
    assert row["end"] == pytest.approx(3.0 + KEEP_AFTER, abs=0.011)
    assert (row["line_start"], row["line_end"]) == (1.0, 4.0)
    # The ID comes from the subtitle time, so it is the same as before the edges moved.
    assert row["id"] == segment_rows("new", [{"start": 1.0, "end": 4.0}])[0]["id"]


def test_prepare_cuts_subtitles_in_the_spoken_language_one_person_at_a_time(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from avoc import audio

    directory = episode(tmp_path, "ep1")
    source = directory / "ep1.wav"
    subtitles = tmp_path / "ja.srt"
    subtitles.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n（マルゼン）ん？\n（記者）あれは\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nよかった\n思ったより元気そうね\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(audio, "make_analysis_copy", tone_copy())
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(pipeline, "video_seconds", lambda path: audio.audio_info(source).duration)
    out = tmp_path / "prepared"
    result = pipeline.prepare(video, subtitles, out, "new", source, 0.0, audio=source, spoken="ja")
    rows = read_json(out / "segments.json")
    assert [(r["start"], round(r["end"], 3)) for r in rows] == [
        (1.0, 1.25),
        (1.25, 2.0),
        (3.0, 4.0),
    ]
    assert result["by_turns"]
    assert read_json(out / "episode.json")["segmentation"] == "speaker_turns"


def test_prepare_refuses_audio_from_another_source(tmp_path: Path, monkeypatch: Any) -> None:
    directory = episode(tmp_path, "ep1")
    subtitles = tmp_path / "test.srt"
    subtitles.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(pipeline, "video_seconds", lambda path: 999.0)
    with pytest.raises(ValueError, match="different durations"):
        pipeline.prepare(
            video, subtitles, tmp_path / "x", "new", offset=0.0, audio=directory / "ep1.wav"
        )
    with pytest.raises(ValueError, match="Video does not exist"):
        pipeline.prepare(tmp_path / "none.mp4", subtitles, tmp_path / "y", "new")


def test_prepare_says_when_the_video_cannot_be_read(tmp_path: Path, monkeypatch: Any) -> None:
    import avoc.audio

    subtitles = tmp_path / "test.srt"
    subtitles.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    video = tmp_path / "ep1.mkv"
    video.write_bytes(b"not a video")
    monkeypatch.setattr(avoc.audio, "audio_tracks", lambda path: [])
    monkeypatch.setattr(avoc.audio, "can_read", lambda path: False)
    with pytest.raises(ValueError, match="Is it a video"):
        pipeline.prepare(video, subtitles, tmp_path / "x", "new", offset=0.0)
    monkeypatch.setattr(avoc.audio, "can_read", lambda path: True)
    with pytest.raises(ValueError, match="no audio track"):
        pipeline.prepare(video, subtitles, tmp_path / "x", "new", offset=0.0)
    assert not (tmp_path / "x").exists()


def test_add_refuses_a_missing_file_before_starting(tmp_path: Path) -> None:
    subtitles = tmp_path / "test.srt"
    subtitles.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    lines: list[str] = []
    with pytest.raises(ValueError, match="Secondary subtitles not found"):
        pipeline.add_episode(
            tmp_path / "ws", video, subtitles, display_subtitles=tmp_path / "none.ass",
            report=lines.append,
        )  # fmt: skip
    assert lines == []
    assert not (tmp_path / "ws").exists()


def test_prepare_without_offset_uses_detect_speech(tmp_path: Path, monkeypatch: Any) -> None:
    from avoc import audio

    directory = episode(tmp_path, "ep1")
    source = directory / "ep1.wav"
    subtitles = tmp_path / "test.srt"
    subtitles.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHi\n\n2\n00:00:04,000 --> 00:00:04,500\nOh\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(audio, "make_analysis_copy", tone_copy())
    called: list[Path] = []

    def fake_vad(wav: Path) -> tuple[list[tuple[float, float]], Any]:
        called.append(wav)
        return [(0.5, 2.5), (3.5, 4.0)], None

    monkeypatch.setattr(audio, "detect_speech_with_probs", fake_vad)
    video = tmp_path / "ep1.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr(pipeline, "video_seconds", lambda path: audio.audio_info(source).duration)
    out = tmp_path / "prepared"
    summary = pipeline.prepare(video, subtitles, out, "new", source, None, audio=source)
    assert len(called) == 1
    assert summary["offset"] == pytest.approx(-0.5)
    assert summary["overlap"] == pytest.approx(1.0)


def _fake_prepare(calls: list[str]) -> Any:
    def prepare(video: Path, subtitles: Path, out: Path, name: str, *args: Any) -> Any:
        calls.append(name)
        episode(out.parent, name)
        meta = read_json(out / "episode.json")
        write_json(out / "episode.json", {**meta, "video": str(video.resolve())})
        return {"episode": name, "segments": 3, "offset": -0.9, "overlap": None, "by_turns": False}

    return prepare


def test_add_names_the_next_episode_and_resumes_after_a_failure(
    tmp_path: Path, monkeypatch: Any
) -> None:
    workspace = tmp_path / "ws"
    (workspace / "episodes" / "ep03").mkdir(parents=True)
    video, subtitles = tmp_path / "a.mp4", tmp_path / "a.srt"
    video.write_bytes(b"video")
    subtitles.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    prepared: list[str] = []
    monkeypatch.setattr("avoc.audio.download_separation_model", lambda *_a, **_kw: None)
    monkeypatch.setattr(pipeline, "prepare", _fake_prepare(prepared))
    embedded: list[str] = []

    def embed_then_fail(directory: Path, model: str, device: str) -> Any:
        if model == "kyaraembed" and "kyaraembed" not in embedded:
            embedded.append(model)
            raise RuntimeError("not enough GPU memory")
        embedded.append(model)

    monkeypatch.setattr(pipeline, "embed", embed_then_fail)
    with pytest.raises(RuntimeError):
        pipeline.add_episode(workspace, video, subtitles, device="cpu")
    result = pipeline.add_episode(workspace, video, subtitles, device="cpu")
    assert result["episode"] == "ep04"
    assert prepared == ["ep04"]
    assert embedded == ["anime-va", "kyaraembed", "anime-va", "kyaraembed", "redimnet2-plus"]

    other = tmp_path / "b.mp4"
    other.write_bytes(b"video")
    with pytest.raises(ValueError, match="another video"):
        pipeline.add_episode(workspace, other, subtitles, name="ep04", device="cpu")


def test_add_removes_a_half_prepared_episode(tmp_path: Path, monkeypatch: Any) -> None:
    def broken(video: Path, subtitles: Path, out: Path, *args: Any) -> Any:
        out.mkdir(parents=True)
        (out / "source.flac").write_bytes(b"half")
        raise ValueError("Subtitle alignment overlap is too low")

    monkeypatch.setattr("avoc.audio.download_separation_model", lambda *_a, **_kw: None)
    monkeypatch.setattr(pipeline, "prepare", broken)
    workspace = tmp_path / "ws"
    video, subtitles = tmp_path / "a.mp4", tmp_path / "a.srt"
    video.write_bytes(b"video")
    subtitles.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    with pytest.raises(ValueError, match="overlap is too low"):
        pipeline.add_episode(workspace, video, subtitles, device="cpu")
    assert not (workspace / "episodes" / "ep01").exists()


def test_cli_has_one_route() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("doctor", "add", "prepare", "embed", "set-display-subtitles", "app"):
        assert command in result.stdout
    for old in (
        "group",
        "evaluate",
        "drift",
        "extend",
        "label-plan",
        "import-labels",
        "set-text-subtitles",
    ):
        assert old not in result.stdout


def test_add_cuts_a_bilingual_file_from_the_spoken_language_style(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Japanese and Chinese in their own styles, as HaSub does: both are dialogue, but clips are
    cut from the Japanese one only, so the file is cut one person at a time."""
    import pysubs2

    import avoc.audio

    subs = pysubs2.SSAFile()
    for k in range(10):
        for style, text in (("JP", f"日本語の台詞{k}だよ"), ("CN", f"中文第{k}句")):
            event = pysubs2.SSAEvent(start=k * 2000, end=k * 2000 + 1500, text=text)
            event.style = style
            subs.append(event)
    subtitles = tmp_path / "both.ass"
    subs.save(str(subtitles))
    video = tmp_path / "a.mp4"
    video.write_bytes(b"video")
    (tmp_path / "ws" / "episodes").mkdir(parents=True)
    chosen: list[Any] = []

    def prepare(video: Path, subtitles: Path, out: Path, name: str, *args: Any) -> Any:
        chosen.append(args[4])
        return _fake_prepare([])(video, subtitles, out, name)

    monkeypatch.setattr(pipeline, "prepare", prepare)
    monkeypatch.setattr(pipeline, "embed", lambda *args: None)
    monkeypatch.setattr(avoc.audio, "audio_tracks", lambda path: [])
    monkeypatch.setattr(avoc.audio, "download_separation_model", lambda *_a, **_kw: None)
    lines: list[str] = []
    pipeline.add_episode(tmp_path / "ws", video, subtitles, device="cpu", report=lines.append)
    assert chosen == [["JP"]]
    assert "Dialogue taken from JP (10); left out: CN (10). To change this, use --styles" in lines
