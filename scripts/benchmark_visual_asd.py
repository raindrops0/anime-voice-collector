"""Benchmark true Visual Active Speaker Detection (anime face + mouth motion) on ep06.

Pipeline:
  1. Single-pass 4 fps ffmpeg decode of 360p H.264 preview video (app_media/episode/video.mp4),
     keeping only frames inside labeled clips.
  2. Nano YOLOv8 anime face detection (deepghs/imgutils-models face_detect_v1_best_n.onnx).
  3. Per-clip IoU face tracking + net mouth-region motion (mouth diff minus upper-face diff).
  4. Expanded head+hair 3-zone color descriptor (hair, eyes, chin) for the active face.
  5. Evaluate coverage, runtime, pairwise AUC, and same-scene precision vs ground truth.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from sklearn.metrics import roc_auc_score

from avoc.labels import IGNORED, OTHER, LabelStore
from avoc.workspace import DEFAULT_MODELS, GROUPING_MODEL, load_workspace

W, H = 640, 384
FPS = 4.0


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float = 0.45) -> list[int]:
    if len(scores) == 0:
        return []
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while len(order) > 0:
        i = int(order[0])
        keep.append(i)
        if len(order) == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        area_i = max(0.0, (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1]))
        area_r = np.maximum(
            0.0, (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        )
        iou = inter / np.maximum(area_i + area_r - inter, 1e-6)
        order = rest[iou < iou_thr]
    return keep


def _detect_faces_batch(
    sess: ort.InferenceSession, frames: np.ndarray, conf_thr: float = 0.45
) -> list[np.ndarray]:
    """frames: (B, H, W, 3) uint8 -> list of (K, 5) arrays [x1, y1, x2, y2, score]."""
    inp = frames.transpose(0, 3, 1, 2).astype(np.float32) / 255.0
    out = sess.run(None, {"images": inp})[0]  # (B, 5, N)
    results: list[np.ndarray] = []
    for b in range(out.shape[0]):
        pred = out[b].T  # (N, 5): cx, cy, w, h, conf
        scores = pred[:, 4]
        m = scores >= conf_thr
        if not np.any(m):
            results.append(np.zeros((0, 5), dtype=np.float32))
            continue
        p = pred[m]
        cx, cy, bw, bh, sc = p[:, 0], p[:, 1], p[:, 2], p[:, 3], p[:, 4]
        x1 = np.clip(cx - bw / 2, 0, W - 1)
        y1 = np.clip(cy - bh / 2, 0, H - 1)
        x2 = np.clip(cx + bw / 2, 1, W)
        y2 = np.clip(cy + bh / 2, 1, H)
        boxes = np.stack([x1, y1, x2, y2], axis=1)
        keep = _nms(boxes, sc)
        dets = np.concatenate([boxes[keep], sc[keep, None]], axis=1).astype(np.float32)
        results.append(dets)
    return results


def _box_iou(a: np.ndarray, b: np.ndarray) -> float:
    xx1, yy1 = max(a[0], b[0]), max(a[1], b[1])
    xx2, yy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, xx2 - xx1) * max(0.0, yy2 - yy1)
    aa = max(0.0, (a[2] - a[0]) * (a[3] - a[1]))
    ab = max(0.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(aa + ab - inter, 1e-6)


def _crop_resize(img: np.ndarray, box: np.ndarray, size: int = 24) -> np.ndarray:
    x1, y1, x2, y2 = [round(v) for v in box[:4]]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(W, max(x1 + 2, x2)), min(H, max(y1 + 2, y2))
    crop = img[y1:y2, x1:x2]
    ys = np.linspace(0, crop.shape[0] - 1, size).astype(int)
    xs = np.linspace(0, crop.shape[1] - 1, size).astype(int)
    return crop[np.ix_(ys, xs)].astype(np.float32)


def _head_descriptor(img: np.ndarray, box: np.ndarray) -> np.ndarray:
    """3-zone RGB histogram over expanded head+hair region (hair top, eye band, lower face)."""
    x1, y1, x2, y2 = box[:4]
    bw, bh = x2 - x1, y2 - y1
    hx1 = int(max(0, x1 - 0.25 * bw))
    hx2 = int(min(W, x2 + 0.25 * bw))
    hy1 = int(max(0, y1 - 0.50 * bh))
    hy2 = int(min(H, y2 + 0.05 * bh))
    crop = img[hy1:hy2, hx1:hx2]
    if crop.size == 0:
        return np.zeros(72, dtype=np.float32)
    ch = crop.shape[0]
    zones = [
        crop[: max(1, ch // 3)],  # hair crown
        crop[ch // 3 : max(ch // 3 + 1, 2 * ch // 3)],  # eyes + bangs
        crop[2 * ch // 3 :],  # cheeks + chin
    ]
    parts = []
    for z in zones:
        for c in range(3):
            hist, _ = np.histogram(z[:, :, c], bins=8, range=(0, 256))
            parts.append(hist.astype(np.float32))
    vec = np.concatenate(parts)
    norm = float(np.linalg.norm(vec))
    return vec / max(norm, 1e-12)


def _decode_clip_frames(video: Path, clips: list) -> dict[str, list[np.ndarray]]:
    """Single-pass sequential 4 fps decode keeping only frames inside target clips."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    # Sort clip intervals
    intervals = [(c.id, float(c.start), float(c.end)) for c in clips]
    max_t = max(e for _, _, e in intervals) + 0.5
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(video),
        "-t",
        f"{max_t:.2f}",
        "-vf",
        f"fps={FPS},scale={W}:{H}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    assert proc.stdout is not None
    frame_bytes = W * H * 3
    by_clip: dict[str, list[np.ndarray]] = {c.id: [] for c in clips}
    idx = 0
    while True:
        buf = proc.stdout.read(frame_bytes)
        if len(buf) < frame_bytes:
            break
        t = idx / FPS
        idx += 1
        hits = [cid for cid, s, e in intervals if s <= t <= e]
        if hits:
            arr = np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3).copy()
            for cid in hits:
                if len(by_clip[cid]) < 12:
                    by_clip[cid].append(arr)
    proc.wait()
    return by_clip


