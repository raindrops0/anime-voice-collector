"""The command-line entry point: add episodes and open the labeling interface."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Annotated

import typer

from avoc import __version__, pipeline
from avoc.language import say
from avoc.stages.captions import marked_note

app = typer.Typer(
    name="avoc",
    help="Cut clips by subtitles, then label and export one character's lines.",
    no_args_is_help=True,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"avoc {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_print_version,
            is_eager=True,
            help="Show the installed version and exit",
        ),
    ] = False,
) -> None:
    # The default encoding of a Windows pipe may not be able to show every character.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


DEVICE_HELP = "cuda, cpu, or auto (uses cuda if there is an NVIDIA GPU)"
STYLES_HELP = (
    "Subtitle styles that hold the dialogue, separated by commas, for example "
    '"Default,Default - Top"; if omitted, they are picked automatically. '
    "See them with: avoc styles SUBTITLES"
)


SPOKEN_HELP = (
    "Language spoken in the video: ja, zh, en or ko. The voices are taken from the audio track "
    "tagged with it, and exported text must be in it. If omitted, it is read from the audio "
    "track's tag, and Japanese is assumed when there is none"
)


def style_list(text: str | None) -> list[str] | None:
    """`--styles` as a list. ASS style names cannot contain commas, so commas separate them."""
    if text is None:
        return None
    return [name.strip() for name in text.split(",") if name.strip()]


@app.command()
def doctor() -> None:
    """Check the runtime environment: GPU, FFmpeg, and model files."""
    from avoc.doctor import checks

    problems = 0
    for check in checks(Path.cwd()):
        problems += check.required and not check.ok
        mark = (
            "[ok]"
            if check.ok
            else "[untested]"
            if check.topic == "system"
            else "[missing]"
            if check.required
            else "[optional]"
        )
        fix = f"\n     {check.fix}" if check.fix and not check.ok else ""
        typer.echo(f"{mark} {check.text}{fix}")
    typer.echo(
        "All checks passed" if problems == 0 else f"Found {problems} item(s) that need attention"
    )


@app.command(name="verify-models")
def verify_models(
    models_dir: Annotated[
        Path | None, typer.Option(help="Model cache folder; defaults to avoc's model directory")
    ] = None,
) -> None:
    """Verify SHA-256 integrity of downloaded model files in the local cache."""
    from avoc.audio import MODELS_DIR
    from avoc.model_downloads import verify_model_cache

    result = verify_model_cache(models_dir or MODELS_DIR)
    typer.echo(f"Model cache: {result['directory']}")
    typer.echo(f"  Verified:  {len(result['ok'])}")
    if result["missing"]:
        typer.echo(f"  Missing:   {', '.join(result['missing'])}", err=True)
    if result["corrupt"]:
        names = ", ".join(f"{c['file']} ({c['reason']})" for c in result["corrupt"])
        typer.echo(f"  Corrupt:   {names}", err=True)
    if result["untracked"]:
        typer.echo(f"  Untracked: {', '.join(result['untracked'])}")
    if not result["valid"]:
        raise typer.Exit(1)


@app.command()
def update(
    check_only: Annotated[
        bool, typer.Option("--check", help="Only check for updates without installing")
    ] = False,
    prerelease: Annotated[
        bool | None,
        typer.Option(
            "--prerelease/--stable",
            help="Use the pre-release or stable release channel (defaults to saved setting)",
        ),
    ] = None,
    mirror: Annotated[
        str | None,
        typer.Option(
            help="Download acceleration: auto, direct, or a custom mirror URL prefix",
        ),
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Install without asking for confirmation")
    ] = False,
) -> None:
    """Check for a newer release and install it (Windows zip download) or show git commands."""
    import os
    import time

    from avoc.updater import UpdateManager, download_archive, spawn_detached_updater, stage_archive

    manager = UpdateManager()
    if prerelease is not None or mirror is not None:
        try:
            manager.update_settings(
                channel="prerelease" if prerelease else ("stable" if prerelease is False else None),
                mirror=mirror,
            )
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc

    info = manager.check(force=True)
    if info["error"]:
        typer.echo(info["error"], err=True)
        raise typer.Exit(1)

    latest = info["latest"]
    typer.echo(
        f"Current version: v{info['current_version']} ({info['install_mode']}, "
        f"channel: {info['channel']})"
    )
    if not info["available"] or not latest:
        typer.echo("Already up to date.")
        return

    tag_note = " (pre-release)" if latest["prerelease"] else ""
    typer.echo(f"New version available: v{latest['version']}{tag_note}")
    typer.echo(f"Release page: {latest['release_url']}")
    if check_only:
        return

    if info["install_mode"] == "git":
        typer.echo("This is a git checkout. Update with:")
        typer.echo("  git pull && uv sync --locked")
        return
    if info["install_mode"] != "portable":
        typer.echo("Automatic update is only supported for the Windows zip download.")
        return
    if not latest["zip_url"]:
        typer.echo(
            "This release has no Windows zip asset; download it from the release page.", err=True
        )
        raise typer.Exit(1)

    if not yes and not typer.confirm(f"Download and install v{latest['version']} now?"):
        return

    zip_dest = (
        manager.root
        / ".runtime"
        / "updates"
        / f"anime-voice-collector-v{latest['version']}-windows.zip"
    )
    last_print = [0.0]

    def on_progress(done: int, total: int) -> None:
        now = time.monotonic()
        if now - last_print[0] < 0.5 and done < total:
            return
        last_print[0] = now
        if total > 0:
            pct = int(done * 100 / total)
            typer.echo(
                f"Downloading... {pct}% ({done // (1024 * 1024)} / {total // (1024 * 1024)} MB)"
            )

    try:
        download_archive(
            latest["zip_url"],
            zip_dest,
            mirror=info["mirror"],
            expected_sha256=latest["zip_sha256"],
            on_progress=on_progress,
        )
        pending = stage_archive(zip_dest, manager.root, latest["version"])
        typer.echo("Archive verified and unpacked. Launching updater...")
        spawn_detached_updater(manager.root, pending, wait_pid=os.getpid())
    except (OSError, ValueError) as exc:
        typer.echo(f"Update failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Updater started in a new window; this process will now exit.")


@app.command()
def add(
    workspace: Annotated[
        Path, typer.Argument(help="Workspace folder; episodes are kept in its episodes/ folder")
    ],
    video: Annotated[Path, typer.Argument(help="Video of this episode")],
    subs: Annotated[
        Path,
        typer.Option(
            help="Main subtitles of this episode; clips are cut from them. Best in the "
            "language spoken (usually Japanese)"
        ),
    ],
    name: Annotated[
        str | None,
        typer.Option(
            help="Episode name, for example ep03; if omitted, the next unused epNN is used"
        ),
    ] = None,
    display_subs: Annotated[
        Path | None,
        typer.Option(
            help="Subtitles in a language you read (usually a translation), shown while labeling; "
            "export never takes text from them"
        ),
    ] = None,
    audio: Annotated[
        Path | None,
        typer.Option(help="Separate original audio track; if omitted, it is taken from the video"),
    ] = None,
    move_audio: Annotated[
        bool,
        typer.Option(
            "--move-audio",
            help="Move the given audio file into the episode folder after cutting succeeds",
        ),
    ] = False,
    vocals: Annotated[
        Path | None, typer.Option(help="Reuse an existing vocal track at its original sample rate")
    ] = None,
    move_vocals: Annotated[
        bool,
        typer.Option(
            "--move-vocals",
            help=(
                "Move the given vocal file into the episode's separated/ folder "
                "after cutting succeeds"
            ),
        ),
    ] = False,
    skip_separation: Annotated[
        bool,
        typer.Option(
            "--skip-separation",
            help="Use the audio track as vocals directly without running voice separation",
        ),
    ] = False,
    offset: Annotated[
        float | None,
        typer.Option(
            help="Seconds to add to the subtitles; if omitted, it is measured automatically"
        ),
    ] = None,
    device: Annotated[str, typer.Option(help=DEVICE_HELP)] = "auto",
    styles: Annotated[str | None, typer.Option(help=STYLES_HELP)] = None,
    spoken: Annotated[str | None, typer.Option(help=SPOKEN_HELP)] = None,
) -> None:
    """Add one episode: cut clips, compute the voiceprints the interface needs, and attach the
    secondary subtitles if given. If it stops partway, run the same command again to continue."""
    import os

    # When the interface runs this command, it asks for our own lines to be marked, so it can
    # tell them apart from what the libraries print.
    mark = pipeline.PROGRESS_MARK if os.environ.get("AVOC_MARK_PROGRESS") else ""
    from avoc.adding import STOP_WITH_INTERFACE, stop_with_interface

    if os.environ.get(STOP_WITH_INTERFACE, "").isdigit():
        stop_with_interface(int(os.environ[STOP_WITH_INTERFACE]))

    def report(line: str) -> None:
        typer.echo(mark + line)

    try:
        result = pipeline.add_episode(
            workspace,
            video,
            subs,
            name,
            audio,
            offset,
            device,
            report=report,
            styles=style_list(styles),
            spoken=spoken,
            display_subtitles=display_subs,
            vocals=vocals,
            skip_separation=skip_separation,
            move_vocals=move_vocals,
            move_audio=move_audio,
        )
    except ValueError as exc:
        typer.echo(say(f"出错：{exc}", f"Error: {exc}"), err=True)
        raise typer.Exit(1) from exc
    report(
        say(
            f"{result['episode']} 加好了，{result['segments']} 个片段",
            f"{result['episode']} added, {result['segments']} clips",
        )
    )
    if not mark:  # Run from the interface, it is already open.
        typer.echo(say("打开界面：", "To open the interface:"))
        typer.echo(f"  uv run avoc app {workspace}")


@app.command()
def prepare(
    video: Annotated[Path, typer.Argument(help="Video of this episode, required")],
    subs: Annotated[Path, typer.Option(help="Matching main subtitles, required")],
    out: Annotated[Path, typer.Option(help="New episode folder")],
    name: Annotated[str, typer.Option(help="Unique episode name, for example ep03")],
    audio: Annotated[
        Path | None,
        typer.Option(help="Separate original audio track; if omitted, it is taken from the video"),
    ] = None,
    move_audio: Annotated[
        bool,
        typer.Option(
            "--move-audio",
            help="Move the given audio file into the episode folder after cutting succeeds",
        ),
    ] = False,
    vocals: Annotated[
        Path | None, typer.Option(help="Reuse an existing vocal track at its original sample rate")
    ] = None,
    move_vocals: Annotated[
        bool,
        typer.Option(
            "--move-vocals",
            help=(
                "Move the given vocal file into the episode's separated/ folder "
                "after cutting succeeds"
            ),
        ),
    ] = False,
    skip_separation: Annotated[
        bool,
        typer.Option(
            "--skip-separation",
            help="Use the audio track as vocals directly without running voice separation",
        ),
    ] = False,
    offset: Annotated[
        float | None,
        typer.Option(help="Seconds to add to the subtitles; if omitted, aligned automatically"),
    ] = None,
    device: Annotated[str, typer.Option(help=DEVICE_HELP)] = "auto",
    styles: Annotated[str | None, typer.Option(help=STYLES_HELP)] = None,
    spoken: Annotated[str | None, typer.Option(help=SPOKEN_HELP)] = None,
) -> None:
    """Prepare an episode: extract the audio, separate the vocals, align the subtitles, and make one
    clip per dialogue line."""
    typer.echo(
        pipeline.prepare(
            video,
            subs,
            out,
            name,
            vocals,
            offset,
            device,
            audio,
            style_list(styles),
            spoken,
            skip_separation=skip_separation,
            move_vocals=move_vocals,
            move_audio=move_audio,
        )
    )


@app.command()
def separate(
    source: Annotated[
        Path, typer.Argument(help="A video/audio file, or a folder of videos to separate in batch")
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help=(
                "Folder to save <stem>.vocals.flac files; "
                "defaults to a vocals/ folder beside the input"
            ),
        ),
    ] = None,
    spoken: Annotated[str | None, typer.Option(help=SPOKEN_HELP)] = None,
    device: Annotated[str, typer.Option(help=DEVICE_HELP)] = "auto",
    precision: Annotated[
        str | None,
        typer.Option(help="fp16, bf16 or fp32; defaults to fp16 on CUDA and fp32 on CPU"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", help="Re-separate files that already exist in the output folder"
        ),
    ] = False,
) -> None:
    """Run voice separation alone on one file or a whole folder. Existing outputs are skipped
    so an interrupted run can resume; use the output folder with batch import later."""
    try:
        result = pipeline.separate_media(
            source,
            out,
            spoken=spoken,
            device=device,
            precision=precision,
            overwrite=overwrite,
            report=typer.echo,
        )
    except ValueError as exc:
        typer.echo(say(f"出错：{exc}", f"Error: {exc}"), err=True)
        raise typer.Exit(1) from exc
    done_n = len(result["separated"])
    skip_n = len(result["skipped"])
    typer.echo(
        say(
            f"完成：新分离 {done_n} 个，跳过 {skip_n} 个，输出目录：{result['out']}",
            f"Done: separated {done_n}, skipped {skip_n}, output folder: {result['out']}",
        )
    )


@app.command("styles")
def show_styles(
    subtitles: Annotated[Path, typer.Argument(help="A subtitle file (ASS, SRT and so on)")],
) -> None:
    """Show the styles in a subtitle file: how many lines each has, when they appear, and a few
    sample lines. Styles marked * are the ones picked as dialogue when --styles is not given."""
    from avoc.stages.subtitle import describe_styles

    try:
        found = describe_styles(subtitles)
    except ValueError as exc:
        typer.echo(say(f"出错：{exc}", f"Error: {exc}"), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"{found['format']}, {found['encoding']}")

    def clock(seconds: float) -> str:
        return f"{int(seconds // 60)}:{int(seconds % 60):02d}"

    for style in found["styles"]:
        mark = "*" if style["name"] in found["picked"] else " "
        typer.echo(
            f"{mark} {style['name']}: {style['lines']} "
            + say("行", "lines")
            + f", {clock(style['first'])}-{clock(style['last'])}"
        )
        for sample in style["samples"]:
            typer.echo(f"      {sample[:60]}")
    if found["marked"]:
        typer.echo(marked_note(found["marked"]))


@app.command()
def embed(
    episodes: Annotated[list[Path], typer.Argument(help="One or more episode folders")],
    model: str = "redimnet2-b6",
    device: Annotated[str, typer.Option(help=DEVICE_HELP)] = "auto",
) -> None:
    """Compute voiceprints for all clips. The cache is reused when the input has not changed."""
    for episode in episodes:
        typer.echo(pipeline.embed(episode, model, device))


@app.command("quality")
def quality_features(
    workspace: Annotated[Path, typer.Argument(help="Workspace folder, which contains episodes/")],
    device: Annotated[str, typer.Option(help=DEVICE_HELP)] = "auto",
) -> None:
    """Compute the features of the "low quality" hint for episodes that lack them, such as episodes
    added before the hint existed. `add` does this for new episodes."""
    from avoc import quality
    from avoc.project import episode_dirs, resolve_device

    device = resolve_device(device)
    for directory in episode_dirs(workspace):
        if quality.cached(directory):
            continue
        typer.echo(f"{directory.name}: {quality.compute(directory, device)} clips")


@app.command("set-video")
def set_video(
    episode: Path,
    video: Annotated[
        Path,
        typer.Argument(help="Video file of this episode, on the same timeline as the audio track"),
    ],
) -> None:
    """Record the video file for an episode. Refuse if its duration does not match the original
    audio track, so pictures are never matched to the wrong speaker."""
    result = pipeline.attach_video(episode, video)
    typer.echo(
        f"{result['episode']}: video {result['video_seconds']} seconds, "
        f"audio {result['audio_seconds']} seconds"
    )


@app.command("set-subtitles")
def set_subtitles(
    episode: Path,
    subtitles: Annotated[
        Path, typer.Argument(help="The subtitle file that was used to cut clips for this episode")
    ],
) -> None:
    """Add subtitles to early episodes that did not record them. The interface needs them to show
    dialogue. The offset is worked out from the existing clips."""
    result = pipeline.attach_subtitles(episode, subtitles)
    typer.echo(
        f"{result['episode']}: offset {result['offset']} seconds, "
        f"{result['matched']:.1%} of clips matched"
    )


@app.command("set-display-subtitles")
def set_display_subtitles(
    episode: Path,
    subtitles: Annotated[
        Path,
        typer.Argument(help="Subtitles in a language you read, usually a translation"),
    ],
) -> None:
    """Add subtitles that are only shown while labeling, for an episode cut from subtitles in a
    language you do not read. The offset is measured automatically, and the command refuses if the
    two do not line up."""
    from avoc.stages.subtitle import describe_parts, episode_parts

    result = pipeline.attach_display_subtitles(episode, subtitles)
    shift = describe_parts(episode_parts(result, "display_subtitle_offset"))
    typer.echo(
        f"{result['episode']}: offset {shift}, "
        f"overlap with the clip subtitles {result['display_subtitle_agreement']:.0%}"
    )


@app.command("set-spoken-language")
def set_spoken_language(
    episode: Path,
    language: Annotated[str, typer.Argument(help="ja, zh, en or ko")],
) -> None:
    """Correct the language spoken in an episode, when the audio track's tag was wrong or
    missing. The voices already cut stay; to cut from another audio track, add the episode again
    with --spoken."""
    try:
        result = pipeline.set_spoken_language(episode, language)
    except ValueError as exc:
        typer.echo(say(f"出错：{exc}", f"Error: {exc}"), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"{result['episode']}: spoken language {result['spoken_language']}")


def _serve_reloaded(port: int) -> None:
    """The server of `avoc app --reload`, run in a new process after each change."""
    import uvicorn

    uvicorn.run("avoc.app.server:reloaded_app", factory=True, host="127.0.0.1", port=port,
                log_level="warning")  # fmt: skip


@app.command("app")
def run_app(
    workspace: Annotated[Path, typer.Argument(help="Workspace folder, which contains episodes/")],
    port: Annotated[
        int | None,
        typer.Option(
            help="Port to serve on. If omitted, the first free one from 8765; if the workspace "
            "is already open, that page is opened instead",
            show_default=False,
        ),
    ] = None,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the browser after starting")
    ] = True,
    model: Annotated[
        list[str] | None,
        typer.Option(
            help="Voiceprint models, can be given more than once; if omitted, the three are "
            "combined"
        ),
    ] = None,
    reload: Annotated[
        bool,
        typer.Option(
            help="For development: restart the server when a Python file of avoc changes. "
            "Each restart loads the workspace again and stops an episode being added"
        ),
    ] = False,
    device: Annotated[
        str,
        typer.Option(
            help=f"Where the classifier is trained: {DEVICE_HELP}. The CPU is the default: the "
            "training set is small, and on the GPU it was slower"
        ),
    ] = "cpu",
) -> None:
    """Open the labeling and correction interface."""
    import os
    import webbrowser

    import uvicorn

    from avoc.app.ports import (
        DEFAULT_PORT,
        TRIED_PORTS,
        choose_port,
        note_start,
        open_when_ready,
    )
    from avoc.app.server import (
        RELOAD_DEVICE,
        RELOAD_MODELS,
        RELOAD_WORKSPACE,
        AppState,
        create_app,
    )
    from avoc.workspace import detect_workspace_models

    choice = choose_port(workspace, DEFAULT_PORT if port is None else port, fixed=port is not None)
    if choice is None:
        if port is not None:
            typer.echo(
                f"Port {port} is already in use by another workspace or program. "
                "Give another one with --port, or leave --port out to pick a free one."
            )
        else:
            typer.echo(
                f"Ports {DEFAULT_PORT} to {DEFAULT_PORT + TRIED_PORTS - 1} are all in use. "
                "Give a free one with --port."
            )
        raise typer.Exit(1)
    if choice.running:
        url = f"http://127.0.0.1:{choice.port}/"
        server = choice.server or {}
        shown = server.get("workspace", workspace)
        typer.echo(f"{shown} is already open and its server is running: {url}")
        pid = f"  {'Process ID:':<12} {server.get('pid')}"
        if server.get("server_pid") not in (None, server.get("pid")):
            pid += f" (it serves from process {server['server_pid']}, restarted on code changes)"
        typer.echo(pid)
        for name, key in (("Command", "command"), ("Folder", "folder"), ("Started", "started")):
            if server.get(key):
                typer.echo(f"  {name + ':':<12} {server[key]}")
        if open_browser:
            webbrowser.open(url)
        return
    if port is None and choice.port != DEFAULT_PORT:
        typer.echo(
            f"Port {DEFAULT_PORT} is in use, so port {choice.port} is used. "
            f"For the web dev server, set AVOC_PORT={choice.port} before "
            "`npm --prefix web run dev`."
        )
    port = choice.port
    note_start()

    if reload:
        # The server runs in a child process that is started again after each change, so it reads
        # its settings from the environment; see `reloaded_app`.
        os.environ[RELOAD_WORKSPACE] = str(workspace.resolve())
        os.environ[RELOAD_MODELS] = ",".join(model or detect_workspace_models(workspace))
        os.environ[RELOAD_DEVICE] = device
        url = f"http://127.0.0.1:{port}/"
        typer.echo(f"Open {url} (restarts when avoc's Python files change)")
        if open_browser:
            open_when_ready(port)
        # Not uvicorn's own reload: on Windows it stops the old server with Ctrl+C, which never
        # arrives when the server has no console window of its own, so it never restarted.
        # watchfiles ends the old process outright and starts a new one.
        from watchfiles import PythonFilter, run_process

        run_process(
            Path(__file__).parent,
            target=_serve_reloaded,
            args=(port,),
            watch_filter=PythonFilter(),
            callback=lambda _: typer.echo("avoc's Python files changed, restarting"),
        )
        return

    state = AppState(
        workspace,
        tuple(model) if model else detect_workspace_models(workspace),
        device=device,
        background=True,
    )
    typer.echo(
        f"{len(state.workspace.episodes)} episodes, {len(state.workspace.clips)} clips, "
        f"{state.trained['labels']} labels used for training "
        f"(on the {'GPU' if state.device == 'cuda' else 'CPU'})"
    )
    for name, reason in state.workspace.skipped.items():
        typer.echo(f"Could not load {name}: {reason}")
    if not state.workspace.episodes:
        typer.echo(
            f"No episode in the workspace can be used yet. "
            f"Add one first: uv run avoc add {workspace} VIDEO --subs SUBTITLES"
        )
    url = f"http://127.0.0.1:{port}/"
    typer.echo(f"Open {url}")
    if open_browser:
        open_when_ready(port)

    from avoc.updater import EXIT_UPDATE, UpdateManager

    server_ref: list[uvicorn.Server] = []

    def request_shutdown() -> None:
        if server_ref:
            server_ref[0].should_exit = True

    def busy_reason() -> str | None:
        if state.adding.state == "running":
            return say(
                "正在导入剧集，请等待完成后再更新",
                "An episode is being added; wait until it finishes before updating",
            )
        for job in state.jobs.all():
            if job.get("state") in ("queued", "running", "cancelling"):
                return say(
                    "有后台任务正在运行，请等待完成后再更新",
                    "A background job is running; wait until it finishes before updating",
                )
        return None

    updater = UpdateManager(busy_check=busy_reason, on_apply_exit=request_shutdown)
    asgi = create_app(state, updater=updater)
    server = uvicorn.Server(uvicorn.Config(asgi, host="127.0.0.1", port=port, log_level="warning"))
    server_ref.append(server)
    server.run()
    if updater.restart_requested:
        raise typer.Exit(EXIT_UPDATE)


@app.command("workspace")
def workspace_command(
    workspace: Annotated[Path, typer.Argument(help="Workspace folder")],
    operation: Annotated[
        str,
        typer.Argument(
            help="Read data, submit suggestions, add episodes, export, or edit confirmed labels"
        ),
    ],
    input_file: Annotated[
        Path | None, typer.Option("--input", help="A UTF-8 JSON file with the operation fields")
    ] = None,
    request_id: Annotated[
        str | None, typer.Option(help="Keep this ID when retrying the same request")
    ] = None,
    expected_revision: Annotated[
        int | None, typer.Option(help="The revision read before making changes")
    ] = None,
    confirmed: Annotated[
        bool, typer.Option(help="A person has checked this label or character change")
    ] = False,
) -> None:
    """Read and update a workspace with JSON input and output, without opening a browser."""
    import json
    from uuid import uuid4

    from avoc.agent import query
    from avoc.labels import ConflictError
    from avoc.service import WorkspaceService

    state: WorkspaceService | None = None
    try:
        fields = json.loads(input_file.read_text(encoding="utf-8")) if input_file else {}
        if not isinstance(fields, dict):
            raise ValueError("The input must be a JSON object")
        state = WorkspaceService(workspace)
        if operation in {"state", "clips", "clip", "suggestions", "jobs"}:
            result = query(state, operation, **fields)
        elif operation in {"cancel", "resume"}:
            result = getattr(state.jobs, operation)(fields["id"])
        else:
            if (
                operation
                in {
                    "label",
                    "changes",
                    "role",
                    "undo",
                    "revert",
                    "accept",
                    "edit_clip",
                    "fork_clip",
                }
                and not confirmed
            ):
                raise ValueError("A person must check this change and pass --confirmed")
            result = state.operations.execute(
                operation,
                fields,
                request_id=request_id or uuid4().hex,
                expected_revision=expected_revision,
            )
        typer.echo(json.dumps(result, ensure_ascii=False))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        typer.echo(
            json.dumps(
                {
                    "code": "revision_conflict"
                    if isinstance(exc, ConflictError)
                    else "invalid_request",
                    "detail": str(exc),
                },
                ensure_ascii=False,
            ),
            err=True,
        )
        raise typer.Exit(1) from exc
    finally:
        if state is not None:
            state.close()
