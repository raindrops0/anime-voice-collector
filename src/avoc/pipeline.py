"""Add an episode: cut clips by subtitles, attach the video and secondary subtitles, and compute
and cache the voiceprints."""

from __future__ import annotations

import math
import os
import re
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from avoc import quality
from avoc.embeddings.cache import load_embeddings as load_embeddings
from avoc.embeddings.extract import FRONTIER, MIN_SECONDS, embed_segments
from avoc.language import say
from avoc.project import (
    cache_dir,
    cache_signature,
    load_episode,
    read_episode,
    read_json,
    resolve_device,
    save_episode,
    segment_rows,
    time_key,
    validate_name,
    write_json,
)
from avoc.stages.captions import marked_note
from avoc.stages.text_language import name_of

PROGRESS_MARK = "\x1f"
"""Put in front of each progress line of `avoc add` when the interface runs it (environment
variable `AVOC_MARK_PROGRESS`). Some libraries print warnings to the same output, and the interface
shows only the marked lines as progress. The character is invisible."""


def check_language(code: str) -> str:
    from avoc.stages.text_language import LANGUAGES

    if code not in LANGUAGES:
        raise ValueError(
            say(
                f"不认识的语言 {code}，可以用：{', '.join(LANGUAGES)}",
                f"unknown language {code}; use one of: {', '.join(LANGUAGES)}",
            )
        )
    return code


def choose_track(tracks: list[Any], spoken: str | None) -> tuple[int, str, str]:
    """Which audio track to cut from, the language spoken in it, and where that came from:
    `person` (given), `track` (its language tag) or `assumed`.

    With a language given, the first track tagged with it. Without, a Japanese track if there is
    one (the original voices of anime), else the track marked default, else the first."""
    from avoc.stages.text_language import ASSUMED, from_tag

    wanted = spoken or ASSUMED
    tagged = [t for t in tracks if from_tag(t.tag) == wanted]
    default = [t for t in tracks if t.default]
    track = (tagged or default or tracks)[0]
    if spoken:
        return track.number, spoken, "person"
    found = from_tag(track.tag)
    return track.number, found or ASSUMED, "track" if found else "assumed"


def track_note(tracks: list[Any], number: int, spoken: str, how: str) -> str:
    """One line for the person: which track the voices come from and what language it speaks."""
    from avoc.stages.text_language import from_tag

    def described(track: Any) -> str:
        code = from_tag(track.tag)
        what = name_of(code) if code else (track.tag or say("未标注语言", "no language tag"))
        title = say(f"，{track.title}", f", {track.title}") if track.title else ""
        return say(
            f"第 {track.number + 1} 条（{what}{title}）",
            f"track {track.number + 1} ({what}{title})",
        )

    used = tracks[number]
    line = say(
        f"共 {len(tracks)} 条音轨，使用{described(used)}；说话语言：{name_of(spoken)}",
        f"{len(tracks)} audio track(s); using {described(used)}; the characters speak "
        f"{name_of(spoken)}",
    )
    if how == "assumed":
        line += say(
            "（音轨未标注语言，默认按日语处理；如需更改请指定 --spoken）",
            " (the track has no language tag, so Japanese is assumed; if wrong, give --spoken)",
        )
    elif how == "person" and from_tag(used.tag) not in (None, spoken):
        line += say(
            f"。未找到标注为{name_of(spoken)}的音轨，暂使用该音轨",
            f". No track is tagged {name_of(spoken)}, so this one is used",
        )
    others = [described(t) for t in tracks if t.number != number]
    if others:
        line += say(
            f"。其他音轨：{'、'.join(others)}；如需切换请指定 --spoken",
            f". Other tracks: {', '.join(others)}; to use another, give --spoken",
        )
    return line


