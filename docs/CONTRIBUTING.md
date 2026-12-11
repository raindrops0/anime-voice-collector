# Contributing

Thanks for helping. Start with [docs/index.md](index.md): it lists every doc and what each one covers. Include the problem and relevant validation when proposing a change.

## Python side

Install [uv](https://docs.astral.sh/uv/) and FFmpeg, then `uv sync --locked`. Before sending a change, run:

```bash
uv run ruff check .
uv run ruff format --check .
uvx ty@0.0.91 check src
uv run pytest -q
```

The type checker is [ty](https://github.com/astral-sh/ty). It is not a project dependency, so `uvx` runs it on the fly, at the version CI uses. Changing only Python needs no Node, except when [shared interface types](#shared-interface-types) change.

## Web app

The labeling app is React and TypeScript, built with Vite, styled with Tailwind CSS and shadcn/ui components. The source is in `web/`. The built files in `src/avoc/app/static/` are committed, so people who only install the tool never need Node. Do not edit the built files by hand.

Set up once: install Node (the current long-term-support version), then

```bash
npm --prefix web ci
```

Day to day, run two terminals:

```bash
uv run avoc app WORKSPACE --no-open --reload
```

```bash
npm --prefix web run dev
```

Open the address Vite prints (it ends in `/static/`). Edits in `web/` show up in the page right away; requests to `/api` and `/media` go to the running `avoc app` on port 8765. If 8765 was taken, `avoc app` moves to another port and says so; then start Vite with that port in `AVOC_PORT` (in PowerShell, `$env:AVOC_PORT = 8766` first), or the page shows the workspace on 8765 instead. `--reload` restarts that server whenever a Python file in `src/avoc/` changes (it watches with watchfiles, from the dev dependency group). Each restart loads the workspace again, takes a few seconds, and stops an episode being added, so it is for development only.

Before committing a change in `web/`:

```bash
npm --prefix web run check
npm --prefix web run build
```

`check` runs oxlint (finds likely mistakes), Prettier (code layout; `npm --prefix web run format` fixes it), the type check and the tests. `build` writes `src/avoc/app/static/`; commit those files with your change. CI builds again and fails if they differ from the source.

If two branches both changed the built files, git shows a conflict there. Take either side, run `npm --prefix web run build`, and commit the result.

Browser tests open the real page in your installed Chrome, against a small made-up workspace, and click through it (Playwright). They need uv too, which starts the server for them. Run them after a change to how the page looks or works:

```bash
npm --prefix web run e2e
```

Style with Tailwind classes in the markup; there is no hand-written stylesheet. Use only the theme's color names (`bg-muted`, `text-success` and so on, set in `web/src/index.css`), never fixed colors. Before writing a new widget, look in `web/src/components/` for a shared one (`Choice`, `Chip`, `Tip`, `Note`…). To add a shadcn component:

```bash
npx --prefix web shadcn@latest add COMPONENT -c web
```

It is copied into `web/src/components/ui/`, where it can be changed like any other file; say so in a comment at the top when you do.

### Common web pitfalls

Past changes ran into a few recurring traps. Check these before finishing a web change:

- **Dialog grid overflow**: `DialogContent` uses CSS Grid, whose default single column expands to fit long unbreakable lines. Keep `grid-cols-[minmax(0,1fr)]` on `DialogContent`, put `min-w-0` on containers around shortened text, and put `shrink-0` on adjacent buttons, or long file names will push buttons off the right edge.
- **Edits, undo and derived data**: Route every user edit through `Operations` and `LabelStore` batch history so Undo (`Z`) and History stay complete. When clip boundaries change, clear playback and waveform caches and recompute derived voiceprints, low-quality features and overlap flags. Only send fields the person actually changed (for example, do not submit `text` when only trimming start/end, or a translated episode's display text will overwrite the missing spoken text and clear its warning).
- **Revision races and toast overwrites**: Background work (such as an episode finishing import) bumps the workspace revision. Only accept `/api/state` responses whose revision is at least the current one, automatically refresh and retry non-undo actions on `409 revision_conflict`, and never share the same toast ID between background notices and error messages.
- **Audio playback at faster speeds in Chromium**: Keep preloading the next few vocal WAV cuts even after the whole-episode video is ready, wait for `HAVE_ENOUGH_DATA` before starting playback when `playbackRate !== 1` (starting earlier causes crackling or drops the opening syllables), and snap the playhead to the clip's end on `ended` (at 2x speed, Chromium's `currentTime` stops 0.1–0.2 s short of the true end).
- **Tests without FFmpeg**: CI runners do not always have FFmpeg installed. Unit tests for import or preparation paths should mock external audio/video tool calls where FFmpeg is not the thing under test.

## Pictures and videos

No pictures, GIFs or videos are committed, so `git clone` stays small. Upload them as attachments to a comment on the GitHub issue for media, and link to their addresses from the Markdown.

The demo GIF at the top of the README is recorded by a script, so it can be made again after the interface changes: [web/demo/demo.spec.ts](../web/demo/demo.spec.ts) says how.

## Online demo

The [online demo](https://raindrops0.github.io/avoc-online-demo/) runs in a small container, built from [raindrops0/avoc-online-demo](https://github.com/raindrops0/avoc-online-demo). The READMEs link to its waiting page ([scripts/demo/deploy/docs/index.html](../scripts/demo/deploy/docs/index.html), on GitHub Pages from that repository's `docs/`), which wakes the sleeping server and opens the demo when it is ready: every visitor labels their own copy of two short made-up Japanese episodes; adding episodes and exporting are turned off. Only adding episodes needs a graphics card, so the server runs without torch on a tenth of a CPU and in about 150 MB of memory, which fits a free web service on [Render](https://render.com) (a host that runs containers; it sleeps after 15 minutes without visitors and takes about a minute to wake). To make it again:

1. Start the [VOICEVOX engine](https://github.com/VOICEVOX/voicevox_engine/releases) on port 50021, then run `uv run python scripts/demo/make_episodes.py data/demo-episodes`. It reads [scripts/demo/script.json](../scripts/demo/script.json) aloud, lays a little music under it, and writes a video (a waveform) and Japanese subtitles for each episode. To show a picture for each line instead, make the pictures from the prompts that [make_pictures_prompts.py](../scripts/demo/make_pictures_prompts.py) writes from [pictures.json](../scripts/demo/pictures.json), then run [add_pictures.py](../scripts/demo/add_pictures.py); the demo has them for ep01 only.
2. Add both to a new workspace with `avoc add` (`--offset 0 --spoken ja`), then run `avoc quality` on it.
3. Run `uv run python scripts/demo/make_deploy.py WORKSPACE OUT`. `OUT` gets the [Dockerfile and README](../scripts/demo/deploy/), the workspace packed as a template with every line's vocals cut and the low-quality hint's starter weights, and a wheel of avoc. Whatever can be made ahead is, so the server only does what a visitor's clicks need: right after it starts, it labels a throwaway copy once (the first training loads its libraries) and keeps one fresh copy ready for the next visitor. Try it with `uv run python -m avoc.app.demo serve OUT/template`.
4. Push `OUT` to the git repository the host builds from. Once `OUT` is a clone of it, run step 3 on it again to update: everything but `.git` is replaced, so its history, remote and the account it commits as stay. On Render, a web service on that repository (added as a public Git repository, region Singapore) with the Docker language and the Free instance type builds the Dockerfile; Render sets `PORT` itself. A public repository is not deployed again on its own: after a push, choose Manual Deploy, then Deploy latest commit.

The voices' terms ask for a credit, such as "VOICEVOX:ずんだもん". The page and the deploy README give it; keep it when changing either.

## README

The README comes in English (`README.md`) and Simplified Chinese (`README.zh.md`). When you change one, change the other in the same commit. The same holds for the guide pages in `docs/guide/` and their `.zh.md` copies. The other docs are in English only.

## Releases

A release is the Windows download described in [Install](guide/install.md). Day-to-day work happens on `dev`; `main` receives one squashed commit per release. To make a release:

1. Finish the changes on `dev` and run the Python, web (`check` and `build`) and doc checks.
2. Set `version` in `pyproject.toml` and `__version__` in `src/avoc/__init__.py`, run `uv lock` to update `uv.lock`, commit and push `dev`, and wait for CI (and the `dev` release-zip check) to pass.
3. Once `dev` is green, squash `dev` into `main` as a single release commit (`git checkout main`, `git merge --squash dev`, commit with a `Version X.Y.Z: ...` message), create a matching tag such as `v0.2.1` on `main`, and push `main` and the tag.
4. Wait for the [release workflow](../.github/workflows/release.yml) to build the zip with [make_zip.ps1](../scripts/release/make_zip.ps1), install it once to check it, and attach it to a draft release.
5. Update the draft release with bilingual (English and Simplified Chinese) release notes, review it, and publish it.

A push to `dev` or a pull request that changes `scripts/release/`, the workflow, `pyproject.toml` or `uv.lock` runs the same build and check, and keeps the zip for 7 days under the run's artifacts. To try the zip first, run `pwsh scripts/release/make_zip.ps1`, which packages the last commit (`-Ref (git write-tree)` packages what is staged), unzip it to an empty folder and double-click `start.bat`. The uv inside the zip is the version set in the workflow, and the uv on `PATH` when run by hand.

## Text in the web app

Both languages are written side by side as `tr(Chinese, English)` where the text is used. Use the terms in the [glossary](HOW_IT_WORKS.md#glossary), and follow the design rules in [docs/UI_DESIGN.md](UI_DESIGN.md).


## Shared interface types

After changing the main answer models in `src/avoc/contracts.py`, run `uv run python scripts/generate_contracts.py`, then format `web/src/generated.ts` with the web app's formatter. Commit that file and rebuild the front end. CI runs `uv run python scripts/generate_contracts.py --check` so Python and TypeScript cannot silently disagree. Business operations belong in `operations.py` and `service.py`; HTTP routes and command-line parsing call them rather than implementing their own label rules.
