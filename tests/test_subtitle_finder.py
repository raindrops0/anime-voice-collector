"""Tests for local and online subtitle discovery, title normalization and API routes."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from avoc import subtitle_finder as sf
from avoc.app.server import _demo_off, create_app
from avoc.service import WorkspaceService


def test_parse_video_clues_fansub_and_bilingual() -> None:
    clues = sf.parse_video_clues(
        r"D:\Downloads\[VCB-Studio] Gochuumon wa Usagi desu ka [03][Ma10p_1080p][x265_flac].mkv"
    )
    assert clues.primary_query == "Gochuumon wa Usagi desu ka"
    assert clues.episode == 3
    assert clues.season is None

    bilingual = sf.parse_video_clues(
        r"D:\Anime\[ANi] 葬送的芙莉莲 ／ Sousou no Frieren - 05 [1080P].mp4"
    )
    assert bilingual.queries[:2] == ["葬送的芙莉莲", "Sousou no Frieren"]
    assert bilingual.episode == 5


def test_parse_video_clues_falls_back_to_parent_folder() -> None:
    clues = sf.parse_video_clues(r"D:\Anime\请问您今天要来点兔子吗\Season 2\01.mkv")
    assert clues.primary_query == "请问您今天要来点兔子吗"
    assert clues.season == 2
    assert clues.episode == 1


def test_split_or_queries_handles_separators_and_deduplicates() -> None:
    assert sf.split_or_queries("葬送的芙莉莲 / Sousou no Frieren | 葬送的芙莉莲") == [
        "葬送的芙莉莲",
        "Sousou no Frieren",
    ]
    assert sf.split_or_queries("点兔 OR Gochuumon wa Usagi") == ["点兔", "Gochuumon wa Usagi"]
    assert sf.split_or_queries("葬送的芙莉莲 Sousou no Frieren") == [
        "葬送的芙莉莲",
        "Sousou no Frieren",
    ]


def test_sibling_subtitles_matches_stem_and_episode(tmp_path: Path) -> None:
    video = tmp_path / "Show - 03 [1080p].mkv"
    video.write_bytes(b"")
    exact = tmp_path / "Show - 03 [1080p].ja.ass"
    exact.write_text("", encoding="utf-8")
    same_ep = tmp_path / "[SubGroup] Show [03].chs.srt"
    same_ep.write_text("", encoding="utf-8")
    other_ep = tmp_path / "Show - 04.ja.ass"
    other_ep.write_text("", encoding="utf-8")

    found = sf.sibling_subtitles(video)
    assert [f["name"] for f in found] == [exact.name, same_ep.name]
    assert found[0]["language"] == "ja"
    assert found[0]["exact"] is True
    assert found[1]["language"] == "zh"
    assert found[1]["exact"] is False


def test_search_works_merges_bangumi_and_anilist(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_http_json(
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> Any:
        if "api.bgm.tv" in url:
            return {
                "data": [
                    {
                        "id": 400602,
                        "name": "葬送のフリーレン",
                        "name_cn": "葬送的芙莉莲",
                        "date": "2023-09-29",
                        "eps": 28,
                        "type": 2,
                    }
                ]
            }
        if "graphql.anilist.co" in url:
            return {
                "data": {
                    "Page": {
                        "media": [
                            {
                                "id": 154587,
                                "title": {
                                    "native": "葬送のフリーレン",
                                    "romaji": "Sousou no Frieren",
                                    "english": "Frieren: Beyond Journey's End",
                                },
                                "synonyms": [],
                                "seasonYear": 2023,
                                "episodes": 28,
                            }
                        ]
                    }
                }
            }
        return {}

    monkeypatch.setattr(sf, "_http_json", fake_http_json)
    works = sf.search_works("葬送的芙莉莲")
    assert len(works) == 1
    work = works[0]
    assert work["title"] == "葬送的芙莉莲"
    assert work["native"] == "葬送のフリーレン"
    assert work["romaji"] == "Sousou no Frieren"
    assert work["anilist_id"] == 154587
    assert work["bangumi_id"] == 400602


def test_search_works_keeps_seasons_with_punctuation_distinct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_http_json(
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> Any:
        if "api.bgm.tv" in url:
            return {
                "data": [
                    {
                        "id": 88287,
                        "name": "ご注文はうさぎですか？",
                        "name_cn": "请问您今天要来点兔子吗？",
                        "date": "2014-04-10",
                        "eps": 12,
                        "type": 2,
                    },
                    {
                        "id": 123568,
                        "name": "ご注文はうさぎですか？？",
                        "name_cn": "请问您今天要来点兔子吗？？",
                        "date": "2015-10-10",
                        "eps": 12,
                        "type": 2,
                    },
                ]
            }
        if "graphql.anilist.co" in url:
            return {
                "data": {
                    "Page": {
                        "media": [
                            {
                                "id": 20517,
                                "title": {
                                    "native": "ご注文はうさぎですか？",
                                    "romaji": "Gochuumon wa Usagi desu ka?",
                                    "english": "Is the Order a Rabbit?",
                                },
                                "synonyms": [],
                                "seasonYear": 2014,
                                "episodes": 12,
                            },
                            {
                                "id": 21034,
                                "title": {
                                    "native": "ご注文はうさぎですか？？",
                                    "romaji": "Gochuumon wa Usagi desu ka??",
                                    "english": "Is the Order a Rabbit?? Season 2",
                                },
                                "synonyms": [],
                                "seasonYear": 2015,
                                "episodes": 12,
                            },
                        ]
                    }
                }
            }
        return {}

    monkeypatch.setattr(sf, "_http_json", fake_http_json)
    works = sf.search_works("请问您今天要来点兔子吗？？")
    assert len(works) == 2
    assert works[0]["anilist_id"] == 21034
    assert works[0]["year"] == 2015
    assert works[1]["anilist_id"] == 20517
    assert works[1]["year"] == 2014


def test_search_online_subtitles_jimaku_and_links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sf, "read_keys", lambda: {"jimaku": "test-key"})
    monkeypatch.setattr(sf, "_load_kitsunekko_index", lambda: [])

    def fake_http_json(
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> Any:
        if "entries/search?anilist_id=154587" in url:
            return [{"id": 99, "name": "葬送のフリーレン"}]
        if "entries/99/files" in url:
            return {
                "files": [
                    {
                        "filename": "Frieren - 05.ja.ass",
                        "url": "https://jimaku.cc/files/1/download",
                        "size": 12345,
                    }
                ]
            }
        return []

    monkeypatch.setattr(sf, "_http_json", fake_http_json)
    res = sf.search_online_subtitles(
        work={
            "key": "anilist:154587",
            "title": "葬送的芙莉莲",
            "native": "葬送のフリーレン",
            "romaji": "Sousou no Frieren",
            "anilist_id": 154587,
        },
        queries=["葬送的芙莉莲"],
        episode=5,
        role="main",
    )
    assert len(res["items"]) == 1
    assert res["items"][0]["name"] == "Frieren - 05.ja.ass"
    assert res["items"][0]["source"] == "jimaku"
    assert any(link["url"] == "https://jimaku.cc/entry/99" for link in res["links"])
    assert any("a4k.net" in link["url"] for link in res["links"])
    assert any("opensubtitles.com" in link["url"] for link in res["links"])
    assert any("zimuku.org" in link["url"] for link in res["links"])


def test_search_kitsunekko_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sf,
        "_load_kitsunekko_index",
        lambda: [
            (
                "Sousou no Frieren",
                "/dirlist.php?dir=subtitles%2Fjapanese%2FSousou+no+Frieren%2F",
            )
        ],
    )
    html_body = (
        b'<a href="subtitles/japanese/Sousou no Frieren/Frieren - 01.srt">Frieren - 01.srt</a>'
        b'<a href="subtitles/japanese/Sousou no Frieren/Frieren - 05.srt">Frieren - 05.srt</a>'
    )

    class FakeResp:
        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return html_body

    monkeypatch.setattr(sf.urllib.request, "urlopen", lambda req, timeout=8: FakeResp())
    items, dir_url = sf._search_kitsunekko(queries=["Sousou no Frieren"], episode=5)
    assert dir_url == (
        "https://kitsunekko.net/dirlist.php?dir=subtitles%2Fjapanese%2FSousou+no+Frieren%2F"
    )
    assert len(items) == 1
    assert items[0].source == "kitsunekko"
    assert items[0].name == "Frieren - 05.srt"
    assert items[0].url == (
        "https://kitsunekko.net/subtitles/japanese/Sousou%20no%20Frieren/Frieren%20-%2005.srt"
    )


def test_download_subtitle_rejects_untrusted_host_and_unpacks_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError):
        sf.download_subtitle(
            url="https://example.com/evil.srt",
            name="evil.srt",
            dest_dir=tmp_path,
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Show - 01.ja.srt", "1\n00:00:01,000 --> 00:00:02,000\nhello\n")
        zf.writestr("Show - 03.ja.srt", "1\n00:00:01,000 --> 00:00:02,000\ntarget\n")
    zip_bytes = buf.getvalue()

    class FakeResp:
        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _n: int = -1) -> bytes:
            return zip_bytes

    monkeypatch.setattr(sf.urllib.request, "urlopen", lambda req, timeout=20: FakeResp())
    saved = sf.download_subtitle(
        url="https://jimaku.cc/files/10/download",
        name="Show.zip",
        dest_dir=tmp_path,
        episode=3,
    )
    assert saved.name == "Show - 03.ja.srt"
    assert "target" in saved.read_text(encoding="utf-8")


def test_resolve_jimaku_entry_url_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    sample_index = [
        {
            "name": "Gochuumon wa Usagi desu ka?",
            "japanese_name": "ご注文はうさぎですか？",
            "english_name": "Is the Order a Rabbit?",
            "anilist_id": 20517,
            "href": "/entry/1156",
        },
        {
            "name": "Gochuumon wa Usagi desu ka??",
            "japanese_name": "ご注文はうさぎですか？？",
            "english_name": "Is the Order a Rabbit?? Season 2",
            "anilist_id": 21034,
            "href": "/entry/1248",
        },
    ]
    monkeypatch.setattr(sf, "_load_jimaku_public_index", lambda kind="anime": sample_index)
    assert (
        sf._resolve_jimaku_entry_url(anilist_id=21034, queries=["ご注文はうさぎですか"])
        == "https://jimaku.cc/entry/1248"
    )
    assert (
        sf._resolve_jimaku_entry_url(anilist_id=None, queries=["ご注文はうさぎですか？"])
        == "https://jimaku.cc/entry/1156"
    )


def test_server_subtitle_routes_and_demo_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _demo_off("POST", "/api/subtitles/local")
    assert _demo_off("POST", "/api/subtitles/download")

    monkeypatch.setattr(sf, "_config_path", lambda: tmp_path / "keys.json")
    monkeypatch.setattr(sf, "_load_jimaku_public_index", lambda kind="anime": [])
    monkeypatch.setattr(sf, "_load_kitsunekko_index", lambda: [])
    monkeypatch.delenv("JIMAKU_API_KEY", raising=False)
    monkeypatch.delenv("ASSRT_TOKEN", raising=False)

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    state = WorkspaceService(ws_dir, models=(), device="cpu", background=False)
    client = TestClient(create_app(state))

    r = client.post("/api/subtitles/local", json={"path": r"D:\Anime\Show - 02.mkv"})
    assert r.status_code == 200
    body = r.json()
    assert body["clues"]["primary_query"] == "Show"
    assert body["clues"]["episode"] == 2
    assert body["keys"] == {"jimaku": False, "assrt": False}

    r_keys = client.post("/api/subtitles/keys", json={"jimaku": "secret-key"})
    assert r_keys.status_code == 200
    assert r_keys.json()["keys"] == {"jimaku": True, "assrt": False}

    r_clear = client.post("/api/subtitles/keys", json={"jimaku": ""})
    assert r_clear.status_code == 200
    assert r_clear.json()["keys"] == {"jimaku": False, "assrt": False}

    work = {
        "key": "anilist:154587",
        "title": "葬送的芙莉莲",
        "native": "葬送のフリーレン",
        "romaji": "Sousou no Frieren",
        "anilist_id": 154587,
    }
    r_search = client.post(
        "/api/subtitles/search",
        json={"work": work, "queries": ["葬送的芙莉莲"], "episode": 5, "remember": True},
    )
    assert r_search.status_code == 200
    assert len(r_search.json()["links"]) >= 3

    r_again = client.post("/api/subtitles/local", json={"path": ""})
    assert r_again.status_code == 200
    assert r_again.json()["remembered_work"]["key"] == "anilist:154587"


def test_guess_language_from_name_avoids_title_false_positives() -> None:
    assert sf._guess_language_from_name("日常 - 01.chs.ass") == "zh"
    assert sf._guess_language_from_name("日常 - 01.ass") == ""
    assert sf._guess_language_from_name("中二病でも恋がしたい 01.srt") == ""
    assert sf._guess_language_from_name("[简日] 日常 - 01.ass") == "ja+zh"
    assert sf._guess_language_from_name("Show.[日].ass") == "ja"
    assert sf._guess_language_from_name("Show.中日双语.ass") == "ja+zh"


def test_kitsunekko_does_not_double_encode_href(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sf,
        "_load_kitsunekko_index",
        lambda: [
            (
                "Spice & Wolf",
                "/dirlist.php?dir=subtitles%2Fjapanese%2FSpice+%26+Wolf%2F",
            )
        ],
    )
    html_body = (
        b'<a href="subtitles/japanese/Spice%20%26%20Wolf/Spice%20%26amp%3B%20Wolf%2001.srt">'
        b"Spice &amp; Wolf 01.srt</a>"
        b'<a href="subtitles/japanese/Spice%20&amp;%20Wolf/Ep%2002.srt">'
        b"Ep 02.srt</a>"
    )

    class FakeResp:
        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return html_body

    monkeypatch.setattr(sf.urllib.request, "urlopen", lambda req, timeout=8: FakeResp())
    items, _ = sf._search_kitsunekko(queries=["Spice & Wolf"], episode=2)
    assert len(items) == 1
    assert (
        items[0].url == "https://kitsunekko.net/subtitles/japanese/Spice%20%26%20Wolf/Ep%2002.srt"
    )
    assert "%2520" not in items[0].url


def test_zip_skips_macosx_and_handles_corrupt_and_name_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("__MACOSX/._01.ass", b"\x00\x05\x16\x07junk")
        zf.writestr("01.ass", "real-subtitle-1")
    name, data = sf._pick_from_zip(buf.getvalue(), episode=1)
    assert name == "01.ass"
    assert data == b"real-subtitle-1"

    with pytest.raises(ValueError):
        sf._pick_from_zip(b"not-a-zip", episode=1)
    with pytest.raises(ValueError):
        sf._decompress_gzip(b"not-a-gzip")

    class FakeResp:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _n: int = -1) -> bytes:
            return self.payload

    monkeypatch.setattr(
        sf.urllib.request, "urlopen", lambda req, timeout=20: FakeResp(b"first-version")
    )
    first = sf.download_subtitle(
        url="https://jimaku.cc/files/1/download", name="01.ass", dest_dir=tmp_path
    )
    same = sf.download_subtitle(
        url="https://jimaku.cc/files/1/download", name="01.ass", dest_dir=tmp_path
    )
    assert same == first

    monkeypatch.setattr(
        sf.urllib.request, "urlopen", lambda req, timeout=20: FakeResp(b"second-version")
    )
    second = sf.download_subtitle(
        url="https://jimaku.cc/files/2/download", name="01.ass", dest_dir=tmp_path
    )
    assert second != first
    assert second.name == "01-2.ass"
    assert first.read_bytes() == b"first-version"
    assert second.read_bytes() == b"second-version"


def test_safe_redirect_handler_blocks_internal_and_strips_auth() -> None:
    handler = sf._SafeRedirectHandler()
    req = sf.urllib.request.Request(
        "https://jimaku.cc/files/1/download",
        headers={"Authorization": "secret-key", "User-Agent": "test"},
    )
    with pytest.raises(sf.urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:8000/secret")
    with pytest.raises(sf.urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://localhost/secret")

    cdn_req = handler.redirect_request(
        req, None, 302, "Found", {}, "https://cdn.example.com/file.ass"
    )
    assert cdn_req is not None
    assert cdn_req.get_header("Authorization") is None

    same_host_req = handler.redirect_request(
        req, None, 302, "Found", {}, "https://files.jimaku.cc/file.ass"
    )
    assert same_host_req is not None
    assert same_host_req.get_header("Authorization") == "secret-key"


def test_extract_season_supports_chinese_numerals() -> None:
    clues = sf.parse_video_clues(r"D:\Anime\请问您今天要来点兔子吗\第二季\01.mkv")
    assert clues.season == 2
    assert clues.episode == 1


def test_folder_subtitles_discovers_clues_folders_and_tracks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show_dir = tmp_path / "mushoku" / "s1"
    show_dir.mkdir(parents=True)
    (show_dir / "[VCB-Studio] Mushoku Tensei [01][1080p].mkv").write_bytes(b"")
    (show_dir / "[VCB-Studio] Mushoku Tensei [02][1080p].mkv").write_bytes(b"")
    (show_dir / "Mushoku Tensei - 01.ja.ass").write_text("", encoding="utf-8")
    subs_dir = show_dir / "subs_zh"
    subs_dir.mkdir()
    (subs_dir / "Mushoku Tensei - 01.chs.ass").write_text("", encoding="utf-8")
    (subs_dir / "Mushoku Tensei - 02.chs.ass").write_text("", encoding="utf-8")

    monkeypatch.setattr(
        sf,
        "embedded_subtitle_tracks",
        lambda _p: [
            {
                "number": 0,
                "codec": "ass",
                "tag": "jpn",
                "language": "ja",
                "title": "JP",
                "default": True,
                "extractable": True,
            }
        ],
    )
    info = sf.folder_subtitles(show_dir)
    assert info["clues"].primary_query == "Mushoku Tensei"
    assert info["clues"].season == 1
    assert info["clues"].episode is None
    assert info["video_count"] == 2
    assert len(info["embedded"]) == 1
    assert len(info["folders"]) == 2
    assert info["folders"][0]["same_as_videos"] is True
    assert info["folders"][0]["count"] == 1
    assert info["folders"][0]["languages"] == ["ja"]
    assert info["folders"][1]["same_as_videos"] is False
    assert info["folders"][1]["name"] == "subs_zh"
    assert info["folders"][1]["count"] == 2
    assert info["folders"][1]["languages"] == ["zh"]


def test_extract_embedded_subtitles_batch_extracts_and_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    videos = tmp_path / "season1"
    videos.mkdir()
    v1 = videos / "ep01.mkv"
    v2 = videos / "ep02.mkv"
    v1.write_bytes(b"")
    v2.write_bytes(b"")

    def fake_extract(video: Path, track: int, dest_dir: Path) -> Path:
        if video == v2:
            raise ValueError("no track")
        out = dest_dir / f"{video.stem}.track{track + 1}.ass"
        out.write_text("ok", encoding="utf-8")
        return out

    monkeypatch.setattr(sf, "extract_embedded_subtitle", fake_extract)
    res = sf.extract_embedded_subtitles_batch(videos, 0, tmp_path / "subtitles")
    assert res["extracted"] == 1
    assert res["skipped"] == 1
    out_dir = Path(res["folder"])
    assert out_dir.is_dir()
    assert (out_dir / "ep01.track1.ass").is_file()


def test_download_subtitles_batch_unpacks_zip_and_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("__MACOSX/._01.ass", b"junk")
        zf.writestr("Show - 01.ja.ass", "ep1")
        zf.writestr("Show - 02.ja.ass", "ep2")
    zip_bytes = buf.getvalue()

    payloads = {
        "https://jimaku.cc/files/pack.zip": zip_bytes,
        "https://jimaku.cc/files/01.ass": b"line-1",
        "https://jimaku.cc/files/02.ass": b"line-2",
    }

    class FakeResp:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _n: int = -1) -> bytes:
            return self.data

    monkeypatch.setattr(
        sf.urllib.request,
        "urlopen",
        lambda req, timeout=20: FakeResp(payloads[req.full_url]),
    )

    pack_res = sf.download_subtitles_batch(
        items=[{"url": "https://jimaku.cc/files/pack.zip", "name": "Show-Pack.zip"}],
        dest_dir=tmp_path / "subs",
        folder_name="Show-Pack",
    )
    assert pack_res["files"] == 2
    assert pack_res["failed"] == 0
    pack_dir = Path(pack_res["folder"])
    assert sorted(p.name for p in pack_dir.iterdir()) == ["Show - 01.ja.ass", "Show - 02.ja.ass"]

    group_res = sf.download_subtitles_batch(
        items=[
            {"url": "https://jimaku.cc/files/01.ass", "name": "Show - 01.ass"},
            {"url": "https://jimaku.cc/files/02.ass", "name": "Show - 02.ass"},
        ],
        dest_dir=tmp_path / "subs",
        folder_name="Show-Pack",
    )
    assert group_res["files"] == 2
    assert group_res["failed"] == 0
    # Second download with the same folder_name gets a fresh subfolder so files never mix.
    group_dir = Path(group_res["folder"])
    assert group_dir != pack_dir
    assert group_dir.name == "Show-Pack-2"
    assert sorted(p.name for p in group_dir.iterdir()) == ["Show - 01.ass", "Show - 02.ass"]


def test_server_batch_subtitle_routes_and_demo_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _demo_off("POST", "/api/subtitles/extract-batch")
    assert _demo_off("POST", "/api/subtitles/download-batch")

    monkeypatch.setattr(sf, "_config_path", lambda: tmp_path / "keys.json")
    monkeypatch.delenv("JIMAKU_API_KEY", raising=False)
    monkeypatch.delenv("ASSRT_TOKEN", raising=False)
    monkeypatch.setattr(sf, "embedded_subtitle_tracks", lambda _p: [])

    video_dir = tmp_path / "Frieren"
    video_dir.mkdir()
    (video_dir / "Frieren - 01.mkv").write_bytes(b"")
    (video_dir / "Frieren - 01.ja.ass").write_text("", encoding="utf-8")

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    state = WorkspaceService(ws_dir, models=(), device="cpu", background=False)
    client = TestClient(create_app(state))

    r_local = client.post("/api/subtitles/local", json={"path": str(video_dir)})
    assert r_local.status_code == 200
    body = r_local.json()
    assert body["clues"]["primary_query"] == "Frieren"
    assert body["clues"]["episode"] is None
    assert body["video_count"] == 1
    assert len(body["folders"]) == 1
    assert body["folders"][0]["same_as_videos"] is True

    class FakeResp:
        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _n: int = -1) -> bytes:
            return b"sub-body"

    monkeypatch.setattr(sf.urllib.request, "urlopen", lambda req, timeout=20: FakeResp())
    r_dl = client.post(
        "/api/subtitles/download-batch",
        json={
            "items": [{"url": "https://jimaku.cc/files/01.ass", "name": "Frieren - 01.ass"}],
            "folder_name": "Frieren",
        },
    )
    assert r_dl.status_code == 200
    assert r_dl.json()["files"] == 1
    assert Path(r_dl.json()["folder"]).is_dir()