def prepare(
    video: Path,
    subtitles: Path,
    out: Path,
    name: str,
    vocals: Path | None = None,
    offset: float | None = None,
    device: str = "auto",
    audio: Path | None = None,
    styles: list[str] | None = None,
    spoken: str | None = None,
    skip_separation: bool = False,
    move_vocals: bool = False,
    move_audio: bool = False,
) -> dict[str, Any]:
    """Each subtitle line is a clip. When the subtitles are in the spoken language alone, an entry
    where two people speak becomes one clip per person (see `turn_lines` in
    stages/text_subtitle.py). The offset can be given directly, or measured automatically if it is
    not given. `styles` are the subtitle styles that hold the dialogue; if None, they are
    picked automatically (see `stages/subtitle.py`). The styles used are kept in episode.json, so
    the interface reads the same lines later.

    `spoken` is the language spoken; None takes it from the audio track (see `choose_track`). The
    voices are taken from the track in that language. It is kept in episode.json, and exported text
    must be in it.

    **The video and the subtitles are both required.** The subtitles decide how clips are cut. The
    video is the main evidence for identifying speakers while labeling. The audio is taken from the
    video by default. If `audio` is given separately, its duration must match the video, otherwise
    it is probably not the same source.

    **Speech detection is only used to measure the offset. It does not decide whether anyone is
    speaking inside a clip.** The early approach used the detection results, intersected them with
    the subtitles, and then cut. That threw away 40% of the dialogue lines, so it has been
    abandoned. When `--offset` is given, detection is not run at all. The offset is stable for the
    same source and subtitle group (measured on episodes 1 to 3: -0.95, -0.96, -0.96), so simply
    give the value measured for the previous episode. Each clip's ends are then moved inward to its
    voice by loudness alone (see stages/trim.py), which drops nothing.
    """
    from avoc.audio import (
        MODELS_DIR,
        SEPARATION_MODEL,
        SEPARATION_MODEL_CPU,
        audio_info,
        audio_tracks,
        can_read,
        detect_speech_with_probs,
        extract_audio,
        make_analysis_copy,
        separate_vocals,
    )
    from avoc.stages.subtitle import (
        alignment_matches,
        find_offsets,
        load_lines,
        pick_styles,
        read_subtitles,
        shift_lines,
    )
    from avoc.stages.text_language import ASSUMED
    from avoc.stages.text_subtitle import subtitle_languages, turn_lines

    validate_name(name)
    if skip_separation and vocals is not None:
        raise ValueError(
            say(
                "不能同时选择跳过分离和指定单独的人声文件",
                "Cannot both skip separation and give a separate vocal track",
            )
        )
    if out.exists():
        raise ValueError(say(f"输出文件夹已经存在：{out}", f"Output folder already exists: {out}"))
    if offset is not None and not math.isfinite(offset):
        raise ValueError(
            say("字幕偏移必须是一个有限的数", "The subtitle offset must be a finite number")
        )
    if not video.is_file():
        raise ValueError(say(f"视频不存在：{video}", f"Video does not exist: {video}"))
    if not subtitles.is_file():
        raise ValueError(say(f"字幕不存在：{subtitles}", f"Subtitles do not exist: {subtitles}"))
    if styles is None:
        styles = pick_styles(read_subtitles(subtitles))
    lines = load_lines(subtitles, styles)
    if not lines:
        raise ValueError(say("字幕里没有台词", "There are no dialogue lines in the subtitles"))
    if spoken is not None:
        check_language(spoken)
    track, how = None, "person" if spoken else "assumed"
    if audio is None:
        tracks = audio_tracks(video)
        if not tracks and not can_read(video):
            raise ValueError(
                say(
                    f"FFmpeg 读不了这个文件，它是视频吗：{video}",
                    f"FFmpeg cannot read this file. Is it a video? {video}",
                )
            )
        if not tracks:
            raise ValueError(
                say(f"视频里没有音轨：{video}", f"the video has no audio track: {video}")
            )
        track, spoken, how = choose_track(tracks, spoken)
    spoken = spoken or ASSUMED
    device = resolve_device(device)
    picture = video_seconds(video)
    if audio is not None and abs(audio_info(audio).duration - picture) > VIDEO_TOLERANCE:
        raise ValueError(
            say(
                "音轨和视频的时长不一样，多半不是同一个片源",
                "The audio track and the video have different durations, so they are probably not "
                "the same source",
            )
        )
    out.mkdir(parents=True)
    source_audio = audio
    if audio is None:
        audio = out / "source.flac"
        extract_audio(video, audio, track or 0)
    source = audio_info(audio)
    if source.sample_rate < 32000:
        raise ValueError(
            say(
                "原音轨的采样率低于 32000 Hz",
                "The original audio track has a sample rate below 32000 Hz",
            )
        )
    source_vocals = vocals if (vocals is not None and not skip_separation) else None
    if skip_separation:
        vocals = audio
    elif vocals:
        try:
            info = audio_info(vocals)
        except Exception as exc:
            if not can_read(vocals):
                raise ValueError(
                    say(
                        f"FFmpeg 读不了这个人声文件：{vocals}",
                        f"FFmpeg cannot read this vocal file: {vocals}",
                    )
                ) from exc
            converted = out / "vocals.flac"
            extract_audio(vocals, converted, 0)
            vocals = converted
            info = audio_info(vocals)
        if info.sample_rate != source.sample_rate or abs(info.duration - source.duration) > 0.1:
            raise ValueError(
                say(
                    "复用的人声轨和原音轨的采样率或时长对不上",
                    "The sample rate or duration of the reused vocal track does not match the "
                    "original audio track",
                )
            )
    if vocals is None:
        # Half precision is only faster on the GPU; on CPU-only machines use the fast ONNX model.
        precision = "fp16" if device == "cuda" else "fp32"
        sep_model = SEPARATION_MODEL if device == "cuda" else SEPARATION_MODEL_CPU
        vocals = separate_vocals(
            audio,
            out / "separated",
            MODELS_DIR,
            source.sample_rate,
            model_filename=sep_model,
            precision=precision,
        )
    analysis = out / "analysis_16k.wav"
    make_analysis_copy(vocals, analysis)
    overlap = None
    speech_probs: Any = None
    parts = [(0.0, offset)] if offset is not None else None
    if parts is None:
        speech, speech_probs = detect_speech_with_probs(analysis)
        parts, overlap = find_offsets(lines, speech, source.duration)
        offset = parts[0][1]
        if not alignment_matches(lines, speech, source.duration, parts, overlap):
            raise ValueError(
                say(
                    f"字幕和声音只重合 {overlap}，太低了。检查字幕和片源是不是对得上",
                    f"Subtitle alignment overlap {overlap} is too low. "
                    "Check the subtitles against the source",
                )
            )
    # Subtitles in the spoken language alone are cut one person at a time, so each clip's text is
    # exactly what is said in it. Others are cut one entry at a time, as before.
    by_turns = list(subtitle_languages(subtitles, styles)) == [spoken]
    if by_turns:
        lines = [(x.start, x.end) for x in turn_lines(subtitles, styles, spoken)]
    # Remove duplicate times from bilingual subtitles. Do not join adjacent lines. Each line's ends
    # move inward to its voice (see stages/trim.py); nothing is dropped.
    spans = sorted({(max(0.0, a), min(source.duration, b)) for a, b in shift_lines(lines, parts)})
    rows = segment_rows(
        name,
        tightened(analysis, [(a, b) for a, b in spans if b > a], speech_probs=speech_probs),
    )
    if not rows:
        raise ValueError(say("字幕全都落在音轨外面", "All subtitles fall outside the audio track"))
    unlink_after: list[Path] = []
    if move_audio and source_audio is not None:
        dest_audio = out / f"source{source_audio.suffix or '.flac'}"
        if source_audio.resolve() != dest_audio.resolve():
            try:
                os.link(source_audio, dest_audio)
            except OSError:
                shutil.copy2(source_audio, dest_audio)
            unlink_after.append(source_audio)
        if vocals == source_audio:
            vocals = dest_audio
        audio = dest_audio
    if move_vocals and source_vocals is not None:
        # Place a copy/hardlink into the episode folder and only unlink the user's source vocal
        # file after `segments.json` and `episode.json` are saved, so a late error or interrupt
        # never deletes the user's file when the half-built output folder is cleaned up.
        sep_dir = out / "separated"
        sep_dir.mkdir(parents=True, exist_ok=True)
        if vocals == source_vocals:
            dest = sep_dir / source_vocals.name
            if source_vocals.resolve() != dest.resolve():
                try:
                    os.link(source_vocals, dest)
                except OSError:
                    shutil.copy2(source_vocals, dest)
                unlink_after.append(source_vocals)
            vocals = dest
        else:
            dest = sep_dir / f"{source_vocals.stem}.flac"
            shutil.move(str(vocals), str(dest))
            unlink_after.append(source_vocals)
            vocals = dest
    episode = {
        "schema": "episode.v1",
        "name": name,
        "source": str(audio.resolve()),
        "video": str(video.resolve()),
        "vocals": str(vocals.resolve()),
        "analysis": str(analysis.resolve()),
        "subtitles": str(subtitles.resolve()),
        "subtitle_styles": styles,
        "subtitle_offset": offset,
        "subtitle_offsets": [list(p) for p in parts] if len(parts) > 1 else None,
        "alignment_overlap": overlap,
        "sample_rate": source.sample_rate,
        "segmentation": "speaker_turns" if by_turns else "subtitle_lines",
        "audio_track": track,
        "spoken_language": spoken,
        "spoken_from": how,
    }
    write_json(out / "segments.json", rows)
    save_episode(out, episode)
    for path in unlink_after:
        path.unlink(missing_ok=True)
    return {
        "episode": name,
        "segments": len(rows),
        "offset": offset,
        "parts": parts,
        "overlap": overlap,
        "by_turns": by_turns,
    }


