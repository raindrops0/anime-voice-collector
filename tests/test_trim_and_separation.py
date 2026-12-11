"""Tests for clip fine-tuning (trim + text edit, waveform, export) and skip/reuse separation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from avoc import pipeline
from avoc.adding import Adding
from avoc.app.server import AppState, create_app
from tests.fixtures import episode


def _workspace_with_audio(tmp_path: Path) -> tuple[Path, AppState, str]:
    root = tmp_path / "ws"
    episodes = root / "episodes"
    episodes.mkdir(parents=True)
    ep = episode(
        episodes,
        "ep01",
        np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
        spans=[{"start": 1.0, "end": 2.5}, {"start": 3.0, "end": 4.2}],
    )
    # Write a real 6-second vocal track and 16 kHz analysis WAV so waveform & export work.
    rate = 44100
    t = np.linspace(0, 6.0, rate * 6, endpoint=False, dtype=np.float32)
    sf.write(ep / "ep01.wav", 0.2 * np.sin(2 * np.pi * 440 * t), rate)
    t16 = np.linspace(0, 6.0, 16000 * 6, endpoint=False, dtype=np.float32)
    sf.write(ep / "analysis.wav", 0.3 * np.sin(2 * np.pi * 440 * t16), 16000)
    # Update episode.json sample_rate to match 44100 (for export MIN_SAMPLE_RATE check).
    from avoc.project import cache_signature, read_json, write_json

    meta = read_json(ep / "episode.json")
    meta["sample_rate"] = rate
    write_json(ep / "episode.json", meta)
    write_json(ep / "embeddings/redimnet2-b6/cache.json", cache_signature(ep, "redimnet2-b6"))

    state = AppState(root, models=("redimnet2-b6",), grouping="redimnet2-b6")
    clip_id = state.workspace.clips[0].id
    return root, state, clip_id


def test_clip_edit_waveform_and_export(tmp_path: Path) -> None:
    root, state, clip_id = _workspace_with_audio(tmp_path)
    client = TestClient(create_app(state))

    # 1. Waveform endpoint returns normalized peaks around the clip.
    wave = client.get(f"/api/clip/{clip_id}/waveform?pad=1.5&bins=60")
    assert wave.status_code == 200
    body = wave.json()
    assert body["clip"] == clip_id
    assert body["window_start"] == 0.0
    assert body["window_end"] == 4.0
    assert len(body["peaks"]) == 60
    assert max(body["peaks"]) == 1.0

    # 2. Edit boundaries and spoken text.
    edited = client.post(
        "/api/clip/edit",
        json={"clip": clip_id, "start": 1.2, "end": 2.1, "text": "こんにちは"},
    )
    assert edited.status_code == 200
    clip_view = edited.json()["clip"]
    assert clip_view["start"] == 1.2
    assert clip_view["end"] == 2.1
    assert clip_view["duration"] == 0.9
    assert clip_view["orig_start"] == 1.0
    assert clip_view["orig_end"] == 2.5
    assert clip_view["edited"] is True
    assert clip_view["text"] == "こんにちは"
    assert clip_view["spoken"] == "こんにちは"
    assert clip_view["spoken_problem"] is None

    # 3. Label as a target character and verify export uses trimmed boundaries & edited text.
    res = client.post("/api/label", json={"clips": [clip_id], "label": "Alice"})
    assert res.status_code == 200
    out_dir = tmp_path / "exported"
    exported = client.post(
        "/api/export",
        json={"roles": ["Alice"], "form": "gpt-sovits", "out": str(out_dir)},
    )
    assert exported.status_code == 200
    train_list = (out_dir / "train.list").read_text(encoding="utf-8")
    assert "こんにちは" in train_list
    assert "00001.200000_00002.100000.wav" in train_list

    # 4. Persists across WorkspaceService reload.
    reloaded = AppState(root, models=("redimnet2-b6",), grouping="redimnet2-b6")
    reloaded_view = reloaded.view(reloaded.workspace.by_id[clip_id])
    assert reloaded_view["start"] == 1.2
    assert reloaded_view["end"] == 2.1
    assert reloaded_view["text"] == "こんにちは"
    assert reloaded_view["edited"] is True

    # 5. Reset restores original boundaries and clears edited flag.
    reset = client.post("/api/clip/edit", json={"clip": clip_id, "reset": True})
    assert reset.status_code == 200
    reset_view = reset.json()["clip"]
    assert reset_view["start"] == 1.0
    assert reset_view["end"] == 2.5
    assert reset_view["edited"] is False


def test_clip_edit_rejects_invalid_bounds(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    client = TestClient(create_app(state))

    bad = client.post("/api/clip/edit", json={"clip": clip_id, "start": 2.0, "end": 2.01})
    assert bad.status_code == 400

    too_long = client.post("/api/clip/edit", json={"clip": clip_id, "start": 1.0, "end": 99.0})
    assert too_long.status_code == 400

    # Clamping end to episode duration (6.0 s) leaves 0.02 s < 0.05 s, which must be rejected.
    near_eof = client.post("/api/clip/edit", json={"clip": clip_id, "start": 5.98, "end": 6.04})
    assert near_eof.status_code == 400


def test_clip_edit_bounds_only_preserves_text_and_clears_when_reverted(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    client = TestClient(create_app(state))

    # Trimming bounds without passing text must not fabricate spoken text or clear spoken_problem.
    before = state.view(state.workspace.by_id[clip_id])
    res = client.post(
        "/api/clip/edit",
        json={"clip": clip_id, "start": 1.1, "end": 2.4},
        headers={"X-Language": "en"},
    )
    assert res.status_code == 200
    after = res.json()["clip"]
    assert after["edited"] is True
    assert after["spoken"] == before["spoken"]
    assert after["spoken_problem"] == before["spoken_problem"]

    # Moving bounds back to original with no text edit clears the edit completely.
    reverted = client.post(
        "/api/clip/edit",
        json={"clip": clip_id, "start": 1.0, "end": 2.5},
        headers={"X-Language": "en"},
    )
    assert reverted.status_code == 200
    assert reverted.json()["clip"]["edited"] is False


def test_clip_edit_undo_history_and_commands_operation(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    client = TestClient(create_app(state))

    # 1. Edit via /api/commands (Operations) with request_id idempotency.
    cmd = client.post(
        "/api/commands",
        json={
            "operation": "edit_clip",
            "payload": {"clip": clip_id, "start": 1.25, "end": 2.25, "text": "テスト"},
            "request_id": "req-edit-1",
            "expected_revision": state.store.revision,
        },
    )
    assert cmd.status_code == 200
    assert cmd.json()["clip"]["edited"] is True
    assert cmd.json()["state"]["can_undo"] is True

    # Replaying the same request_id returns the saved result without creating a second batch.
    replay = client.post(
        "/api/commands",
        json={
            "operation": "edit_clip",
            "payload": {"clip": clip_id, "start": 1.25, "end": 2.25, "text": "テスト"},
            "request_id": "req-edit-1",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["clip"]["start"] == 1.25

    # 2. History lists the trim step with edits == 1.
    hist = client.get("/api/history").json()["entries"]
    assert len(hist) == 1
    assert hist[0]["edits"] == 1
    assert hist[0]["first"] == clip_id

    # 3. Undo restores original bounds and clears edited flag.
    undone = client.post("/api/undo")
    assert undone.status_code == 200
    restored = undone.json()["updated"][0]
    assert restored["id"] == clip_id
    assert restored["start"] == 1.0
    assert restored["end"] == 2.5
    assert restored["edited"] is False

    # 4. Reverting the undo batch puts the trim back.
    undo_batch = undone.json()["batch"]
    redone = client.post("/api/revert", json={"batches": [undo_batch]})
    assert redone.status_code == 200
    reapplied = redone.json()["updated"][0]
    assert reapplied["start"] == 1.25
    assert reapplied["end"] == 2.25
    assert reapplied["text"] == "テスト"
    assert reapplied["edited"] is True


def test_waveform_reads_stereo_and_handles_non_finite_pad(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    ep_dir = Path(state.workspace.episodes["ep01"]["directory"])
    # Write stereo audio where only the right channel has signal.
    t16 = np.linspace(0, 6.0, 16000 * 6, endpoint=False, dtype=np.float32)
    stereo = np.stack([np.zeros_like(t16), 0.4 * np.sin(2 * np.pi * 440 * t16)], axis=1)
    sf.write(ep_dir / "analysis.wav", stereo, 16000)

    wave = state.playback.waveform(clip_id, pad=float("nan"), bins=50)
    assert len(wave["peaks"]) == 50
    assert max(wave["peaks"]) == 1.0


def test_skip_separation_and_vocals_conflict(tmp_path: Path, monkeypatch: Any) -> None:
    video = tmp_path / "ep1.mp4"
    subs = tmp_path / "ep1.srt"
    vocals = tmp_path / "vocals.wav"
    video.write_bytes(b"v")
    subs.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    vocals.write_bytes(b"a")

    with pytest.raises(ValueError):
        pipeline.prepare(
            video,
            subs,
            tmp_path / "out",
            "ep01",
            vocals=vocals,
            skip_separation=True,
        )

    # Adding passes --skip-separation and --vocals to the child CLI command.
    launched: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kwargs: Any) -> Any:
        launched.append(cmd)
        raise RuntimeError("stop after capture")

    monkeypatch.setattr("avoc.adding.subprocess.Popen", fake_popen)
    monkeypatch.setattr("avoc.adding.shutil.which", lambda _: "ffmpeg")

    job1 = Adding(tmp_path / "ws1", lambda _: None)
    with pytest.raises(RuntimeError, match="stop after capture"):
        job1.start(video, subs, offset=0.0, name="ep01", skip_separation=True)
    assert "--skip-separation" in launched[-1]

    job2 = Adding(tmp_path / "ws2", lambda _: None)
    with pytest.raises(RuntimeError, match="stop after capture"):
        job2.start(video, subs, offset=0.0, name="ep02", vocals=vocals)
    assert "--vocals" in launched[-1]
    assert "--move-vocals" not in launched[-1]
    assert str(vocals) in launched[-1]

    job3 = Adding(tmp_path / "ws3", lambda _: None)
    with pytest.raises(RuntimeError, match="stop after capture"):
        job3.start(video, subs, offset=0.0, name="ep03", vocals=vocals, move_vocals=True)
    assert "--vocals" in launched[-1]
    assert "--move-vocals" in launched[-1]


def test_prepare_move_vocals_moves_only_on_success(tmp_path: Path, monkeypatch: Any) -> None:
    import json

    import soundfile as sf

    monkeypatch.setattr(pipeline, "video_seconds", lambda _: 4.0)

    def fake_analysis_copy(_src: Path, dest: Path) -> Path:
        sr16 = 16_000
        a = np.zeros(sr16 * 4, dtype=np.float32)
        a[sr16 : sr16 * 3] = 0.2 * np.sin(2 * np.pi * 440 * np.arange(sr16 * 2) / sr16)
        sf.write(dest, a, sr16)
        return dest

    monkeypatch.setattr("avoc.audio.make_analysis_copy", fake_analysis_copy)
    monkeypatch.setattr("avoc.audio.shutil.which", lambda _: None)

    sr = 44_100
    samples = np.zeros(sr * 4, dtype=np.float32)
    samples[sr : sr * 3] = 0.2 * np.sin(2 * np.pi * 440 * np.arange(sr * 2) / sr)
    audio = tmp_path / "source.wav"
    vocals = tmp_path / "ep01.vocals.wav"
    video = tmp_path / "ep01.mp4"
    sf.write(audio, samples, sr)
    sf.write(vocals, samples, sr)
    video.write_bytes(b"v")

    # Failing prepare (subtitles outside audio) must leave the source vocal file untouched.
    bad_subs = tmp_path / "bad.srt"
    bad_subs.write_text("1\n00:01:00,000 --> 00:01:02,000\nHi\n", encoding="utf-8")
    with pytest.raises(ValueError):
        pipeline.prepare(
            video,
            bad_subs,
            tmp_path / "failed_out",
            "ep01",
            vocals=vocals,
            offset=0.0,
            audio=audio,
            move_vocals=True,
        )
    assert vocals.is_file()

    # Succeeding prepare moves the vocal file into out/separated/ and records the new path.
    good_subs = tmp_path / "good.srt"
    good_subs.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n", encoding="utf-8")
    out = tmp_path / "ok_out"
    pipeline.prepare(
        video,
        good_subs,
        out,
        "ep01",
        vocals=vocals,
        offset=0.0,
        audio=audio,
        move_vocals=True,
    )
    from avoc.project import read_episode

    moved = out / "separated" / vocals.name
    assert not vocals.exists()
    assert moved.is_file()
    meta = json.loads((out / "episode.json").read_text(encoding="utf-8"))
    assert meta["vocals"] == f"separated/{vocals.name}"
    assert read_episode(out)["vocals"] == str(moved.resolve())


def test_versioned_media_cut_allows_private_caching(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    client = TestClient(create_app(state))

    versioned = client.get(f"/media/audio/{clip_id}.wav?v=1-2.5")
    assert versioned.status_code == 200
    assert "max-age=" in versioned.headers.get("cache-control", "")

    unversioned = client.get(f"/media/audio/{clip_id}.wav")
    assert unversioned.status_code == 200
    assert unversioned.headers.get("cache-control") == "no-cache"

    fresh = client.get(f"/media/audio/{clip_id}.wav?v=1-2.5&fresh=1")
    assert fresh.status_code == 200
    assert fresh.headers.get("cache-control") == "no-cache"


def test_download_separation_model_allows_gzip_and_catches_truncation(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import requests
    from audio_separator.separator import Separator

    from avoc.audio import download_separation_model

    class FakeResponse:
        def __init__(self, headers: dict[str, str], chunks: list[bytes]) -> None:
            self.status_code = 200
            self.headers = headers
            self._chunks = chunks

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def iter_content(self, chunk_size: int = 65536) -> list[bytes]:
            return self._chunks

    responses: dict[str, FakeResponse] = {
        "https://example.test/gzip.json": FakeResponse(
            {"content-length": "10", "content-encoding": "gzip"},
            [b'{"ok": true, "padding": "longer than wire size"}'],
        ),
        "https://example.test/truncated.bin": FakeResponse(
            {"content-length": "100"},
            [b"short"],
        ),
    }

    monkeypatch.setattr(requests, "get", lambda url, **_kw: responses[url])

    def fake_download_model_files(self: Any, model: str) -> None:
        self.download_file_if_not_exists(
            "https://example.test/gzip.json", str(tmp_path / "gzip.json")
        )
        if model == "truncated.ckpt":
            self.download_file_if_not_exists(
                "https://example.test/truncated.bin", str(tmp_path / model)
            )

    monkeypatch.setattr(Separator, "download_model_files", fake_download_model_files)

    download_separation_model(lambda _: None, models_dir=tmp_path, model="ok.ckpt")
    assert (tmp_path / "gzip.json").read_bytes().startswith(b'{"ok": true')

    with pytest.raises(RuntimeError, match="Incomplete download"):
        download_separation_model(lambda _: None, models_dir=tmp_path, model="truncated.ckpt")
    assert not (tmp_path / "truncated.ckpt").exists()
    # Partial bytes are preserved in .part so the next attempt resumes via HTTP Range.
    assert (tmp_path / "truncated.ckpt.part").read_bytes() == b"short"


def test_carry_on_after_cut_with_skip_separation_does_not_pass_vocals(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from avoc.adding import Adding
    from avoc.project import save_episode, write_json

    ep_dir = tmp_path / "episodes" / "ep01"
    ep_dir.mkdir(parents=True)
    video = tmp_path / "ep01.mkv"
    subs = tmp_path / "ep01.srt"
    vocals = ep_dir / "source.flac"
    video.write_bytes(b"v")
    subs.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    vocals.write_bytes(b"a")
    save_episode(
        ep_dir,
        {
            "schema": "episode.v1",
            "name": "ep01",
            "video": str(video),
            "subtitles": str(subs),
            "vocals": str(vocals),
            "subtitle_offset": 0.0,
        },
    )
    write_json(ep_dir / "segments.json", [{"id": "c1", "start": 0.0, "end": 1.5, "text": "a"}])
    adding = Adding(tmp_path, lambda _: None)
    adding._remember(
        "ep01",
        video,
        subs,
        None,
        None,
        None,
        None,
        vocals=None,
        skip_separation=True,
        move_vocals=False,
    )

    seen: dict[str, Any] = {}

    def fake_launch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"state": "running", "episode": "ep01"}

    monkeypatch.setattr("avoc.adding.shutil.which", lambda _: "ffmpeg")
    monkeypatch.setattr(adding, "_launch", fake_launch)
    result = adding.carry_on("ep01")
    assert result["episode"] == "ep01"
    # _launch receives vocals=None and skip_separation=True (positions 7 and 8).
    assert seen["args"][7] is None
    assert seen["args"][8] is True


def test_exact_minimum_duration_and_fractional_end(tmp_path: Path) -> None:
    root, state, clip_id = _workspace_with_audio(tmp_path)
    state.edit_clip(clip_id, start=2.0, end=2.05)
    path = root / "episodes" / "ep01" / "ep01.wav"
    sf.write(path, np.zeros(44100 * 6 - 10), 44100)
    state.edit_clip(clip_id, start=5.0, end=6.0)
    assert state.store.edits[clip_id]["end"] == 5.999


def test_text_only_edits_keep_audio_cut(tmp_path: Path) -> None:
    _, state, clip_id = _workspace_with_audio(tmp_path)
    path = state.playback.media("audio", clip_id)
    state.edit_clip(clip_id, text="Hello")
    assert path.exists()
    state.change(state.store.undo)
    assert path.exists()
    state.edit_clip(clip_id, end=2.0)
    assert not path.exists()
