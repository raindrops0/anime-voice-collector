"""Local server: gives the web page clips, predictions and media, takes in labels, and retrains
after each label.

Listens only on 127.0.0.1. State is kept in memory. Each change is written to the label records
first, then memory is updated. If the process crashes, restarting it picks up where it left off.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from avoc.adding import clean_path
from avoc.app.ports import WORKSPACE_PATH, server_info
from avoc.contracts import (
    AddBody,
    AvatarBody,
    ChangesBody,
    ChangeView,
    ClipView,
    CommandBody,
    EditClipBody,
    ExportBody,
    ExportPreviewBody,
    ExportVizBody,
    ForgetBody,
    ForkClipBody,
    JobView,
    LabelBody,
    PairsBody,
    PickBody,
    PrefetchBody,
    PurposeBody,
    QueueBody,
    RevertBody,
    RoleBody,
    SnapshotView,
    SpokenBody,
    SubtitleDownloadBatchBody,
    SubtitleDownloadBody,
    SubtitleExtractBatchBody,
    SubtitleExtractBody,
    SubtitleKeysBody,
    SubtitleLocalBody,
    SubtitleSearchBody,
    SubtitleStylesBody,
    SubtitleWorksBody,
    SummaryView,
    UpdateSettingsBody,
    UpdateStatusView,
    WorkspacePathBody,
)
from avoc.contracts import (
    QueuedEpisode as QueuedEpisode,
)
from avoc.labels import ConflictError
from avoc.language import LANGUAGE, say
from avoc.playback import _cut_audio as _cut_audio
from avoc.project import free_export_folder as free_export_folder
from avoc.service import WorkspaceService as AppState
from avoc.stages.captions import marked_note
from avoc.updater import UpdateManager
from avoc.video import COPY_FOLDER
from avoc.workspace import detect_workspace_models

STATIC = Path(__file__).parent / "static"

RELOAD_WORKSPACE = "AVOC_RELOAD_WORKSPACE"
RELOAD_MODELS = "AVOC_RELOAD_MODELS"
RELOAD_DEVICE = "AVOC_RELOAD_DEVICE"


def reloaded_app() -> Any:
    """The app for `avoc app --reload`: uvicorn starts it afresh in a new process after each code
    change, with the workspace and models `avoc app` put in the environment."""
    models = tuple(m for m in os.environ.get(RELOAD_MODELS, "").split(",") if m)
    device = os.environ.get(RELOAD_DEVICE, "cpu")
    ws_path = Path(os.environ[RELOAD_WORKSPACE])
    return create_app(
        AppState(
            ws_path,
            models or detect_workspace_models(ws_path),
            device=device,
            background=True,
        )
    )


DEMO_OFF = (
    "/api/add",
    "/api/pick",
    "/api/show-folder",
    "/api/install-ffmpeg",
    "/api/audio-tracks",
    "/api/subtitle-styles",
    "/api/subtitles",
    "/api/export",
    "/api/update",
    "/api/workspaces",
)
"""What the online demo turns off: everything that reads or writes files on the server's disk
outside the workspace, or starts long work on it. Commands that add or export are refused in
`Operations` too."""


def _demo_off(method: str, path: str) -> bool:
    if path in ("/api/doctor", "/api/update", "/api/workspaces") or path.startswith(
        ("/api/update/", "/api/workspaces/")
    ):
        return True
    return method == "POST" and any(path == p or path.startswith(p + "/") for p in DEMO_OFF)


def _ignore_closed_connection(loop: Any, context: dict[str, Any]) -> None:
    """On Windows, asyncio prints a long ConnectionResetError traceback each time the browser
    drops a connection first (a refresh, a closed tab, a video seek). It is harmless, so it is not
    shown; every other error is printed as usual."""
    if isinstance(context.get("exception"), ConnectionResetError):
        return
    loop.default_exception_handler(context)


@contextlib.asynccontextmanager
async def _quiet_closed_connections(_app: Any) -> Any:
    import asyncio

    asyncio.get_running_loop().set_exception_handler(_ignore_closed_connection)
    yield


def create_app(
    state: AppState,
    *,
    updater: UpdateManager | None = None,
    on_apply_exit: Callable[[], None] | None = None,
) -> Any:
    from fastapi import FastAPI, HTTPException
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles
    from pydantic import ValidationError

    def _busy_reason() -> str | None:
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

    update_manager = updater or UpdateManager(busy_check=_busy_reason, on_apply_exit=on_apply_exit)

    @contextlib.asynccontextmanager
    async def lifespan(app: Any) -> Any:
        async with _quiet_closed_connections(app):
            if not state.demo:
                update_manager.check_in_background()
            try:
                yield
            finally:
                state.close()

    app = FastAPI(title="avoc", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(_request: Any, exc: Any) -> Any:
        fields = [{k: v for k, v in item.items() if k != "ctx"} for item in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={
                "code": "invalid_request",
                "detail": say("请求中的字段不正确", "The request has invalid fields"),
                "fields": fields,
            },
        )

    @app.exception_handler(ValueError)
    async def invalid_request(_request: Any, exc: ValueError) -> Any:
        if isinstance(exc, ConflictError):
            return JSONResponse(
                status_code=409, content={"code": "revision_conflict", "detail": str(exc)}
            )
        if isinstance(exc, ValidationError):
            return JSONResponse(
                status_code=422,
                content={
                    "code": "invalid_request",
                    "detail": "The request has invalid fields",
                    "fields": exc.errors(include_context=False),
                },
            )
        return JSONResponse(
            status_code=400, content={"code": "invalid_request", "detail": str(exc)}
        )

    @app.middleware("http")
    async def always_check_page_files(request: Any, call_next: Any) -> Any:
        """Answer in the page's language (see avoc.language), and make the browser check the page,
        styles and script with the server every time (an unchanged file only gets a 304). Without
        that header the browser caches by modification time for a while, so a refresh after a UI
        change may still use the old styles or script. The same for cuts and episode copies: their
        address stays the same when PICTURE_PAD changes or a copy is made again."""
        LANGUAGE.set("en" if request.headers.get("x-language") == "en" else "zh")
        path = request.url.path
        if state.demo and _demo_off(request.method, path):
            return JSONResponse(
                status_code=403,
                content={
                    "code": "demo",
                    "detail": say("试用版不能做这一步", "The demo cannot do this"),
                },
            )
        response = await call_next(request)
        if (
            path.startswith("/media/")
            and request.query_params.get("v")
            and not request.query_params.get("fresh")
        ):
            response.headers["Cache-Control"] = "private, max-age=3600"
        elif path == "/" or path.startswith(("/static/", "/media/", "/episode-media/")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def clips_where(keep: Any) -> list[dict[str, Any]]:
        return [state.view(c) for c in state.workspace.clips if keep(c)]

    from avoc.agent import router

    app.include_router(router(state))

    @app.post("/api/commands")
    def post_command(body: CommandBody) -> dict[str, Any]:
        return state.operations.execute(
            body.operation,
            body.payload,
            request_id=body.request_id,
            expected_revision=body.expected_revision,
        )

    @app.get("/api/jobs/{job}", response_model=JobView)
    def read_job(job: str) -> dict[str, Any]:
        return state.jobs.get(job)

    @app.post("/api/jobs/{job}/cancel", response_model=JobView)
    def cancel_job(job: str) -> dict[str, Any]:
        return state.jobs.cancel(job)

    @app.post("/api/jobs/{job}/resume", response_model=JobView)
    def resume_job(job: str) -> dict[str, Any]:
        return state.jobs.resume(job)

    @app.get(WORKSPACE_PATH)
    def read_workspace() -> dict[str, Any]:
        """Which workspace this server shows and who started it, so a second `avoc app` can tell
        whether the same workspace is already open on a port. No lock: it must answer even while
        the app is busy."""
        return server_info(state.workspace.root)

    @app.get("/api/update", response_model=UpdateStatusView)
    def read_update() -> dict[str, Any]:
        return update_manager.status()

    @app.post("/api/update/check", response_model=UpdateStatusView)
    def post_update_check() -> dict[str, Any]:
        return update_manager.check(force=True)

    @app.post("/api/update/settings", response_model=UpdateStatusView)
    def post_update_settings(body: UpdateSettingsBody) -> dict[str, Any]:
        return update_manager.update_settings(
            channel=body.channel,
            mirror=body.mirror,
            auto_check=body.auto_check,
            skipped_version=body.skipped_version,
            clear_skipped=body.clear_skipped,
        )

    @app.post("/api/update/install", response_model=UpdateStatusView)
    def post_update_install() -> dict[str, Any]:
        return update_manager.start_install()

    @app.get("/api/revision")
    def read_revision() -> dict[str, int]:
        from avoc.storage import connect

        db = connect(state.store.path)
        try:
            return {
                "revision": db.execute("SELECT revision FROM state WHERE singleton=1").fetchone()[0]
            }
        finally:
            db.close()

    @app.get("/api/snapshot", response_model=SnapshotView)
    def read_snapshot() -> dict[str, Any]:
        with state.lock:
            summary = state.summary()
            return {"state": summary, "clips": [state.view(c) for c in state.workspace.clips]}

    @app.get("/api/workspaces")
    def get_workspaces() -> list[dict[str, Any]]:
        from avoc.workspaces import list_workspaces

        with state.lock:
            active_root = state.workspace.root
        return list_workspaces(active_root)

    @app.post("/api/workspaces/switch", response_model=SummaryView)
    def post_switch_workspace(body: WorkspacePathBody) -> dict[str, Any]:
        if not body.path.strip():
            raise ValueError(say("请提供工作区路径", "Please provide a workspace path"))
        return state.switch_workspace(clean_path(body.path))

    @app.post("/api/workspaces/forget")
    def post_forget_workspace(body: WorkspacePathBody) -> list[dict[str, Any]]:
        from avoc.workspaces import forget_workspace, list_workspaces

        if not body.path.strip():
            raise ValueError(say("请提供工作区路径", "Please provide a workspace path"))
        forget_workspace(str(clean_path(body.path)))
        with state.lock:
            active_root = state.workspace.root
        return list_workspaces(active_root)

    @app.get("/api/state", response_model=SummaryView)
    def read_state() -> dict[str, Any]:
        with state.lock:
            return state.summary()

    @app.get("/api/clips", response_model=list[ClipView], response_model_exclude_unset=True)
    def read_clips(
        episode: str | None = None, role: str | None = None, maybe: bool = False
    ) -> list[dict[str, Any]]:
        with state.lock:
            state.retrain_if_changed()
            if role is not None:
                return state.role_clips(role, only_maybe=maybe)
            return clips_where(lambda c: episode is None or c.episode == episode)

    @app.get("/api/groups")
    def read_groups(
        episode: str | None = None, include_other: bool = False
    ) -> list[dict[str, Any]]:
        with state.lock:
            state.retrain_if_changed()
            return state.groups(episode, include_other=include_other)

    @app.get("/api/active")
    def read_active(limit: int = 30, episode: str | None = None) -> list[dict[str, Any]]:
        with state.lock:
            state.retrain_if_changed()
            return state.active_queue(limit=max(1, min(limit, 200)), episode=episode)

    @app.get("/api/references")
    def read_references(name: str) -> list[dict[str, Any]]:
        with state.lock:
            state.retrain_if_changed()
            return state.references(name)

    @app.post("/api/label", response_model=ChangeView, response_model_exclude_unset=True)
    def post_label(body: LabelBody) -> dict[str, Any]:
        return state.operations.execute("label", body.model_dump())

    @app.post("/api/changes", response_model=ChangeView, response_model_exclude_unset=True)
    def post_changes(body: ChangesBody) -> dict[str, Any]:
        return state.operations.execute("changes", body.model_dump())

    @app.post("/api/undo", response_model=ChangeView, response_model_exclude_unset=True)
    def post_undo() -> dict[str, Any]:
        return state.operations.execute("undo", {})

    @app.post("/api/revert", response_model=ChangeView, response_model_exclude_unset=True)
    def post_revert(body: RevertBody) -> dict[str, Any]:
        return state.operations.execute("revert", body.model_dump())

    @app.post("/api/clip/edit")
    def post_clip_edit(body: EditClipBody) -> dict[str, Any]:
        return state.operations.execute("edit_clip", body.model_dump())

    @app.post("/api/clip/fork")
    def post_clip_fork(body: ForkClipBody) -> dict[str, Any]:
        return state.operations.execute("fork_clip", body.model_dump())

    @app.get("/api/clip/{clip_id}/waveform")
    def read_clip_waveform(clip_id: str, pad: float = 2.0, bins: int = 200) -> dict[str, Any]:
        try:
            return state.playback.waveform(clip_id, pad=pad, bins=bins)
        except KeyError as exc:
            raise HTTPException(404, say("找不到片段", "clip not found")) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/history")
    def read_history(before: int | None = None, limit: int = 50) -> dict[str, Any]:
        """The newest steps first. Each names its first line's text, so it can be recognized."""
        with state.lock:
            state.retrain_if_changed()
            entries = state.store.history(limit + 1, before)
            for entry in entries:
                clip = state.workspace.by_id.get(entry["first"] or "")
                entry["text"] = clip.text if clip else None
                entry["episode"] = clip.episode if clip else None
            return {"entries": entries[:limit], "more": len(entries) > limit}

    @app.post("/api/roles", response_model=ChangeView, response_model_exclude_unset=True)
    def post_role(body: RoleBody) -> dict[str, Any]:
        return state.operations.execute("role", body.model_dump())

    @app.post("/api/roles/avatar")
    def post_avatar(body: AvatarBody) -> dict[str, Any]:
        try:
            with state.lock:
                state.save_avatar(body.name, body.image)
                return state.summary()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/export-preview")
    def post_export_preview(body: ExportPreviewBody) -> dict[str, Any]:
        with state.lock:
            return state.preview_export(
                body.roles, body.include_auto, body.min_purity, form=body.form
            )

    @app.post("/api/export-viz")
    def post_export_viz(body: ExportVizBody) -> dict[str, Any]:
        with state.lock:
            return state.export_viz(body.roles)

    @app.post("/api/export")
    def post_export(body: ExportBody) -> dict[str, Any]:
        try:
            return state.export(
                body.roles,
                body.include_auto,
                body.form,
                clean_path(body.out),
                min_purity=body.min_purity,
                sample_rate=body.sample_rate,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/purpose")
    def post_purpose(body: PurposeBody) -> dict[str, Any]:
        try:
            with state.lock:
                state.set_purpose(body.purpose)
                return state.summary()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/spoken-language")
    def post_spoken_language(body: SpokenBody) -> dict[str, Any]:
        try:
            with state.lock:
                state.set_spoken(body.episode, body.language)
                return state.summary()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/audio-tracks")
    def post_audio_tracks(body: SubtitleStylesBody) -> dict[str, Any]:
        """The audio tracks of a video, and the one `avoc add` would take with no language given,
        so the add form can show them."""
        from dataclasses import asdict

        from avoc.audio import audio_tracks, can_read
        from avoc.pipeline import choose_track
        from avoc.stages.text_language import from_tag

        path = clean_path(body.path)
        if not path.is_file():
            raise HTTPException(400, say(f"找不到视频：{path}", f"cannot find the video: {path}"))
        try:
            tracks = audio_tracks(path)
            if not tracks and not can_read(path):
                raise HTTPException(
                    400,
                    say(
                        "FFmpeg 读不了这个文件，它是视频吗",
                        "FFmpeg cannot read this file. Is it a video?",
                    ),
                )
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not tracks:
            return {"tracks": [], "number": None, "language": None, "from": None}
        number, language, how = choose_track(tracks, None)
        return {
            "tracks": [{**asdict(t), "language": from_tag(t.tag)} for t in tracks],
            "number": number,
            "language": language,
            "from": how,
        }

    @app.get("/api/doctor")
    def read_doctor() -> list[dict[str, Any]]:
        from dataclasses import asdict

        from avoc.doctor import checks

        return [asdict(c) for c in checks(state.workspace.root.resolve())]

    installing = threading.Lock()

    @app.post("/api/install-ffmpeg")
    def post_install_ffmpeg() -> dict[str, Any]:
        """Install FFmpeg with Scoop, and Scoop first when missing; takes a few minutes."""
        from avoc.doctor import install_ffmpeg

        if not installing.acquire(blocking=False):
            raise HTTPException(409, say("已经在装了", "already installing"))
        try:
            ok, output = install_ffmpeg()
        finally:
            installing.release()
        return {"ok": ok, "output": output}

    @app.get("/api/add")
    def read_adding() -> dict[str, Any]:
        return state.adding.status()

    @app.post("/api/add")
    def post_add(body: AddBody) -> dict[str, Any]:
        try:
            if body.resume:
                return state.adding.carry_on(body.resume)
            if not body.video.strip() or not body.subtitles.strip():
                raise ValueError(
                    say("视频和字幕都要填", "both the video and the subtitles are needed")
                )
            shown = clean_path(body.display_subtitles) if body.display_subtitles.strip() else None
            vocals = clean_path(body.vocals) if body.vocals.strip() else None
            name = body.name.strip() or None
            if name and name in state.workspace.episodes:
                raise ValueError(
                    say(
                        f"已经有一集叫 {name}，换个名字",
                        f"there is already an episode named {name}; choose another name",
                    )
                )
            return state.adding.start(
                clean_path(body.video),
                clean_path(body.subtitles),
                body.offset,
                name=name,
                styles=body.styles,
                spoken=body.spoken or None,
                display_subtitles=shown,
                vocals=vocals,
                skip_separation=body.skip_separation,
                move_vocals=body.move_vocals,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/add/queue")
    def post_add_queue(body: QueueBody) -> dict[str, Any]:
        try:
            if body.resume:
                return state.adding.carry_on_all(body.resume)
            with state.lock:
                taken = [
                    e.name.strip()
                    for e in body.episodes
                    if e.name.strip() in state.workspace.episodes
                ]
            if taken:
                raise ValueError(
                    say(
                        f"这些集名已经有了：{'、'.join(taken)}",
                        f"these names are taken already: {', '.join(taken)}",
                    )
                )
            return state.adding.enqueue(
                [
                    {
                        "name": e.name.strip(),
                        "video": clean_path(e.video),
                        "subtitles": clean_path(e.subtitles),
                        "display_subtitles": clean_path(e.display_subtitles)
                        if e.display_subtitles.strip()
                        else None,
                        "vocals": clean_path(e.vocals) if e.vocals.strip() else None,
                    }
                    for e in body.episodes
                ],
                body.offset,
                body.styles,
                body.spoken or None,
                skip_separation=body.skip_separation,
                move_vocals=body.move_vocals,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/add/pairs")
    def post_add_pairs(body: PairsBody) -> dict[str, Any]:
        """The videos and subtitles (and optional vocals) in folders, paired by episode number."""
        from avoc.batch import pair

        try:
            return pair(body.videos, body.subtitles, body.display_subtitles, body.vocals)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/subtitle-styles")
    def post_subtitle_styles(body: SubtitleStylesBody) -> dict[str, Any]:
        """The styles in a subtitle file and the ones picked as dialogue, so the person can check
        and change them before adding the episode."""
        from avoc.stages.subtitle import describe_styles
        from avoc.stages.text_subtitle import style_languages, subtitle_languages

        path = clean_path(body.path)
        try:
            if not path.is_file():
                raise ValueError(
                    say(f"找不到字幕文件：{path}", f"cannot find the subtitles: {path}")
                )
            found = describe_styles(path)
            languages = subtitle_languages(path, found["picked"] or None)
            by_style = style_languages(path, [s["name"] for s in found["styles"]] or None)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            **found,
            "marked": marked_note(found["marked"]) if found["marked"] else None,
            "languages": list(languages),
            "style_languages": by_style,
        }

    @app.post("/api/subtitles/local")
    def post_subtitles_local(body: SubtitleLocalBody) -> dict[str, Any]:
        """Inspect a video file or folder for filename/folder title clues, local subtitles and
        embedded subtitle tracks, plus the workspace's remembered show and saved API key status."""
        from dataclasses import asdict

        from avoc.subtitle_finder import (
            embedded_subtitle_tracks,
            folder_subtitles,
            key_status,
            parse_video_clues,
            read_remembered_work,
            sibling_subtitles,
        )

        raw = body.path.strip()
        path = clean_path(raw) if raw else None
        if path is not None and path.is_dir():
            info = folder_subtitles(path)
            return {
                "clues": asdict(info["clues"]),
                "siblings": [],
                "folders": info["folders"],
                "embedded": info["embedded"],
                "video_count": info["video_count"],
                "remembered_work": read_remembered_work(state.workspace.labels_dir),
                "keys": key_status(),
            }
        clues = asdict(parse_video_clues(raw))
        is_file = path is not None and path.is_file()
        return {
            "clues": clues,
            "siblings": sibling_subtitles(path) if is_file else [],
            "folders": [],
            "embedded": embedded_subtitle_tracks(path) if is_file else [],
            "video_count": 1 if is_file else 0,
            "remembered_work": read_remembered_work(state.workspace.labels_dir),
            "keys": key_status(),
        }

    @app.post("/api/subtitles/extract")
    def post_subtitles_extract(body: SubtitleExtractBody) -> dict[str, Any]:
        """Extract one embedded text subtitle track from a video into workspace/subtitles."""
        from avoc.subtitle_finder import extract_embedded_subtitle

        try:
            out = extract_embedded_subtitle(
                clean_path(body.video), body.track, state.workspace.root / "subtitles"
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"path": str(out)}

    @app.post("/api/subtitles/extract-batch")
    def post_subtitles_extract_batch(body: SubtitleExtractBatchBody) -> dict[str, Any]:
        """Extract one embedded text subtitle track from all videos in a folder."""
        from avoc.subtitle_finder import extract_embedded_subtitles_batch

        try:
            return extract_embedded_subtitles_batch(
                clean_path(body.folder), body.track, state.workspace.root / "subtitles"
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/subtitles/works")
    def post_subtitles_works(body: SubtitleWorksBody) -> dict[str, Any]:
        """Look up official anime / show titles on Bangumi and AniList."""
        from avoc.subtitle_finder import search_works

        works = search_works(body.query, extra_queries=body.extra_queries, season=body.season)
        return {"works": works}

    @app.post("/api/subtitles/search")
    def post_subtitles_search(body: SubtitleSearchBody) -> dict[str, Any]:
        """Search configured online subtitle providers and return pre-filled site links."""
        from avoc.subtitle_finder import save_remembered_work, search_online_subtitles

        if body.remember and body.work:
            save_remembered_work(state.workspace.labels_dir, body.work)
        return search_online_subtitles(
            work=body.work,
            queries=body.queries,
            episode=body.episode,
            role=body.role,
        )

    @app.post("/api/subtitles/download")
    def post_subtitles_download(body: SubtitleDownloadBody) -> dict[str, Any]:
        """Download one subtitle file (or unpack a zip) into workspace/subtitles."""
        from avoc.subtitle_finder import download_subtitle, save_remembered_work

        try:
            out = download_subtitle(
                url=body.url,
                name=body.name,
                dest_dir=state.workspace.root / "subtitles",
                episode=body.episode,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.work:
            save_remembered_work(state.workspace.labels_dir, body.work)
        return {"path": str(out)}

    @app.post("/api/subtitles/download-batch")
    def post_subtitles_download_batch(body: SubtitleDownloadBatchBody) -> dict[str, Any]:
        """Download one or more online subtitles (or unpack zip packs) into a subfolder under
        workspace/subtitles for batch import."""
        from avoc.subtitle_finder import download_subtitles_batch, save_remembered_work

        try:
            res = download_subtitles_batch(
                items=[{"url": item.url, "name": item.name} for item in body.items],
                dest_dir=state.workspace.root / "subtitles",
                folder_name=body.folder_name,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.work:
            save_remembered_work(state.workspace.labels_dir, body.work)
        return res

    @app.post("/api/subtitles/keys")
    def post_subtitles_keys(body: SubtitleKeysBody) -> dict[str, Any]:
        """Save or clear personal subtitle provider API keys in the user's config folder."""
        from avoc.subtitle_finder import save_keys

        return {"keys": save_keys(jimaku=body.jimaku, assrt=body.assrt)}

    @app.post("/api/pick")
    def post_pick(body: PickBody) -> dict[str, Any]:
        """Open the system's file window on this machine and wait for the person (see picker)."""
        from avoc.app.picker import pick, start_folder

        try:
            return {"path": pick(body.kind, start_folder(body.current, Path.cwd()))}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/show-folder")
    def post_show_folder(body: SubtitleStylesBody) -> dict[str, Any]:
        """Open a folder, such as the export just written, in the file manager on this machine."""
        from avoc.app.picker import show_folder

        try:
            show_folder(clean_path(body.path))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {}

    @app.post("/api/add/stop")
    def post_add_stop() -> dict[str, Any]:
        return state.adding.stop()

    @app.post("/api/add/forget")
    def post_add_forget(body: ForgetBody) -> dict[str, Any]:
        try:
            state.adding.forget(body.episode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        with state.lock:
            return state.summary()

    # The avatar route must come before /media/{kind}/{clip_id}, or "avatar" would be
    # taken as a kind.
    @app.get("/media/avatar/{file}")
    def read_avatar(file: str) -> Any:
        path = state.workspace.labels_dir / "avatars" / file
        if not re.fullmatch(r"[0-9a-f]{16}\.(jpg|png)", file) or not path.exists():
            raise HTTPException(404)
        return FileResponse(path)

    @app.get("/media/{kind}/{clip_id}")
    def read_media(kind: str, clip_id: str, context: int = 0, fresh: int = 0) -> Any:
        clip_id = clip_id.rsplit(".", 1)[0]
        if kind not in ("audio", "video"):
            raise HTTPException(404, say("不支持的媒体类型", "unsupported media type"))
        try:
            return FileResponse(state.media(kind, clip_id, context, fresh=bool(fresh)))
        except KeyError as exc:
            raise HTTPException(
                404,
                say(
                    "找不到该片段，请刷新页面重试。", "clip not found; refresh the page and retry."
                ),
            ) from exc
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(500, str(exc)) from exc

    @app.post("/api/prefetch")
    def post_prefetch(body: PrefetchBody) -> dict[str, Any]:
        """The web page calls this when the person sees a line. In the background, clips from one
        minute before and after are cut first."""
        try:
            queued = state.prefetch(body.clip)
            return {
                "queued": queued,
                "player": state.player(state.workspace.by_id[body.clip].episode),
            }
        except KeyError as exc:
            raise HTTPException(404) from exc

    @app.get("/episode-media/{episode}/{kind}")
    def read_episode_media(episode: str, kind: str) -> Any:
        """The whole-episode copy: `video` (picture only), `vocals` or `original` (sound)."""
        meta = state.workspace.episodes.get(episode)
        if meta is None or kind not in ("video", "vocals", "original"):
            raise HTTPException(
                404, say("找不到该剧集或请求的媒体轨道。", "episode or media track not found.")
            )
        if not state.player(episode)["ready"]:
            raise HTTPException(
                404,
                say(
                    "该集的整集播放副本尚未生成，暂时使用单句切片播放。",
                    "this episode's whole-episode copy is not ready yet; using per-clip playback.",
                ),
            )
        name = "video.mp4" if kind == "video" else f"{kind}.m4a"
        path = Path(meta["directory"]) / "app_media" / COPY_FOLDER / name
        if not path.is_file():
            raise HTTPException(
                404,
                say(
                    f"缺少整集播放文件（{name}），可能该集未关联对应音视频轨道。",
                    f"whole-episode media file ({name}) is missing; "
                    "the episode may lack that track.",
                ),
            )
        return FileResponse(path)

    @app.get("/favicon.ico")
    def favicon() -> Any:
        return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")

    @app.get("/")
    def index() -> Any:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