def tightened(
    analysis: Path,
    spans: list[tuple[float, float]],
    *,
    speech_probs: Any = None,
) -> list[dict[str, float]]:
    """One clip per subtitle span, its ends moved inward to the voice in the separated vocals
    (`analysis` is their 16 kHz copy). Adjacent spans that share an exact boundary (such as
    multi-speaker turns split from one subtitle entry) have their internal cut point refined to
    the acoustic silence valley before trimming, while the original subtitle span is kept as
    `line_start` and `line_end`."""
    import soundfile as sf

    from avoc.stages.trim import frame_levels, split_turn_acoustically, voice_span

    audio, rate = sf.read(str(analysis), dtype="float32", always_2d=True)
    mono = audio[:, 0]
    levels = frame_levels(mono, rate)

    # Refine internal boundaries of touching multi-turn chains to acoustic silence valleys.
    working = list(spans)
    idx = 0
    while idx < len(spans):
        end_idx = idx
        while end_idx + 1 < len(spans) and abs(spans[end_idx][1] - spans[end_idx + 1][0]) < 1e-6:
            end_idx += 1
        if end_idx > idx:
            chain = spans[idx : end_idx + 1]
            weights = [max(b - a, 1e-3) for a, b in chain]
            refined = split_turn_acoustically(
                mono, rate, chain[0][0], chain[-1][1], weights, levels=levels
            )
            working[idx : end_idx + 1] = refined
        idx = end_idx + 1

    rows = []
    running_max_end: float | None = None
    for i, ((a, b), (wa, wb)) in enumerate(zip(spans, working, strict=True)):
        prev_end = running_max_end
        next_start = working[i + 1][0] if i + 1 < len(working) else None
        start, end = voice_span(
            mono,
            rate,
            wa,
            wb,
            prev_end=prev_end,
            next_start=next_start,
            levels=levels,
            speech_probs=speech_probs,
        )
        rows.append({"start": start, "end": end, "line_start": a, "line_end": b})
        running_max_end = wb if running_max_end is None else max(running_max_end, wb)
    return rows


