# Roadmap

This page describes who the tool is for and planned user-facing improvements. Current commands and features are documented in [the docs index](index.md#features). These plans may change.

## Who it is for

The tool is mainly for people collecting clean lines of one character to train a voice model, such as GPT-SoVITS, RVC, Fish Speech, CosyVoice, or F5-TTS. It also helps people find a character's dialogue across episodes.

## Direction

Make collecting and checking a character's lines take less manual work while keeping the person in control of the dataset.

## Labeling interface

The app has four views: Groups, Scenes, Characters and Export. See [the feature pages](index.md#features) for their controls and [UI_DESIGN.md](UI_DESIGN.md) for interface conventions.

Planned improvements:

- Update groups automatically without interrupting the current selection.
- Allow changing what the voices are for after episodes have been added.
- Open the lines belonging to a step directly from the history panel.
- Provide a panel for finding and switching workspaces.

## Export and dataset checks

- Add export templates for more voice-training tools (such as Fish Speech, CosyVoice, F5-TTS, IndexTTS, and Hugging Face dataset metadata) with optional resampling.
- Add a pre-export dataset check summarizing total duration, clip length spread, audio clipping, silence balance, and possible speaker outliers.

## Audio and speaker accuracy

- Add context-aware dialogue attribution across neighboring lines and non-Japanese languages to improve accuracy on shows with many similar voices.
- Add optional recovery of a target character's voice from overlapping speech instead of discarding every two-speaker line.

## Performance and reliability

- Speed up full-season imports by overlapping video and audio preparation with GPU vocal separation.
- Make first-run model downloads more resilient with resume support, mirror options, and offline verification.

## Platforms

Only Windows has been tested. Linux and macOS have installation support, and testing them is planned alongside automated browser tests. Runtime requirements are in [TOOLS.md](TOOLS.md#runtime-requirements).
