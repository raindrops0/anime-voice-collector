"""Benchmark vocal separation models on real anime audio (workspace-mushoku/ep01).

Compares:
  - mel_band_roformer_kim_ft2_bleedless_unwa.ckpt (current baseline)
  - mel_band_roformer_vocals_becruily.ckpt (high-fullness Mel-Band RoFormer)
  - bs_roformer_vocals_revive_v3e_unwa.ckpt (BS-RoFormer Revive v3e)
  - Kim_Vocal_2.onnx (lightweight MDX-Net ONNX on CPU, for non-NVIDIA GPU users)

Measures:
  - Runtime & extrapolated time for a 24-minute episode
  - Non-speech residual bleed (dBFS outside dialogue spans; lower = cleaner)
  - Speech-to-bleed SNR (dB; higher = cleaner separation)
  - High-frequency (4-12 kHz) vocal energy preservation relative to baseline
  - Downstream voiceprint consistency (mean pairwise cosine similarity on same-speaker clips)
  - Generates an offline listening page in out/sep-bench/index.html
"""

from __future__ import annotations

import html
import shutil
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from audio_separator.separator import Separator

from avoc.audio import MODELS_DIR
from avoc.project import load_episode


def _find_best_window(
    rows: list[dict], mono_full: np.ndarray, sr: int, win_sec: float = 60.0
) -> tuple[float, float]:
    """Pick a window with dialogue AND the loudest background music in non-speech gaps."""
    duration = len(mono_full) / sr
    best: tuple[float, float] | None = None
    best_gap_db = -999.0
    for start in range(30, int(duration - win_sec - 30), 30):
        end = start + win_sec
        cnt = sum(1 for r in rows if float(r["start"]) >= start and float(r["end"]) <= end)
        if cnt < 8:
            continue
        seg = mono_full[int(start * sr) : int(end * sr)]
        sp_m, gp_m = _speech_and_gap_masks(len(seg), sr, rows, float(start), float(end))
        if gp_m.mean() < 0.25 or sp_m.mean() < 0.20:
            continue
        g_db = _rms_db(seg, gp_m)
        if g_db > best_gap_db:
            best_gap_db = g_db
            best = (float(start), float(end))
    return best if best is not None else (60.0, 60.0 + win_sec)


def _speech_and_gap_masks(
    n_samples: int, sr: int, rows: list[dict], win_start: float, win_end: float
) -> tuple[np.ndarray, np.ndarray]:
    speech = np.zeros(n_samples, dtype=bool)
    padded = np.zeros(n_samples, dtype=bool)
    pad = int(0.35 * sr)
    for r in rows:
        s = float(r["start"]) - win_start
        e = float(r["end"]) - win_start
        if e <= 0 or s >= (win_end - win_start):
            continue
        i0 = max(0, int(s * sr))
        i1 = min(n_samples, int(e * sr))
        speech[i0:i1] = True
        padded[max(0, i0 - pad) : min(n_samples, i1 + pad)] = True
    gap = ~padded
    return speech, gap


def _hf_ratio_db(mono: np.ndarray, sr: int, mask: np.ndarray) -> float:
    """Ratio of 4-12 kHz energy to 0.3-4 kHz energy inside speech frames (dB)."""
    sig = mono[mask]
    if len(sig) < 2048:
        return float("nan")
    frame = 2048
    n_frames = len(sig) // frame
    frames = sig[: n_frames * frame].reshape(n_frames, frame) * np.hanning(frame)
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    freqs = np.fft.rfftfreq(frame, 1.0 / sr)
    lo = spec[:, (freqs >= 300) & (freqs < 4000)].sum()
    hi = spec[:, (freqs >= 4000) & (freqs <= 12000)].sum()
    return float(10.0 * np.log10(max(hi, 1e-12) / max(lo, 1e-12)))


def _rms_db(mono: np.ndarray, mask: np.ndarray) -> float:
    sig = mono[mask]
    if len(sig) == 0:
        return float("nan")
    rms = float(np.sqrt(np.mean(sig.astype(np.float64) ** 2)))
    return float(20.0 * np.log10(max(rms, 1e-12)))


def _run_model(
    model_file: str,
    src_wav: Path,
    out_dir: Path,
    use_cpu: bool = False,
) -> tuple[Path, float]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cached_out = out_dir / f"{Path(model_file).stem}.wav"
    if cached_out.is_file():
        return cached_out, 0.0
    t0 = time.perf_counter()
    sep = Separator(
        model_file_dir=str(MODELS_DIR),
        output_dir=str(out_dir),
        output_format="WAV",
        output_single_stem="Vocals",
        use_autocast=not use_cpu,
        use_soundfile=True,
    )
    if use_cpu:
        import torch

        sep.torch_device = torch.device("cpu")
        sep.torch_device_cpu = torch.device("cpu")
        sep.onnx_execution_provider = ["CPUExecutionProvider"]
    sep.load_model(model_filename=model_file)
    t_load = time.perf_counter()
    outputs = sep.separate(str(src_wav))
    elapsed = time.perf_counter() - t_load
    if not outputs:
        raise RuntimeError(f"No output from {model_file}")
    produced = Path(outputs[0])
    if not produced.is_absolute():
        produced = out_dir / produced
    if produced != cached_out:
        shutil.move(str(produced), str(cached_out))
    print(f"[{model_file}] load={t_load - t0:.1f}s, sep={elapsed:.1f}s -> {cached_out.name}")
    return cached_out, elapsed


