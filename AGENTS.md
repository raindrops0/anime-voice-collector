# anime-voice-collector

Collects an anime character's lines, one character at a time. For the project overview, see `README.md`.

## Before you start

**First principles is the only design criterion.** Any module, algorithm, cache format, or interface flow may be redesigned from scratch when the math, physics, or real workspace measurements show a cleaner or stronger solution; legacy patches carry no veto power.

When `private/docs/DECISIONS.md` is available, read it before changing an approach. **Do not reopen a ruled-out path** without new data. Private implementation notes and experiments are indexed in `private/docs/index.md`; keep them out of public docs. A public checkout does not need these files.

Other docs are found through `docs/index.md`. That page also says what each doc covers and what it does not, and how to maintain them. **One fact is written in one place only. Elsewhere, only a link.** Before changing `web/`, read `docs/UI_DESIGN.md` and `docs/CONTRIBUTING.md#common-web-pitfalls`.

## Language

Use plain, easy words. **Do not invent abbreviations, and do not use jargon.** Docs, code comments and CLI output are written in plain English with no jargon. The web app has Chinese and English versions. Use the terms in the glossary in `docs/HOW_IT_WORKS.md`. When a borrowed metric name first appears, explain in one sentence what it measures.

## Checks

```powershell
uv run ruff check .
uv run ruff format --check .
uvx ty@1.4.0 check src
uv run pytest -q
npm --prefix web run check                       # web app: lint, layout, types, tests
npm --prefix web run build                       # after changing web/; commit src/avoc/app/static too
lychee --offline --include-fragments --no-progress AGENTS.md docs   # after changing docs
```
