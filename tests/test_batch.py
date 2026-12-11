"""Pairing the videos and subtitles in two folders by episode number, to add several episodes at
once."""

from __future__ import annotations

from pathlib import Path

import pytest

from avoc.batch import episode_number, pair


@pytest.mark.parametrize(
    ("name", "number"),
    [
        ("Gochuumon wa Usagi Desu ka 2015 S02E03-[1080p][BDRIP][x265.OPUS].mkv", 3),
        ("[kamigami] Gochuumon wa Usagi Desu ka S2 - 11 [1080p x265 Ma10p AAC][JPN].ass", 11),
        ("[Sakurato] Gochuumon wa Usagi Desu ka？ BLOOM [01][HEVC-10bit 1080p AAC][CHS].ass", 1),
        ("[HaSub][Gochuumon wa Usagi desu ka][12][BDRip][CHT, JPN].ass", 12),
        ("[Group] Show - 07v2 (BD 1080p).mkv", 7),
        ("ご注文はうさぎですか 第05話.srt", 5),
        ("Show EP09 1080p.mp4", 9),
        ("show 4 x264 10bit.mkv", 4),
        ("Title2 05.mkv", 5),
        ("Anime_05_remake2.mkv", 5),
        ("notes.ass", None),
    ],
)
def test_the_episode_number_is_read_from_the_file_name(name: str, number: int | None) -> None:
    assert episode_number(name) == number


def test_files_are_paired_by_number(tmp_path: Path) -> None:
    videos, subs = tmp_path / "v", tmp_path / "s"
    videos.mkdir()
    subs.mkdir()
    for name in ("Show S01E01 [AV1].mkv", "Show S01E01 [x265].mkv", "Show S01E02.mkv", "a.txt"):
        (videos / name).write_text("x", encoding="utf-8")
    for name in ("[G] Show - 02 [JPN].ass", "[G] Show - 03 [JPN].ass", "fonts.ass"):
        (subs / name).write_text("x", encoding="utf-8")
    # A file picked in the folder stands for the folder.
    found = pair(f'"{videos / "Show S01E02.mkv"}"', str(subs))
    assert [(e["number"], len(e["videos"]), len(e["subtitles"])) for e in found["episodes"]] == [
        (1, 2, 0),
        (2, 1, 1),
        (3, 0, 1),
    ]
    assert found["no_number"] == [str(subs / "fonts.ass")]
    with pytest.raises(ValueError, match="cannot find the subtitle folder"):
        pair(str(videos), str(tmp_path / "nowhere"))


def test_pair_supports_video_only_and_vocals_folder(tmp_path: Path) -> None:
    videos, subs, vocals = tmp_path / "v", tmp_path / "s", tmp_path / "voc"
    videos.mkdir()
    subs.mkdir()
    vocals.mkdir()
    (videos / "Show S01E01.mkv").write_text("x", encoding="utf-8")
    (videos / "Show S01E02.mkv").write_text("x", encoding="utf-8")
    (subs / "Show - 01.ass").write_text("x", encoding="utf-8")
    (vocals / "Show S01E01.vocals.flac").write_text("x", encoding="utf-8")

    video_only = pair(str(videos))
    assert [
        (e["number"], len(e["videos"]), len(e["subtitles"])) for e in video_only["episodes"]
    ] == [
        (1, 1, 0),
        (2, 1, 0),
    ]

    with_vocals = pair(str(videos), str(subs), vocals=str(vocals))
    assert [(e["number"], len(e["vocals"])) for e in with_vocals["episodes"]] == [
        (1, 1),
        (2, 0),
    ]


def test_separate_media_batch_skips_existing_and_supports_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from avoc import audio, pipeline

    videos = tmp_path / "s1"
    videos.mkdir()
    (videos / "Show S01E01.mkv").write_bytes(b"v1")
    (videos / "Show S01E02.mkv").write_bytes(b"v2")
    out_dir = tmp_path / "vocals"

    calls: list[str] = []
    monkeypatch.setattr(pipeline, "resolve_device", lambda _d: "cpu")
    monkeypatch.setattr(audio, "download_separation_model", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        audio,
        "audio_tracks",
        lambda _p: [SimpleNamespace(number=0, tag="jpn", title="", default=True)],
    )
    monkeypatch.setattr(audio, "extract_audio", lambda _src, dst, _track: dst.write_bytes(b"raw"))
    monkeypatch.setattr(
        audio, "audio_info", lambda _p: SimpleNamespace(sample_rate=48000, duration=10.0)
    )

    def fake_sep(
        _src: Path,
        sep_out: Path,
        _models: Path,
        _sr: int,
        model_filename: str = "",
        precision: str = "fp32",
    ) -> Path:
        assert model_filename == audio.SEPARATION_MODEL_CPU
        calls.append(precision)
        sep_out.mkdir(parents=True, exist_ok=True)
        out = sep_out / "source_(Vocals).flac"
        out.write_bytes(b"vocals")
        return out

    monkeypatch.setattr(audio, "separate_vocals", fake_sep)

    first = pipeline.separate_media(videos, out_dir, report=lambda _msg: None)
    assert len(first["separated"]) == 2
    assert first["skipped"] == []
    assert (out_dir / "Show S01E01.vocals.flac").is_file()
    assert (out_dir / "Show S01E02.vocals.flac").is_file()
    assert calls == ["fp32", "fp32"]

    second = pipeline.separate_media(videos, out_dir, report=lambda _msg: None)
    assert second["separated"] == []
    assert len(second["skipped"]) == 2
    assert len(calls) == 2

    third = pipeline.separate_media(videos, out_dir, overwrite=True, report=lambda _msg: None)
    assert len(third["separated"]) == 2
    assert len(calls) == 4
