"""Vocal processing at the original sample rate, and a 16 kHz copy used only for analysis."""

from __future__ import annotations

import logging
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf

SEPARATION_MODEL = "mel_band_roformer_vocals_becruily.ckpt"
SEPARATION_MODEL_CPU = "Kim_Vocal_2.onnx"
MODELS_DIR = Path("models")
"""Where the voice separation model is kept: `models` in the folder avoc was started in."""
PRECISIONS = {"fp32": "float32", "fp16": "float16", "bf16": "bfloat16"}
ANALYSIS_SAMPLE_RATE = 16000
VAD_THRESHOLD = 0.3
VAD_MIN_SILENCE_MS = 300
VAD_SPEECH_PAD_MS = 120
VAD_END_BIAS = 0.08
"""Silero VAD's causal hysteresis extends detected ends ~80 ms farther past the voice than it
precedes onsets; trimming that tail keeps speech intervals centered for subtitle alignment."""


@dataclass(frozen=True)
class AudioInfo:
    """Basic parameters of one audio file."""

    sample_rate: int
    channels: int
    duration: float


def audio_info(path: Path) -> AudioInfo:
    """Read the sample rate, channel count and duration, without loading the audio into memory."""
    info = sf.info(str(path))
    return AudioInfo(
        sample_rate=int(info.samplerate),
        channels=int(info.channels),
        duration=float(info.frames) / float(info.samplerate),
    )


