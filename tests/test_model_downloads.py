"""Tests for resumable model downloads, mirror fallback, and offline SHA-256 cache verification."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from avoc.model_downloads import (
    download_resumable,
    record_checksum,
    resolve_download_urls,
    verify_model_cache,
)


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: bytes,
        headers: dict[str, str] | None = None,
        fail_after: int | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._fail_after = fail_after

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def iter_content(self, chunk_size: int = 65536) -> Any:
        step = min(chunk_size, 32)
        sent = 0
        for i in range(0, len(self._payload), step):
            chunk = self._payload[i : i + step]
            if self._fail_after is not None and sent >= self._fail_after:
                raise ConnectionError("connection reset mid-stream")
            sent += len(chunk)
            yield chunk


def test_resolve_download_urls_supports_mirrors_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AVOC_MODEL_MIRROR", raising=False)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    monkeypatch.delenv("AVOC_GITHUB_MIRROR", raising=False)

    hf_url = "https://huggingface.co/org/repo/resolve/main/model.ckpt"
    assert resolve_download_urls(hf_url) == [hf_url]
    assert resolve_download_urls(hf_url, mirror="https://hf-mirror.com") == [
        "https://hf-mirror.com/org/repo/resolve/main/model.ckpt",
        hf_url,
    ]
    gh_url = "https://github.com/org/repo/releases/download/v1/model.ckpt"
    monkeypatch.setenv("AVOC_GITHUB_MIRROR", "https://gh-proxy.com")
    assert resolve_download_urls(gh_url) == [f"https://gh-proxy.com/{gh_url}", gh_url]


def test_download_resumable_keeps_part_and_resumes_via_range(tmp_path: Path) -> None:
    payload = b"0123456789abcdef" * 8  # 128 bytes
    expected_sha = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "model.ckpt"
    seen_ranges: list[str | None] = []

    class _Session:
        def __init__(self) -> None:
            self.calls = 0

        def get(
            self, url: str, headers: dict[str, str], stream: bool, timeout: int
        ) -> _FakeResponse:
            self.calls += 1
            rng = headers.get("Range")
            seen_ranges.append(rng)
            if self.calls == 1:
                # Drop connection after 64 bytes on first attempt.
                return _FakeResponse(
                    200,
                    payload,
                    headers={"content-length": str(len(payload))},
                    fail_after=64,
                )
            assert rng == "bytes=64-"
            rem = payload[64:]
            return _FakeResponse(
                206,
                rem,
                headers={
                    "content-length": str(len(rem)),
                    "content-range": f"bytes 64-{len(payload) - 1}/{len(payload)}",
                },
            )

    out = download_resumable(
        "https://example.com/model.ckpt",
        target,
        expected_sha256=expected_sha,
        retry_delay=0.0,
        session=_Session(),
    )
    assert out == target
    assert target.read_bytes() == payload
    assert not (tmp_path / "model.ckpt.part").exists()
    assert seen_ranges == [None, "bytes=64-"]

    # Checksum was recorded and verifies cleanly.
    check = verify_model_cache(tmp_path)
    assert check["valid"] is True
    assert check["ok"] == ["model.ckpt"]


def test_download_resumable_falls_back_from_mirror_and_rejects_bad_sha(tmp_path: Path) -> None:
    payload = b"hello-model-weights"
    seen_urls: list[str] = []

    class _FallbackSession:
        def get(
            self, url: str, headers: dict[str, str], stream: bool, timeout: int
        ) -> _FakeResponse:
            seen_urls.append(url)
            if "mirror.invalid" in url:
                return _FakeResponse(503, b"unavailable")
            return _FakeResponse(200, payload, headers={"content-length": str(len(payload))})

    target = tmp_path / "m.bin"
    download_resumable(
        "https://huggingface.co/org/repo/resolve/main/m.bin",
        target,
        mirror="https://mirror.invalid",
        max_retries=1,
        retry_delay=0.0,
        session=_FallbackSession(),
    )
    assert seen_urls == [
        "https://mirror.invalid/org/repo/resolve/main/m.bin",
        "https://huggingface.co/org/repo/resolve/main/m.bin",
    ]
    assert target.read_bytes() == payload

    # Bad SHA-256 deletes corrupt .part file and raises ValueError.
    bad_target = tmp_path / "bad.bin"
    with pytest.raises(ValueError, match=r"Checksum mismatch|SHA-256"):
        download_resumable(
            "https://huggingface.co/org/repo/resolve/main/bad.bin",
            bad_target,
            expected_sha256="0" * 64,
            max_retries=1,
            retry_delay=0.0,
            session=_FallbackSession(),
        )
    assert not bad_target.exists()
    assert not (tmp_path / "bad.bin.part").exists()


def test_verify_model_cache_detects_missing_corrupt_and_untracked(tmp_path: Path) -> None:
    good = tmp_path / "good.onnx"
    good.write_bytes(b"good-data")
    record_checksum(good)

    corrupt = tmp_path / "corrupt.onnx"
    corrupt.write_bytes(b"orig-data")
    record_checksum(corrupt)
    corrupt.write_bytes(b"tampered!")

    missing = tmp_path / "missing.onnx"
    missing.write_bytes(b"gone-soon")
    record_checksum(missing)
    missing.unlink()

    extra = tmp_path / "untracked.onnx"
    extra.write_bytes(b"extra")

    res = verify_model_cache(tmp_path)
    assert res["valid"] is False
    assert res["ok"] == ["good.onnx"]
    assert res["missing"] == ["missing.onnx"]
    assert [c["file"] for c in res["corrupt"]] == ["corrupt.onnx"]
    assert res["untracked"] == ["untracked.onnx"]


def test_direct_mirror_ignores_env_and_corrupt_mirror_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    url = "https://huggingface.co/org/repo/resolve/main/m.bin"
    assert resolve_download_urls(url, mirror="direct") == [url]

    good_payload = b"valid-origin-weights"
    good_sha = hashlib.sha256(good_payload).hexdigest()
    seen: list[str] = []

    class _CorruptMirrorSession:
        def get(
            self, req_url: str, headers: dict[str, str], stream: bool, timeout: int
        ) -> _FakeResponse:
            seen.append(req_url)
            if "bad-mirror" in req_url:
                return _FakeResponse(200, b"corrupted-bytes", headers={"content-length": "15"})
            return _FakeResponse(
                200, good_payload, headers={"content-length": str(len(good_payload))}
            )

    target = tmp_path / "m.bin"
    out = download_resumable(
        url,
        target,
        mirror="https://bad-mirror.invalid",
        expected_sha256=good_sha,
        max_retries=1,
        retry_delay=0.0,
        session=_CorruptMirrorSession(),
    )
    assert out == target
    assert target.read_bytes() == good_payload
    assert len(seen) == 2
    assert "bad-mirror.invalid" in seen[0]
    assert seen[1] == url