def _analyze_clip(
    frames: list[np.ndarray], dets_per_frame: list[np.ndarray]
) -> tuple[np.ndarray | None, float, int]:
    """Return (active_face_descriptor, net_mouth_motion, num_tracks)."""
    # Build face tracks via greedy IoU matching
    tracks: list[list[tuple[int, np.ndarray]]] = []
    for fi, dets in enumerate(dets_per_frame):
        for det in dets:
            if (det[2] - det[0]) < 24 or (det[3] - det[1]) < 24:
                continue
            best_t = -1
            best_iou = 0.35
            for ti, tr in enumerate(tracks):
                last_fi, last_box = tr[-1]
                if fi - last_fi <= 2:
                    iou = _box_iou(last_box, det)
                    if iou > best_iou:
                        best_iou = iou
                        best_t = ti
            if best_t >= 0:
                tracks[best_t].append((fi, det))
            else:
                tracks.append([(fi, det)])

    if not tracks:
        return None, 0.0, 0

    best_desc = None
    best_net = -1e9
    for tr in tracks:
        # Compute net mouth motion across consecutive frames in track
        mouth_diffs = []
        upper_diffs = []
        descs = []
        prev_m = prev_u = None
        for fi, box in tr:
            x1, y1, x2, y2 = box[:4]
            bw, bh = x2 - x1, y2 - y1
            m_box = np.array([x1 + 0.25 * bw, y1 + 0.58 * bh, x1 + 0.75 * bw, y1 + 0.88 * bh])
            u_box = np.array([x1 + 0.25 * bw, y1 + 0.15 * bh, x1 + 0.75 * bw, y1 + 0.40 * bh])
            m_crop = _crop_resize(frames[fi], m_box, size=16)
            u_crop = _crop_resize(frames[fi], u_box, size=16)
            if prev_m is not None and prev_u is not None:
                mouth_diffs.append(float(np.mean(np.abs(m_crop - prev_m))))
                upper_diffs.append(float(np.mean(np.abs(u_crop - prev_u))))
            prev_m, prev_u = m_crop, u_crop
            descs.append(_head_descriptor(frames[fi], box))
        net = float(np.mean(mouth_diffs) - np.mean(upper_diffs)) if mouth_diffs else 0.0
        if net > best_net:
            best_net = net
            mean_d = np.mean(descs, axis=0)
            best_desc = mean_d / max(float(np.linalg.norm(mean_d)), 1e-12)

    return best_desc, best_net, len(tracks)