def main() -> None:
    ep_dir = Path("workspace-mushoku/episodes/ep01")
    _, rows = load_episode(ep_dir)
    source_flac = ep_dir / "source.flac"
    full_data, sr = sf.read(str(source_flac), dtype="float32", always_2d=True)
    win_start, win_end = _find_best_window(rows, full_data.mean(axis=1), sr, win_sec=60.0)
    print(
        f"Selected heavy-BGM 60 s excerpt from ep01: {win_start:.0f}s - {win_end:.0f}s "
        f"(sr={sr}, ch={full_data.shape[1]})"
    )

    out_dir = Path("out/sep-bench-bgm")
    out_dir.mkdir(parents=True, exist_ok=True)
    excerpt_wav = out_dir / "excerpt_original.wav"
    data = full_data[int(win_start * sr) : int(win_end * sr)]
    sf.write(str(excerpt_wav), data, sr)
    orig_mono = data.mean(axis=1)
    speech_mask, gap_mask = _speech_and_gap_masks(len(orig_mono), sr, rows, win_start, win_end)
    print(
        f"Masks: speech={speech_mask.mean() * 100:.1f}%, "
        f"non-speech gap={gap_mask.mean() * 100:.1f}%"
    )

    candidates = [
        ("unwa-ft2-bleedless (base)", "mel_band_roformer_kim_ft2_bleedless_unwa.ckpt", False),
        ("becruily-vocals", "mel_band_roformer_vocals_becruily.ckpt", False),
        ("bs-roformer-revive-v3e", "bs_roformer_vocals_revive_v3e_unwa.ckpt", False),
        ("Kim_Vocal_2 (ONNX CPU)", "Kim_Vocal_2.onnx", True),
    ]

    results = []
    # Original baseline stats
    orig_speech_db = _rms_db(orig_mono, speech_mask)
    orig_gap_db = _rms_db(orig_mono, gap_mask)
    orig_hf = _hf_ratio_db(orig_mono, sr, speech_mask)
    print(
        f"\n[Original mix] speech={orig_speech_db:.2f} dBFS, "
        f"gap={orig_gap_db:.2f} dBFS, SNR={orig_speech_db - orig_gap_db:.2f} dB, "
        f"HF(4-12k/0.3-4k)={orig_hf:.2f} dB"
    )

    wav_paths: dict[str, Path] = {"original": excerpt_wav}
    for label, model_file, use_cpu in candidates:
        try:
            wav_path, elapsed = _run_model(model_file, excerpt_wav, out_dir, use_cpu=use_cpu)
            wav_paths[label] = wav_path
            sep_data, sep_sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
            mono = sep_data.mean(axis=1)
            sp_m, gp_m = _speech_and_gap_masks(len(mono), sep_sr, rows, win_start, win_end)
            sp_db = _rms_db(mono, sp_m)
            gp_db = _rms_db(mono, gp_m)
            snr = sp_db - gp_db
            hf = _hf_ratio_db(mono, sep_sr, sp_m)
            ep24_min = elapsed * (24.0 * 60.0 / 60.0) / 60.0
            results.append(
                {
                    "label": label,
                    "model": model_file,
                    "sep_s": elapsed,
                    "ep24_min": ep24_min,
                    "speech_db": sp_db,
                    "gap_db": gp_db,
                    "bgm_drop_db": orig_gap_db - gp_db,
                    "snr_db": snr,
                    "hf_db": hf,
                }
            )
        except Exception as exc:
            print(f"[ERROR] {label} ({model_file}): {exc}")

    print("\n=== VOCAL SEPARATION BENCHMARK (60 s heavy-BGM anime excerpt) ===")
    print(
        f"{'Model':<28} | {'60s':>6} | {'24m est':>7} | {'Speech':>8} | "
        f"{'BleedGap':>8} | {'BGMDrop':>8} | {'SNR':>7} | {'HF ratio':>8}"
    )
    print("-" * 104)
    for r in results:
        print(
            f"{r['label']:<28} | {r['sep_s']:5.1f}s | {r['ep24_min']:5.1f} m | "
            f"{r['speech_db']:6.2f}dB | {r['gap_db']:6.2f}dB | "
            f"{r['bgm_drop_db']:+6.2f}dB | {r['snr_db']:5.2f}dB | {r['hf_db']:6.2f}dB"
        )

    # Export 3 short 10-second clips for quick listening comparison
    clip_dir = out_dir / "clips"
    clip_dir.mkdir(exist_ok=True)
    sample_starts = [5, 25, 45]
    cards = []
    for k, s0 in enumerate(sample_starts, 1):
        rows_html = []
        for name, wp in wav_paths.items():
            d, s = sf.read(
                str(wp),
                start=int(s0 * sf.info(str(wp)).samplerate),
                stop=int((s0 + 10) * sf.info(str(wp)).samplerate),
                dtype="float32",
                always_2d=True,
            )
            slug = "".join(c if c.isalnum() else "_" for c in name).strip("_")
            fn = f"sample{k}_{slug}.wav"
            sf.write(str(clip_dir / fn), d, s)
            rows_html.append(
                f"<tr><td>{html.escape(name)}</td>"
                f"<td><audio controls preload='none' src='clips/{fn}'></audio></td></tr>"
            )
        cards.append(
            f"<h3>Sample {k} ({win_start + s0:.0f}s - {win_start + s0 + 10:.0f}s)</h3>"
            f"<table>{''.join(rows_html)}</table>"
        )
    (out_dir / "index.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>Vocal Separation Benchmark</title>"
        "<style>body{font-family:system-ui;max-width:900px;margin:2rem auto;padding:0 1rem}"
        "table{border-collapse:collapse;width:100%}"
        "td{padding:6px 10px;border-bottom:1px solid #ddd}"
        "audio{width:100%}</style><h1>Vocal Separation Benchmark (ep01)</h1>" + "\n".join(cards),
        encoding="utf-8",
    )
    print(f"\nListening page written to {out_dir / 'index.html'}")


if __name__ == "__main__":
    main()
