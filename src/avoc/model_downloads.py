"""Resumable model downloads with configurable mirrors, retries, and SHA-256 verification.

Designed for large first-run model files (~500 MB–1 GB) over flaky networks:
- Writes to `<name>.part` and keeps partial progress across interruptions.
- Resumes via HTTP `Range: bytes=<offset>-` when the server supports `206 Partial Content`.
- Supports configurable mirrors (`AVOC_MODEL_MIRROR`, `HF_ENDPOINT`, `AVOC_GITHUB_MIRROR`) with
  automatic fallback to the direct origin URL.
- Verifies optional expected SHA-256 before atomically moving into place, and records checksums
  in `<models_dir>/checksums.json` for offline bundle integrity checks.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from avoc.language import say

CHECKSUMS_FILE = "checksums.json"
_CONTENT_RANGE_TOTAL = re.compile(r"bytes\s+(?:\d+-\d+|\*)/(\d+)")
_CONTENT_RANGE_START = re.compile(r"bytes\s+(\d+)-\d+/(?:\d+|\*)")
_CHUNK_SIZE = 1 << 16
_CHECKSUM_LOCK = threading.Lock()


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 of a file in streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(256 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_download_urls(url: str, mirror: str | None = None) -> list[str]:
    """Return ordered candidate URLs: configured mirror first (if any), then the direct URL."""
    candidates: list[str] = []
    chosen = (mirror or os.environ.get("AVOC_MODEL_MIRROR") or "").strip()

    def _apply_mirror(raw_url: str, base: str) -> str:
        clean = base.rstrip("/")
        if raw_url.startswith("https://huggingface.co/") and "huggingface.co" not in clean:
            # Host replacement style (e.g. https://hf-mirror.com) vs prefix proxy style.
            if base.endswith("/"):
                return f"{clean}/{raw_url}"
            return raw_url.replace("https://huggingface.co", clean, 1)
        return f"{clean}/{raw_url}"

    if chosen:
        if chosen.lower() != "direct":
            candidates.append(_apply_mirror(url, chosen))
    else:
        hf_endpoint = (os.environ.get("HF_ENDPOINT") or "").strip()
        gh_mirror = (os.environ.get("AVOC_GITHUB_MIRROR") or "").strip()
        if hf_endpoint and url.startswith("https://huggingface.co/"):
            candidates.append(url.replace("https://huggingface.co", hf_endpoint.rstrip("/"), 1))
        if gh_mirror and url.startswith("https://github.com/"):
            candidates.append(f"{gh_mirror.rstrip('/')}/{url}")

    candidates.append(url)
    return list(dict.fromkeys(candidates))


def _load_checksums(models_dir: Path) -> dict[str, dict[str, Any]]:
    path = models_dir / CHECKSUMS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_checksums(models_dir: Path, data: dict[str, dict[str, Any]]) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    path = models_dir / CHECKSUMS_FILE
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def record_checksum(target: Path, sha256: str | None = None) -> dict[str, Any]:
    """Record a downloaded model file's size and SHA-256 in `<dir>/checksums.json`."""
    digest = sha256 or sha256_file(target)
    entry = {"sha256": digest, "size": target.stat().st_size}
    with _CHECKSUM_LOCK:
        data = _load_checksums(target.parent)
        data[target.name] = entry
        _save_checksums(target.parent, data)
    return entry


def verify_model_cache(models_dir: Path) -> dict[str, Any]:
    """Verify every model file recorded in `<models_dir>/checksums.json` (size + SHA-256)."""
    manifest = _load_checksums(models_dir)
    ok: list[str] = []
    missing: list[str] = []
    corrupt: list[dict[str, Any]] = []

    for name, info in sorted(manifest.items()):
        path = models_dir / name
        if not path.is_file():
            missing.append(name)
            continue
        size = path.stat().st_size
        expected_size = info.get("size")
        if expected_size is not None and size != expected_size:
            corrupt.append({"file": name, "reason": f"size mismatch ({size} != {expected_size})"})
            continue
        actual_sha = sha256_file(path)
        expected_sha = str(info.get("sha256") or "").lower()
        if expected_sha and actual_sha.lower() != expected_sha:
            corrupt.append({"file": name, "reason": "sha256 mismatch"})
            continue
        ok.append(name)

    untracked = sorted(
        p.name
        for p in (models_dir.iterdir() if models_dir.is_dir() else ())
        if p.is_file()
        and p.name != CHECKSUMS_FILE
        and not p.name.endswith(".part")
        and p.name not in manifest
    )
    return {
        "directory": str(models_dir),
        "ok": ok,
        "missing": missing,
        "corrupt": corrupt,
        "untracked": untracked,
        "valid": not missing and not corrupt,
    }


def _parse_total_from_range(header: str | None) -> int:
    if not header:
        return 0
    m = _CONTENT_RANGE_TOTAL.search(header)
    return int(m.group(1)) if m else 0


