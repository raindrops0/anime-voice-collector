"""Which language subtitle text is in, worked out from its letters by fixed rules, and which
language an audio track is tagged with.

Exported text must be in the language spoken in the video. Subtitles come
in that language, in a translation, or in both at once: bilingual files put the two languages on two
lines of one entry, or in two styles. So the language is decided line by line:

- Two or more kana mean Japanese, two or more Hangul mean Korean. One alone is not enough, because
  Chinese subtitles sometimes borrow の as decoration.
- Any other line (Chinese characters only, Latin letters, digits) follows the language most common
  at its place in the file: its style, and its line number within the entry. Japanese lines with
  no kana, such as ６連勝 or 押忍！, are 2% to 3% of our four Japanese sources, and they sit among
  Japanese lines.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence

from avoc.language import Words

LANGUAGES: dict[str, Words] = {
    "ja": Words("日语", "Japanese"),
    "zh": Words("中文", "Chinese"),
    "en": Words("英语", "English"),
    "ko": Words("韩语", "Korean"),
}
"""The languages the training formats take, as codes and as names for the person."""

ASSUMED = "ja"
"""The spoken language when nothing says otherwise: this is a tool for anime."""

KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
HAN = re.compile(r"[一-鿿㐀-䶿々]")
LATIN = re.compile(r"[A-Za-zÀ-ɏ]")

NOT_A_SYLLABLE = set("ぁぃぅぇぉっゃゅょゎゕゖァィゥェォッャュョヮヵヶ")
"""Small kana join the kana before them into one sound (きょ is "kyo"), and っ is a pause."""

LATIN_VOWELS = re.compile(r"[aeiouyAEIOUYà-ÿÀ-ß]+")
DIGIT = re.compile(r"[0-9０-９]")

KANJI_SYLLABLES = 2
"""A kanji in Japanese is counted as this many syllables, since its reading is not looked up: 何
(nani), 僕 (boku) and 上 (ue) are two."""


def syllables(text: str, language: str) -> int:
    """About how many syllables `text` takes to say, by fixed rules: a kana (but see
    `NOT_A_SYLLABLE`), a Hangul block, a Chinese character, a digit and a run of Latin vowels are
    one each; ー and punctuation are none. Japanese kanji are `KANJI_SYLLABLES`."""
    kana = sum(ch not in NOT_A_SYLLABLE for ch in KANA.findall(text))
    han = len(HAN.findall(text)) * (KANJI_SYLLABLES if language == "ja" else 1)
    hangul = len(re.findall(r"[가-힣]", text))
    return kana + han + hangul + len(LATIN_VOWELS.findall(text)) + len(DIGIT.findall(text))


MIN_SHARE = 0.3
"""A place in the file is Japanese (or Korean) when at least this share of its lines are clearly
Japanese (or Korean). In our Japanese subtitles it was 97%, in our Chinese ones 0%."""

PURE_SHARE = 0.75
"""Above this clear-language share, a place is monolingual Japanese (or Korean) so its few
kanji-only or ASCII lines inherit that language. Between `MIXED_MIN_SHARE` and `PURE_SHARE`
(with at least `MIXED_MIN_LINES` lines), the same style holds two languages as separate events."""

MIXED_MIN_SHARE = 0.2
MIXED_MIN_LINES = 10

IN_FILE = 0.3
"""A subtitle file counts as having a language when at least this share of its lines are in it.
A bilingual file has about half in each."""

TRACK_TAGS = {
    "ja": "ja", "jpn": "ja", "jp": "ja",
    "zh": "zh", "chi": "zh", "zho": "zh", "cmn": "zh", "chs": "zh", "cht": "zh",
    "en": "en", "eng": "en",
    "ko": "ko", "kor": "ko",
}  # fmt: skip
"""Language tags of audio tracks in video files (mostly ISO 639-2, as Matroska writes them)."""


def name_of(code: str) -> str:
    words = LANGUAGES.get(code)
    return str(words) if words else code


def from_tag(tag: str | None) -> str | None:
    """The language of an audio track's tag. None for no tag, `und`, or a language not listed."""
    return TRACK_TAGS.get((tag or "").strip().lower().split("-")[0])


def clear_language(text: str) -> str | None:
    """Japanese or Korean when the letters leave no doubt, otherwise None."""
    if len(KANA.findall(text)) >= 2:
        return "ja"
    if len(HANGUL.findall(text)) >= 2:
        return "ko"
    return None