VIDEO_TOLERANCE = 0.5
"""The duration of the video and of the original audio can differ by at most this many seconds. If
they differ by more, it is almost certainly not the same source."""


def video_seconds(video: Path) -> float:
    import shutil
    import subprocess

    probe = shutil.which("ffprobe")
    if probe is None:
        raise RuntimeError("ffprobe not found. It is installed together with ffmpeg")
    result = subprocess.run(
        [probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise ValueError(f"Cannot read the video duration: {video}") from exc


def attach_video(directory: Path, video: Path) -> dict[str, Any]:
    """Record the video for an episode. Pictures are the main evidence for identifying speakers
    during labeling, so the duration must match the audio track."""
    from avoc.audio import audio_info

    episode, _ = load_episode(directory)
    if not video.is_file():
        raise ValueError(say(f"视频不存在：{video}", f"Video does not exist: {video}"))
    seconds = video_seconds(video)
    audio = audio_info(Path(episode["source"])).duration
    if abs(seconds - audio) > VIDEO_TOLERANCE:
        raise ValueError(
            f"The video is {seconds:.2f} seconds and the audio is {audio:.2f} seconds. "
            "The difference is too large, so they are probably not the same source"
        )
    save_episode(directory, {**episode, "video": str(video.resolve())})
    return {
        "episode": episode["name"],
        "video_seconds": round(seconds, 2),
        "audio_seconds": round(audio, 2),
    }


MIN_SUBTITLE_MATCH = 0.8
"""When subtitles are added afterwards, at least this many clips must find dialogue. Otherwise the
wrong subtitle file was probably used."""


def attach_subtitles(directory: Path, subtitles: Path) -> dict[str, Any]:
    """Add the subtitle path and offset to early episodes that did not record them.

    Clips cut from subtitle lines are the subtitle lines plus one fixed offset, so the offset does
    not need to be measured again: subtract each line's start from each clip's start, and the most
    common difference is the offset.
    Then count how many clips can find dialogue, and refuse if there are too few. Early clips cut by
    speech detection did not have subtitle-line boundaries, so finding their dialogue uses time
    overlap. See app/workspace.py.
    """
    from avoc.stages.subtitle import load_dialogue, pick_styles, read_subtitles
    from avoc.stages.text_subtitle import text_for

    episode, rows = load_episode(directory)
    styles = pick_styles(read_subtitles(subtitles))
    dialogue = load_dialogue(subtitles, styles)
    if not dialogue:
        raise ValueError(say("字幕里没有台词", "There are no dialogue lines in the subtitles"))
    if not rows:
        raise ValueError(say("这一集没有片段", "This episode has no clips"))
    starts = {round(r["start"], 2) for r in rows}
    votes: Counter[float] = Counter()
    for line in dialogue:
        for row_start in starts:
            gap = round(row_start - line["start"], 2)
            if abs(gap) <= 30:
                votes[gap] += 1
    if not votes:
        raise ValueError(
            say(
                "字幕和片段的时间完全对不上，检查一下是不是这一集的字幕",
                "No subtitle lines align with the clips; check that these subtitles belong to "
                "this episode",
            )
        )
    offset = votes.most_common(1)[0][0]
    lines = [(d["start"] + offset, d["end"] + offset, d["text"]) for d in dialogue]
    begins = [line[0] for line in lines]
    matched = sum(bool(text_for(lines, begins, r["start"], r["end"])) for r in rows) / len(rows)
    if matched < MIN_SUBTITLE_MATCH:
        raise ValueError(
            f"Only {matched:.0%} of clips can find dialogue, "
            "so this is probably not the subtitle for this episode"
        )
    save_episode(
        directory,
        {
            **episode,
            "subtitles": str(subtitles.resolve()),
            "subtitle_styles": styles,
            "subtitle_offset": offset,
        },
    )
    return {"episode": episode["name"], "offset": offset, "matched": round(matched, 4)}


def attach_display_subtitles(directory: Path, subtitles: Path) -> dict[str, Any]:
    """Attach subtitles in a language the person reads, usually a translation, to an episode cut
    from subtitles in the spoken language. They are only shown while labeling; export never takes
    text from them. The dialogue styles are picked as for cutting, and the time offset is found by
    comparing them with the main subtitles. Refused when after lining up the overlap
    is below `MIN_AGREEMENT`."""
    from avoc.stages.subtitle import (
        find_offsets,
        load_dialogue,
        pick_styles,
        read_subtitles,
        subtitle_lines,
    )
    from avoc.stages.text_subtitle import MIN_AGREEMENT, translation_styles

    episode, _ = load_episode(directory)
    if not subtitles.is_file():
        raise ValueError(say(f"字幕不存在：{subtitles}", f"subtitles not found: {subtitles}"))
    cut = [(start, end) for start, end, _ in subtitle_lines(episode)]
    if not cut:
        raise ValueError(
            say(
                f"{episode['name']} 还没记主字幕，先用 avoc set-subtitles 补上",
                f"{episode['name']} has no main subtitles recorded; "
                "add them with avoc set-subtitles",
            )
        )
    picked = pick_styles(read_subtitles(subtitles))
    styles = translation_styles(subtitles, picked, spoken_language(episode)) if picked else picked
    lines = [(d["start"], d["end"]) for d in load_dialogue(subtitles, styles)]
    if not lines:
        raise ValueError(say(f"{subtitles.name} 里没有台词", f"{subtitles.name} has no lines"))
    duration = max(max(end for _, end in lines), max(end for _, end in cut))
    parts, agreement = find_offsets(lines, cut, duration)
    offset = parts[0][1]
    if agreement < MIN_AGREEMENT:
        raise ValueError(
            say(
                f"{subtitles.name} 和这一集的主字幕最多只对上 {agreement:.0%}，"
                f"不到 {MIN_AGREEMENT:.0%}，多半不是这一集的字幕",
                f"{subtitles.name} overlaps this episode's subtitles by at most {agreement:.0%}, "
                f"below {MIN_AGREEMENT:.0%}; it is probably for another episode",
            )
        )
    result = {
        "display_subtitles": str(subtitles.resolve()),
        "display_subtitle_styles": styles,
        "display_subtitle_offset": offset,
        "display_subtitle_offsets": [list(p) for p in parts] if len(parts) > 1 else None,
        "display_subtitle_agreement": agreement,
    }
    save_episode(directory, {**episode, **result})
    return {"episode": episode["name"], **result}


def missing_text_note(episode: dict[str, Any]) -> str | None:
    """A warning when the main subtitles are not in the language spoken: these clips can never be
    exported with their text. None when they are."""
    from avoc.stages.text_language import languages_note
    from avoc.stages.text_subtitle import subtitle_languages

    spoken = spoken_language(episode)
    path = Path(episode.get("subtitles") or "")
    if not path.is_file():
        return None
    languages = subtitle_languages(path, episode.get("subtitle_styles"))
    if spoken in languages:
        return None
    return say(
        f"注意：主字幕是{languages_note(languages)}，这一集说的是{name_of(spoken)}，"
        "所以这一集只能导出声音（RVC），永远导不出 GPT-SoVITS 要的文字。"
        f"要文字的话，删掉这一集，用{name_of(spoken)}字幕当 --subs 重新加，"
        "这份可以当 --display-subs",
        f"Note: the main subtitles are in {languages_note(languages)}, but this episode speaks "
        f"{name_of(spoken)}, so it can only be exported as sound (RVC), never with the text "
        f"GPT-SoVITS needs. For text, delete the episode and add it again with {name_of(spoken)} "
        "subtitles as --subs; these can be --display-subs",
    )


def spoken_language(episode: dict[str, Any]) -> str:
    """The language spoken in an episode. Episodes added before it was recorded are taken to be
    Japanese."""
    from avoc.stages.text_language import ASSUMED

    return str(episode.get("spoken_language") or ASSUMED)


def set_spoken_language(directory: Path, code: str) -> dict[str, Any]:
    """Correct the language an episode speaks, for a wrong or missing tag. The voices stay the ones
    already cut; to cut from another audio track, add the episode again with `--spoken`."""
    episode, _ = load_episode(directory)
    check_language(code)
    save_episode(directory, {**episode, "spoken_language": code, "spoken_from": "person"})
    return {"episode": episode["name"], "spoken_language": code}


def next_episode_name(workspace: Path) -> str:
    """The next unused `epNN` in the workspace."""
    folder = workspace / "episodes"
    names = [p.name for p in folder.iterdir()] if folder.is_dir() else []
    numbers = [int(m.group(1)) for n in names if (m := re.fullmatch(r"ep(\d+)", n))]
    return f"ep{max(numbers, default=0) + 1:02d}"


def find_episode_by_video(workspace: Path, video: Path) -> str | None:
    """The episode in the workspace that was already processed with this video; None if there is
    none."""
    from avoc.project import episode_dirs

    wanted = str(video.resolve())
    for directory in episode_dirs(workspace):
        episode = read_episode(directory)
        if episode.get("video") == wanted:
            return str(episode["name"])
    return None


def add_episode(
    workspace: Path,
    video: Path,
    subtitles: Path,
    name: str | None = None,
    audio: Path | None = None,
    offset: float | None = None,
    device: str = "auto",
    report: Callable[[str], None] = lambda _: None,
    styles: list[str] | None = None,
    spoken: str | None = None,
    display_subtitles: Path | None = None,
    vocals: Path | None = None,
    skip_separation: bool = False,
    move_vocals: bool = False,
    move_audio: bool = False,
) -> dict[str, Any]:
    """One command adds one episode: `prepare`, the few voiceprints the interface needs, and the
    secondary subtitles if given. `report` gets one line for each step. `styles` are the subtitle
    styles that hold the dialogue; None picks them automatically. `spoken` is the language spoken;
    None takes it from the audio track.
    `display_subtitles` are shown while labeling; see `attach_display_subtitles`. When they are
    refused, the episode is still added, with a warning.

    When the main subtitles are not in the spoken language, the episode is still added, with a
    warning: audio-only export does not need text, but this episode can never give any.

    If it fails partway, the steps already done are kept, and running the same command again
    continues from where it stopped: `prepare` counts as done once it writes episode.json, and
    voiceprints are cached.
    If `prepare` itself fails, the half-built folder is deleted, so the next run is not blocked by
    "output folder already exists". If no episode name is given, first look for an episode already
    processed with the same video. If none is found, take the next `epNN`.
    """
    from avoc.settings import GROUPING_MODEL
    from avoc.workspace import detect_workspace_models

    # Say a mistyped path before anything else is printed or loaded.
    if skip_separation and vocals is not None:
        raise ValueError(
            say(
                "不能同时选择跳过分离和指定单独的人声文件",
                "Cannot both skip separation and give a separate vocal track",
            )
        )
    for path, zh, en in (
        (video, "视频", "Video"),
        (subtitles, "主字幕", "Main subtitles"),
        (display_subtitles, "辅助字幕", "Secondary subtitles"),
        (audio, "音轨", "Audio track"),
    ):
        if path is not None and not path.is_file():
            raise ValueError(say(f"找不到{zh}：{path}", f"{en} not found: {path}"))
    if name is None:
        name = find_episode_by_video(workspace, video) or next_episode_name(workspace)
    validate_name(name)
    out = workspace / "episodes" / name
    if vocals is not None and not (out / "episode.json").exists() and not vocals.is_file():
        raise ValueError(say(f"找不到人声文件：{vocals}", f"Vocal track not found: {vocals}"))
    device = resolve_device(device)
    report(
        say(
            f"{name}：使用{'显卡' if device == 'cuda' else 'CPU'}处理，输出目录：{out}",
            f"{name}: computing on the {'GPU' if device == 'cuda' else 'CPU'}, saved in {out}",
        )
    )

    if spoken is not None:
        check_language(spoken)
    if (out / "episode.json").exists():
        episode, rows = load_episode(out)
        if episode.get("video") != str(video.resolve()):
            raise ValueError(
                say(
                    f"{name} 已经用另一个视频处理过：{episode.get('video')}",
                    f"{name} was already processed with another video: {episode.get('video')}",
                )
            )
        if spoken is not None and spoken != spoken_language(episode):
            raise ValueError(
                say(
                    f"{name} 已经按{name_of(spoken_language(episode))}切好了。只是标错了的话用 "
                    "avoc set-spoken-language 改；要换音轨就删掉这一集再加",
                    f"{name} was already cut as {name_of(spoken_language(episode))}. If only "
                    "the label is wrong, use avoc set-spoken-language; to use another audio "
                    "track, delete the episode and add it again",
                )
            )
        report(
            say(
                f"已完成 {len(rows)} 个片段切分，继续后续处理",
                f"Already cut {len(rows)} clips, continuing from here",
            )
        )
    else:
        if out.exists():
            raise ValueError(
                say(
                    f"{out} 已经存在，但不是处理完的一集。确认没在用以后删掉它，再试一次",
                    f"{out} already exists but is not a finished episode. "
                    "Make sure it is not in use, delete it, and try again",
                )
            )
        # A missing file or FFmpeg is reported by `prepare`.
        language = spoken
        if audio is None and video.is_file() and shutil.which("ffprobe"):
            from avoc.audio import audio_tracks

            if tracks := audio_tracks(video):
                number, planned, how = choose_track(tracks, spoken)
                report(track_note(tracks, number, planned, how))
                language = planned
        if subtitles.is_file():
            from avoc.stages.subtitle import (
                marked_dialogue,
                pick_styles,
                read_subtitles,
                styles_note,
            )
            from avoc.stages.text_language import ASSUMED
            from avoc.stages.text_subtitle import spoken_styles

            automatic = styles is None
            if automatic and (found := pick_styles(read_subtitles(subtitles))):
                styles = spoken_styles(subtitles, found, language or ASSUMED)
            report(styles_note(subtitles, styles, automatic))
            if found := marked_dialogue(subtitles, styles):
                report(marked_note(found))
        if skip_separation or vocals is not None:
            report(
                say(
                    "正在提取音轨并按字幕切分片段（跳过人声分离）",
                    "Extracting audio, cutting clips by subtitles (skipping voice separation)",
                )
            )
        else:
            from avoc.audio import (
                MODELS_DIR,
                SEPARATION_MODEL,
                SEPARATION_MODEL_CPU,
                download_separation_model,
            )

            sep_model = (
                SEPARATION_MODEL if resolve_device(device) == "cuda" else SEPARATION_MODEL_CPU
            )
            download_separation_model(report, MODELS_DIR, sep_model)
            report(
                say(
                    "正在提取音轨、分离人声并按字幕切分片段",
                    "Extracting audio, separating vocals, cutting clips by subtitles (this step "
                    "is the slowest)",
                )
            )
        try:
            result = prepare(
                video,
                subtitles,
                out,
                name,
                vocals,
                offset,
                device,
                audio,
                styles,
                spoken,
                skip_separation,
                move_vocals,
                move_audio,
            )
        except BaseException:
            if out.exists():
                from avoc.adding import _remove

                _remove(out)
            raise
        from avoc.stages.subtitle import describe_parts

        parts = result.get("parts") or [(0.0, result["offset"])]
        shift = describe_parts(parts)
        report(
            say(
                f"切了 {result['segments']} 个片段，字幕偏移 {shift}",
                f"Cut {result['segments']} clips, subtitle offset {shift}",
            )
        )
        if len(parts) > 1:
            report(
                say(
                    "字幕时间在集中跳了一下（多半是按另一个版本的视频做的），所以分段对齐",
                    "The subtitle timing jumps within the episode (they were probably made for "
                    "another release of the video), so each part is lined up on its own",
                )
            )
        if result["by_turns"]:
            report(
                say(
                    "主字幕就是角色说的语言：一条字幕里有两个人说话的，按人分开切",
                    "The main subtitles are in the language spoken: an entry where two people "
                    "speak is cut into one clip per person",
                )
            )

    if display_subtitles is not None:
        from avoc.stages.subtitle import describe_parts, episode_parts

        report(say("配辅助字幕", "Attaching the secondary subtitles"))
        try:
            shown = attach_display_subtitles(out, display_subtitles)
            shift = describe_parts(episode_parts(shown, "display_subtitle_offset"))
            report(
                say(
                    f"辅助字幕偏移 {shift}，和主字幕对上 {shown['display_subtitle_agreement']:.0%}",
                    f"Secondary subtitles: offset {shift}, "
                    f"{shown['display_subtitle_agreement']:.0%} line up with the main subtitles",
                )
            )
        except ValueError as exc:
            report(
                say(
                    f"注意：辅助字幕没配上：{exc}。以后可以用 avoc set-display-subtitles 再配",
                    f"Note: the secondary subtitles were not attached: {exc}. Attach them later "
                    "with avoc set-display-subtitles",
                )
            )

    models = list(dict.fromkeys((*detect_workspace_models(workspace), GROUPING_MODEL)))
    for model in models:
        report(say(f"计算声纹：{model}", f"Computing voiceprints: {model}"))
        embed(out, model, device)
    if not quality.cached(out):
        report(say("计算质量特征（WavLM）", "Computing quality features (WavLM)"))
        quality.compute(out, device)

    if note := missing_text_note(read_episode(out)):
        report(note)

    _, rows = load_episode(out)
    return {"episode": name, "directory": str(out), "segments": len(rows), "models": models}


def embed(directory: Path, model: str = FRONTIER, device: str = "auto") -> dict[str, Any]:
    """Voiceprints are bound to their input. If a complete cache already exists, it is reused
    directly. Short clips stay in the clip table."""
    import numpy as np

    validate_name(model)
    episode, rows = load_episode(directory)
    signature = cache_signature(directory, model)
    cache = cache_dir(directory, model)
    if (cache / "cache.json").exists() and read_json(cache / "cache.json") == signature:
        cached_records, _ = load_embeddings(directory, model)
        return {"episode": episode["name"], "embedded": len(cached_records), "cached": True}
    long_enough = [r for r in rows if r["end"] - r["start"] >= MIN_SECONDS]
    if long_enough:
        metadata, vectors = embed_segments(
            Path(episode["analysis"]),
            [dict(r, speaker="") for r in long_enough],
            model,
            resolve_device(device),
        )
        # Match in order, not by time alone: two lines can tighten to the same voice, so one time
        # can occur twice. A clip with no voiceprint is skipped over.
        records, at = [], 0
        for m in metadata:
            while time_key(long_enough[at]) != (round(m.start, 3), round(m.end, 3)):
                at += 1
            records.append(long_enough[at])
            at += 1
    else:
        records, vectors = [], np.empty((0, 0), dtype=np.float32)
    cache.mkdir(parents=True, exist_ok=True)
    np.save(cache / "vectors.npy", vectors)
    write_json(cache / "metadata.json", records)
    write_json(cache / "cache.json", signature)
    return {"episode": episode["name"], "embedded": len(records), "cached": False}


def separate_media(
    source: Path,
    out_dir: Path | None = None,
    *,
    spoken: str | None = None,
    device: str = "auto",
    precision: str | None = None,
    overwrite: bool = False,
    report: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run voice separation on one video/audio file or every video in a folder, saving
    `<stem>.vocals.flac` into `out_dir`. Existing outputs are skipped unless `overwrite=True`,
    so an interrupted batch run picks up where it left off."""
    import shutil
    import tempfile

    from avoc.audio import (
        MODELS_DIR,
        PRECISIONS,
        SEPARATION_MODEL,
        SEPARATION_MODEL_CPU,
        audio_info,
        audio_tracks,
        can_read,
        download_separation_model,
        extract_audio,
        separate_vocals,
    )
    from avoc.batch import AUDIO_SUFFIXES, VIDEO_SUFFIXES

    if spoken is not None:
        check_language(spoken)
    if precision is not None and precision not in PRECISIONS:
        raise ValueError(f"precision must be one of {', '.join(PRECISIONS)}, got {precision}")

    if source.is_file():
        files = [source]
        target_dir = out_dir or (source.parent / "vocals")
    elif source.is_dir():
        videos = sorted(
            p for p in source.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES
        )
        files = videos or sorted(
            p for p in source.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES
        )
        if not files:
            raise ValueError(
                say(
                    f"文件夹里没有找到视频或音频文件：{source}",
                    f"No video or audio files found in: {source}",
                )
            )
        target_dir = out_dir or (source / "vocals")
    else:
        raise ValueError(
            say(f"找不到输入文件或文件夹：{source}", f"Input file or folder not found: {source}")
        )

    resolved_device = resolve_device(device)
    chosen_precision = precision or ("fp16" if resolved_device == "cuda" else "fp32")
    sep_model = SEPARATION_MODEL if resolved_device == "cuda" else SEPARATION_MODEL_CPU
    target_dir.mkdir(parents=True, exist_ok=True)

    done: list[str] = []
    skipped: list[str] = []
    pending: list[tuple[Path, Path]] = []
    for item in files:
        dest = target_dir / f"{item.stem}.vocals.flac"
        if dest.is_file() and not overwrite:
            skipped.append(str(dest))
        else:
            pending.append((item, dest))

    if skipped:
        report(
            say(
                f"跳过已分离的 {len(skipped)} 个文件",
                f"Skipping {len(skipped)} already separated file(s)",
            )
        )
    if pending:
        download_separation_model(report, MODELS_DIR, model=sep_model)

    from concurrent.futures import Future, ThreadPoolExecutor

    def _prepare_item(item: Path) -> tuple[Path, Path, int]:
        tmp_path = Path(tempfile.mkdtemp(prefix=".avoc-sep-", dir=target_dir))
        try:
            tracks = audio_tracks(item)
            if not tracks and not can_read(item):
                raise ValueError(
                    say(
                        f"FFmpeg 读不了这个文件：{item}",
                        f"FFmpeg cannot read this file: {item}",
                    )
                )
            if not tracks:
                raise ValueError(say(f"文件里没有音轨：{item}", f"No audio track found in: {item}"))
            track, _, _ = choose_track(tracks, spoken)
            extracted = tmp_path / "source.flac"
            extract_audio(item, extracted, track or 0)
            info = audio_info(extracted)
            return tmp_path, extracted, info.sample_rate
        except BaseException:
            shutil.rmtree(tmp_path, ignore_errors=True)
            raise

    total = len(pending)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="avoc-sep-prep") as prep_pool:
        next_future: Future[tuple[Path, Path, int]] | None = (
            prep_pool.submit(_prepare_item, pending[0][0]) if pending else None
        )
        try:
            for idx, (item, dest) in enumerate(pending, 1):
                assert next_future is not None
                tmp_path, extracted, sample_rate = next_future.result()
                next_future = (
                    prep_pool.submit(_prepare_item, pending[idx][0]) if idx < total else None
                )
                try:
                    report(
                        say(
                            f"[{idx}/{total}] 正在分离人声：{item.name}",
                            f"[{idx}/{total}] Separating vocals: {item.name}",
                        )
                    )
                    produced = separate_vocals(
                        extracted,
                        tmp_path / "out",
                        MODELS_DIR,
                        sample_rate,
                        model_filename=sep_model,
                        precision=chosen_precision,
                    )
                    shutil.move(str(produced), str(dest))
                    done.append(str(dest))
                finally:
                    shutil.rmtree(tmp_path, ignore_errors=True)
        finally:
            if next_future is not None and not next_future.cancel():
                try:
                    leftover_tmp, _, _ = next_future.result()
                    shutil.rmtree(leftover_tmp, ignore_errors=True)
                except BaseException:
                    pass

    return {"out": str(target_dir), "separated": done, "skipped": skipped}