def download_resumable(
    url: str,
    target: Path,
    *,
    report: Callable[[str], None] = lambda _: None,
    mirror: str | None = None,
    expected_sha256: str | None = None,
    max_retries: int = 3,
    timeout: int = 300,
    retry_delay: float = 1.0,
    session: Any = None,
) -> Path:
    """Download `url` into `target` with HTTP Range resume, mirror fallback, and SHA-256 check.

    Partial bytes are kept in `<target>.part` across network interruptions so the next attempt
    resumes from where it stopped instead of restarting from byte 0.
    """
    if target.is_file():
        return target

    import requests
    from tqdm import tqdm

    client = session or requests
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    urls = resolve_download_urls(url, mirror=mirror)
    last_error: Exception | None = None
    announced = False

    for candidate in urls:
        already_complete = False
        for attempt in range(1, max_retries + 1):
            existing = part.stat().st_size if part.is_file() else 0
            headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
            try:
                with client.get(candidate, headers=headers, stream=True, timeout=timeout) as resp:
                    status = resp.status_code
                    if status == 416:
                        total = _parse_total_from_range(resp.headers.get("content-range"))
                        if total > 0 and existing == total:
                            already_complete = True
                            break
                        # Stale oversized .part file: reset and retry from 0.
                        part.unlink(missing_ok=True)
                        continue
                    if status not in (200, 206):
                        raise RuntimeError(f"Failed to download {candidate}: HTTP {status}")

                    encoding = (resp.headers.get("content-encoding") or "").strip().lower()
                    content_len = 0
                    if encoding in ("", "identity"):
                        raw_len = (resp.headers.get("content-length") or "").strip()
                        if raw_len:
                            try:
                                content_len = max(0, int(raw_len))
                            except ValueError:
                                content_len = 0
                    content_range = resp.headers.get("content-range")
                    resuming = status == 206 and existing > 0
                    if resuming and content_range:
                        start_match = _CONTENT_RANGE_START.search(content_range)
                        if start_match:
                            range_start = int(start_match.group(1))
                            if range_start == 0:
                                resuming = False
                            elif range_start != existing:
                                raise RuntimeError(
                                    f"Unexpected Content-Range start {range_start} != {existing}"
                                )
                    if resuming:
                        total = _parse_total_from_range(content_range) or (
                            existing + content_len if content_len > 0 else 0
                        )
                        mode = "ab"
                        initial = existing
                    else:
                        total = content_len
                        mode = "wb"
                        initial = 0

                    if not announced and total >= 2**20:
                        announced = True
                        where = target.parent.resolve()
                        if resuming:
                            report(
                                say(
                                    f"继续下载模型 {target.name}"
                                    f"（已下载 {initial / 2**20:.0f}/{total / 2**20:.0f} MB），"
                                    f"存到 {where}",
                                    f"Resuming model download {target.name} "
                                    f"({initial / 2**20:.0f}/{total / 2**20:.0f} MB) to {where}",
                                )
                            )
                        else:
                            report(
                                say(
                                    f"第一次用：下载模型 {target.name}（{total / 2**20:.0f} MB），"
                                    f"存到 {where}，以后不用再下",
                                    f"First time: downloading model {target.name} "
                                    f"({total / 2**20:.0f} MB) to {where}; "
                                    "it is only downloaded once",
                                )
                            )

                    written = initial
                    with (
                        part.open(mode) as fh,
                        tqdm(
                            total=total,
                            initial=initial,
                            unit="B",
                            unit_scale=True,
                            unit_divisor=1024,
                            disable=total < 2**20,
                        ) as bar,
                    ):
                        for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            written += len(chunk)
                            bar.update(len(chunk))

                    if total > 0 and written != total:
                        raise RuntimeError(
                            f"Incomplete download of {target.name}: got {written} of {total} bytes"
                        )

                # Verify checksum before atomically publishing the final file.
                actual_sha = sha256_file(part)
                if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
                    part.unlink(missing_ok=True)
                    last_error = ValueError(
                        say(
                            f"模型校验失败：{target.name} SHA-256 不匹配，已删除损坏文件",
                            f"Checksum mismatch for {target.name}; deleted corrupt partial file",
                        )
                    )
                    break
                part.replace(target)
                record_checksum(target, actual_sha)
                return target
            except Exception as exc:
                last_error = exc
                if attempt < max_retries and retry_delay > 0:
                    time.sleep(retry_delay * attempt)

        # If 416 detected an already-complete .part file, finalize it here.
        if already_complete and part.is_file():
            actual_sha = sha256_file(part)
            if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
                part.unlink(missing_ok=True)
                last_error = ValueError(f"Checksum mismatch for {target.name}")
                continue
            part.replace(target)
            record_checksum(target, actual_sha)
            return target

    if isinstance(last_error, ValueError):
        raise last_error
    raise RuntimeError(str(last_error or f"Failed to download {url}"))