def _fallback_language(texts: Sequence[str]) -> str | None:
    """Language of lines that have no kana or Hangul: Chinese if any carry Han characters,
    otherwise English if any carry Latin letters."""
    han = sum(bool(HAN.search(t)) for t in texts)
    latin = sum(bool(LATIN.search(t)) and not HAN.search(t) for t in texts)
    if han == latin == 0:
        return None
    return "zh" if han >= latin else "en"


def place_language(texts: Sequence[str]) -> str | None:
    """The language of the lines at one place in a file. None if none of them has letters."""
    if not texts:
        return None
    clear = Counter(clear_language(t) for t in texts)
    for code in ("ja", "ko"):
        if clear[code] >= MIN_SHARE * len(texts):
            return code
    return _fallback_language(texts)


Place = tuple[str, int]
"""Where a line sits in a file: its style, and its line number within the entry."""


def _is_mixed_place(texts: Sequence[str]) -> str | None:
    """Return the clear language (`ja` or `ko`) if `texts` looks like a single-style bilingual
    mixture (both clear-language and translation events sharing one style and line index)."""
    n = len(texts)
    if n < MIXED_MIN_LINES:
        return None
    clear = Counter(clear_language(t) for t in texts)
    for code in ("ja", "ko"):
        share = clear[code] / n
        if MIXED_MIN_SHARE <= share < PURE_SHARE:
            return code
    return None


def line_languages(
    entries: Iterable[tuple[str, list[str]] | tuple[str, str, list[str]]],
) -> list[list[str | None]]:
    """The language of each line, for entries given as `(style, lines)` or `(style, actor, lines)`.

    Handles all three common bilingual layouts:
    - Two styles (`JP` vs `CHS`): each `(style, k)` is pure.
    - Two lines per entry (`日本語\\N中文`): `(style, 0)` and `(style, 1)` are each pure.
    - Same style, separate events (e.g. `.scjp.ass` with both languages in `Text`): when a
      `(style, k)` place is mixed (`MIXED_MIN_SHARE <= share < PURE_SHARE`), first checks whether
      the ASS `actor` field cleanly separates pure sub-places (preserving kanji-only Japanese
      lines); otherwise assigns non-kana lines the residual translation language (`zh` or `en`).
    """
    norm: list[tuple[str, str, list[str]]] = []
    for item in entries:
        if len(item) == 3:
            style, actor, lines = item
            norm.append((style, actor, lines))
        else:
            style, lines = item
            norm.append((style, "", lines))

    by_place: dict[Place, list[str]] = {}
    by_actor: dict[Place, dict[str, list[str]]] = {}
    for style, actor, lines in norm:
        for k, line in enumerate(lines):
            place = (style, k)
            by_place.setdefault(place, []).append(line)
            by_actor.setdefault(place, {}).setdefault(actor, []).append(line)

    places: dict[Place, str | None] = {}
    actor_places: dict[Place, dict[str, str | None]] = {}
    for place, texts in by_place.items():
        mixed_code = _is_mixed_place(texts)
        if mixed_code is None:
            places[place] = place_language(texts)
            continue
        # Check whether the ASS actor field cleanly separates pure sub-places.
        sub = by_actor[place]
        major = {a: ts for a, ts in sub.items() if len(ts) >= 5}
        has_pure_clear = any(
            sum(clear_language(t) == mixed_code for t in ts) >= PURE_SHARE * len(ts)
            for ts in major.values()
        )
        has_pure_other = any(
            sum(clear_language(t) == mixed_code for t in ts) < 0.15 * len(ts)
            for ts in major.values()
        )
        if has_pure_clear and has_pure_other:
            actor_places[place] = {a: place_language(ts) for a, ts in sub.items()}
        else:
            non_clear = [t for t in texts if clear_language(t) is None]
            places[place] = _fallback_language(non_clear)

    result: list[list[str | None]] = []
    for style, actor, lines in norm:
        row: list[str | None] = []
        for k, line in enumerate(lines):
            place = (style, k)
            default = actor_places[place].get(actor) if place in actor_places else places[place]
            row.append(clear_language(line) or default)
        result.append(row)
    return result


def file_languages(found: Iterable[str | None]) -> dict[str, float]:
    """The languages that make up at least `IN_FILE` of a file's lines, with their shares, most
    first."""
    counts = Counter(code for code in found if code)
    total = sum(counts.values())
    if not total:
        return {}
    return {code: round(n / total, 3) for code, n in counts.most_common() if n >= IN_FILE * total}


def languages_note(languages: dict[str, float]) -> str:
    """For the person: "Chinese", or "Chinese and Japanese" for a bilingual file."""
    if not languages:
        return str(Words("认不出语言", "language not recognized"))
    return str(Words("和", " and ")).join(name_of(code) for code in languages)