def _ffmpeg(args: list[str]) -> None:
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise RuntimeError("ffmpeg not found. Install it first and add it to PATH")
    proc = subprocess.run(
        [exe, "-v", "error", "-nostdin", "-y", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[:500]}")


@dataclass(frozen=True)
class AudioTrack:
    """One audio track of a video file."""

    number: int
    """Its place among the audio tracks, from 0, as ffmpeg's `0:a:N` counts them."""
    tag: str
    """Its language tag as written in the file, such as `jpn`. Empty when there is none."""
    default: bool
    """Whether the file marks it as the track to play by default."""
    title: str = ""


def audio_tracks(video: Path) -> list[AudioTrack]:
    """The audio tracks of a video, read with ffprobe. Empty if it cannot be read."""
    import json

    probe = shutil.which("ffprobe")
    if probe is None:
        raise RuntimeError("ffprobe not found. It is installed together with ffmpeg")
    proc = subprocess.run(
        [probe, "-v", "error", "-select_streams", "a", "-show_entries",
         "stream_tags=language,title:stream_disposition=default", "-of", "json", str(video)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )  # fmt: skip
    try:
        streams = json.loads(proc.stdout or "{}").get("streams", [])
    except ValueError:
        return []
    return [
        AudioTrack(
            number=k,
            tag=str(s.get("tags", {}).get("language", "")),
            default=bool(s.get("disposition", {}).get("default")),
            title=str(s.get("tags", {}).get("title", "")),
        )
        for k, s in enumerate(streams)
    ]


def can_read(path: Path) -> bool:
    """Whether ffprobe can open the file as audio or video at all."""
    probe = shutil.which("ffprobe")
    if probe is None:
        raise RuntimeError("ffprobe not found. It is installed together with ffmpeg")
    proc = subprocess.run([probe, "-v", "error", str(path)], capture_output=True, check=False)
    return proc.returncode == 0


def extract_audio(video: Path, dst: Path, track: int = 0) -> None:
    """Take one audio track (the first by default) out of the video and save it losslessly as
    FLAC. The sample rate and channels are not changed."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg(["-i", str(video), "-vn", "-map", f"0:a:{track}", "-c:a", "flac", str(dst)])


def download_separation_model(
    report: Callable[[str], None], models_dir: Path = MODELS_DIR, model: str = SEPARATION_MODEL
) -> None:
    """Download the voice separation model the first time, saying how big it is, with a progress
    bar on stderr (the add page shows it). audio-separator would download it by itself inside
    `separate_vocals`, but silently, and straight into the final file, so a download cut off
    halfway left a broken model behind. Here each file goes to a .part file first and is renamed
    when complete. Which files to fetch, and from where, is still audio-separator's choice."""
    if (models_dir / model).is_file():
        return
    import requests
    from audio_separator.separator import Separator
    from tqdm import tqdm

    from avoc.language import say

    class Reporting(Separator):
        def download_file_if_not_exists(
            self, url: str, output_path: str, verify_checksum: bool = False
        ) -> None:
            del verify_checksum
            target = Path(output_path)
            if target.is_file():
                return
            with requests.get(url, stream=True, timeout=300) as response:
                if response.status_code != 200:
                    # audio-separator tries the next place on this error.
                    raise RuntimeError(f"Failed to download {url}: {response.status_code}")
                encoding = (response.headers.get("content-encoding") or "").strip().lower()
                # Content-Length counts compressed bytes when Content-Encoding is set,
                # while iter_content yields decompressed bytes.
                size = (
                    int(response.headers.get("content-length", 0))
                    if encoding in ("", "identity")
                    else 0
                )
                if size >= 2**20:
                    where = target.parent.resolve()
                    report(
                        say(
                            f"第一次用：下载人声分离模型 {target.name}（{size / 2**20:.0f} MB），"
                            f"存到 {where}，以后不用再下",
                            f"First time: downloading the voice separation model {target.name} "
                            f"({size / 2**20:.0f} MB) to {where}; it is only downloaded once",
                        )
                    )
                part = target.with_name(target.name + ".part")
                written = 0
                try:
                    with (
                        part.open("wb") as file,
                        tqdm(
                            total=size,
                            unit="B",
                            unit_scale=True,
                            unit_divisor=1024,
                            disable=size < 2**20,
                        ) as bar,
                    ):
                        for chunk in response.iter_content(chunk_size=1 << 16):
                            file.write(chunk)
                            written += len(chunk)
                            bar.update(len(chunk))
                    if size > 0 and written != size:
                        raise RuntimeError(
                            f"Incomplete download of {target.name}: got {written} of {size} bytes"
                        )
                    part.replace(target)
                except BaseException:
                    part.unlink(missing_ok=True)
                    raise

    models_dir.mkdir(parents=True, exist_ok=True)
    Reporting(log_level=logging.WARNING, model_file_dir=str(models_dir)).download_model_files(model)


def separate_vocals(
    src: Path,
    out_dir: Path,
    models_dir: Path,
    sample_rate: int,
    model_filename: str = SEPARATION_MODEL,
    keep_instrumental: bool = False,
    precision: str = "fp16",
) -> Path:
    """Voice separation. sample_rate must be the source file's sample rate, otherwise the library
    resamples to 44100 by default.

    precision is fp32, fp16 or bf16. The default is fp16. For the measurements behind this choice,
    see docs/TOOLS.md. Low precision is much faster, but its output differs slightly from full
    precision. When audio-separator calls autocast without a dtype, it uses torch's global default
    (fp16 on CUDA), so the only way to get bf16 is to change that default.
    """
    import torch
    from audio_separator.separator import Separator

    if precision not in PRECISIONS:
        raise ValueError(f"precision must be one of {', '.join(PRECISIONS)}, got {precision}")

    out_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)

    if precision != "fp32":
        torch.set_autocast_dtype("cuda", getattr(torch, PRECISIONS[precision]))

    separator = Separator(
        log_level=logging.WARNING,
        model_file_dir=str(models_dir),
        output_dir=str(out_dir),
        output_format="FLAC",
        sample_rate=sample_rate,
        output_single_stem=None if keep_instrumental else "Vocals",
        use_autocast=precision != "fp32",
    )
    separator.load_model(model_filename=model_filename)
    produced = [Path(str(name)) for name in separator.separate(str(src))]
    paths = [p if p.is_absolute() else out_dir / p for p in produced]

    vocals = [p for p in paths if "vocals" in p.name.lower()]
    if not vocals:
        raise RuntimeError(
            f"Voice separation produced no vocals track. Only got: {[p.name for p in paths]}"
        )
    return vocals[0]


def make_analysis_copy(src: Path, dst: Path) -> None:
    """Make a 16 kHz mono copy. It is only fed to speaker segmentation and is never used to export
    the final output."""
    _ffmpeg(
        [
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(ANALYSIS_SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(dst),
        ]
    )


def detect_speech(wav: Path) -> list[tuple[float, float]]:
    """Find speech intervals in a 16 kHz mono WAV file using Silero VAD.

    Runs on CPU with no Hugging Face token or gated-model login required. Returns `(start, end)`
    tuples in seconds.
    """
    import torch
    from silero_vad import get_speech_timestamps, load_silero_vad

    samples, sample_rate = sf.read(str(wav), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    model = load_silero_vad()
    timestamps = get_speech_timestamps(
        torch.from_numpy(samples),
        model,
        sampling_rate=int(sample_rate),
        threshold=VAD_THRESHOLD,
        min_silence_duration_ms=VAD_MIN_SILENCE_MS,
        speech_pad_ms=VAD_SPEECH_PAD_MS,
        return_seconds=True,
    )
    return [
        (float(s["start"]), max(float(s["start"]) + 0.05, float(s["end"]) - VAD_END_BIAS))
        for s in timestamps
    ]