def main() -> None:
    ws_dir = Path("workspace-mushoku")
    ws = load_workspace(ws_dir, DEFAULT_MODELS, GROUPING_MODEL)
    store = LabelStore(ws.labels_dir)
    ep = "ep06"
    video = ws_dir / "episodes" / ep / "app_media" / "episode" / "video.mp4"
    assert video.is_file(), f"Missing preview video {video}"

    clips = []
    truths = []
    for c in ws.clips:
        if c.episode != ep or c.row is None or c.id in store.unusable:
            continue
        lbl = store.labels.get(c.id)
        if lbl in (None, IGNORED):
            continue
        clips.append(c)
        truths.append(lbl)
    print(f"Testing visual ASD on {ep}: {len(clips)} labeled clips")

    t0 = time.perf_counter()
    by_clip = _decode_clip_frames(video, clips)
    t_dec = time.perf_counter() - t0
    total_frames = sum(len(v) for v in by_clip.values())
    ms_per_clip = t_dec * 1000 / len(clips)
    print(f"Decoded {total_frames} clip frames in {t_dec:.2f}s ({ms_per_clip:.1f} ms/clip)")

    model_path = hf_hub_download(
        "deepghs/imgutils-models", "face_detect/face_detect_v1_best_n.onnx"
    )
    sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])

    t1 = time.perf_counter()
    all_frames: list[np.ndarray] = []
    slices: list[tuple[int, int]] = []
    for c in clips:
        fs = by_clip[c.id]
        slices.append((len(all_frames), len(all_frames) + len(fs)))
        all_frames.extend(fs)

    all_dets: list[np.ndarray] = []
    bs = 16
    for i in range(0, len(all_frames), bs):
        batch = np.stack(all_frames[i : i + bs], axis=0)
        all_dets.extend(_detect_faces_batch(sess, batch))
    t_det = time.perf_counter() - t1
    print(
        f"Face detection on {len(all_frames)} frames in {t_det:.2f}s "
        f"({t_det * 1000 / max(1, len(all_frames)):.1f} ms/frame, "
        f"{(t_dec + t_det) * 1000 / len(clips):.1f} ms/clip total)"
    )

    descs: list[np.ndarray | None] = []
    nets: list[float] = []
    ntracks: list[int] = []
    for c, (a, b) in zip(clips, slices, strict=True):
        d, net, nt = _analyze_clip(by_clip[c.id], all_dets[a:b])
        descs.append(d)
        nets.append(net)
        ntracks.append(nt)

    modes = [
        ("Any detected face", -999.0),
        ("Active mouth (net > 0.5)", 0.5),
        ("Strong mouth (net > 1.5)", 1.5),
    ]
    for mode, min_net in modes:
        valid = [i for i in range(len(clips)) if descs[i] is not None and nets[i] >= min_net]
        cov = len(valid) / len(clips)
        y_true = []
        y_sim = []
        same_scene_pairs = []
        for idx_a in range(len(valid)):
            i = valid[idx_a]
            for idx_b in range(idx_a + 1, len(valid)):
                j = valid[idx_b]
                if truths[i] == OTHER and truths[j] == OTHER:
                    continue
                sim = float(np.dot(descs[i], descs[j]))  # type: ignore[arg-type]
                same = 1 if truths[i] == truths[j] else 0
                y_true.append(same)
                y_sim.append(sim)
                if clips[i].scene == clips[j].scene:
                    same_scene_pairs.append((sim, same))
        auc = roc_auc_score(y_true, y_sim) if len(set(y_true)) == 2 else float("nan")
        print(
            f"\n=== {mode}: coverage={cov * 100:.1f}% "
            f"({len(valid)}/{len(clips)}), PairAUC={auc:.4f} ==="
        )
        for thr in (0.80, 0.85, 0.90, 0.93, 0.95):
            hits = [same for sim, same in same_scene_pairs if sim >= thr]
            if hits:
                print(
                    f"  same-scene sim >= {thr:.2f}: "
                    f"precision={np.mean(hits) * 100:5.1f}% ({sum(hits)}/{len(hits)} pairs)"
                )
            else:
                print(f"  same-scene sim >= {thr:.2f}: 0 pairs")


if __name__ == "__main__":
    main()
