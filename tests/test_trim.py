import numpy as np
import pytest

from avoc.stages.trim import KEEP_AFTER, KEEP_BEFORE, voice_span

RATE = 16000


def track(*parts: tuple[float, float, float]) -> np.ndarray:
    """Two seconds of silence with a tone from `start` to `end` seconds at each `loudness`."""
    samples = np.zeros(RATE * 2)
    for start, end, loudness in parts:
        a, b = int(start * RATE), int(end * RATE)
        samples[a:b] = np.sin(np.arange(b - a) * 0.3) * loudness
    return samples


def test_the_ends_move_in_to_the_voice() -> None:
    start, end = voice_span(track((0.8, 1.4, 0.1)), RATE, 0.0, 2.0)
    assert start == pytest.approx(0.8 - KEEP_BEFORE)
    assert end == pytest.approx(1.4 + KEEP_AFTER)


def test_a_short_quiet_burst_apart_from_the_voice_does_not_hold_an_end() -> None:
    # A 40 ms click 20 dB below the voice, 0.3 seconds before it and 0.4 seconds after it.
    audio = track((0.4, 0.44, 0.01), (0.8, 1.4, 0.1), (1.8, 1.84, 0.01))
    start, end = voice_span(audio, RATE, 0.0, 2.0)
    assert start == pytest.approx(0.8 - KEEP_BEFORE)
    assert end == pytest.approx(1.4 + KEEP_AFTER)


def test_a_short_loud_sound_is_a_word_and_holds_the_end() -> None:
    start, _ = voice_span(track((0.4, 0.44, 0.1), (0.8, 1.4, 0.1)), RATE, 0.0, 2.0)
    assert start == pytest.approx(0.4 - KEEP_BEFORE)


def test_a_quiet_sound_right_before_the_voice_is_kept() -> None:
    start, _ = voice_span(track((0.6, 0.64, 0.01), (0.7, 1.4, 0.1)), RATE, 0.0, 2.0)
    assert start == pytest.approx(0.6 - KEEP_BEFORE)


def test_outward_snap_rescues_clipped_speech_without_crossing_neighbors() -> None:
    # Speech actually spans 0.65..1.55, while the subtitle line clipped both ends to 0.80..1.40.
    audio = track((0.65, 1.55, 0.1))
    start, end = voice_span(audio, RATE, 0.80, 1.40, prev_end=0.40, next_start=1.80)
    assert start < 0.65
    assert end > 1.55
    # When a neighbor sits closer, expansion must stop at the neighbor boundary.
    start2, end2 = voice_span(audio, RATE, 0.80, 1.40, prev_end=0.72, next_start=1.48)
    assert start2 == pytest.approx(0.72)
    assert end2 == pytest.approx(1.48)


def test_trailing_bleed_continuous_with_next_line_is_trimmed() -> None:
    # Main line 0.30..0.95, silence valley 0.95..1.10, next speaker starts at 1.10 and continues
    # past the 1.25 subtitle boundary into 1.60. KEEP_AFTER must not re-enter the dropped bleed.
    audio = track((0.30, 0.95, 0.1), (1.10, 1.60, 0.1))
    _, end = voice_span(audio, RATE, 0.20, 1.25, next_start=1.30)
    assert end == pytest.approx(1.10)


def test_short_trailing_bleed_with_narrow_valley_is_trimmed() -> None:
    # Main line 0.30..1.17, narrow 30 ms valley 1.17..1.20, next speaker starts at 1.20 (50 ms
    # inside the 1.25 boundary) and continues past it into 1.50.
    audio = track((0.30, 1.17, 0.1), (1.20, 1.50, 0.1))
    _, end = voice_span(audio, RATE, 0.20, 1.25, next_start=1.25)
    assert end == pytest.approx(1.20)


def test_leading_bleed_continuous_with_prev_line_is_trimmed() -> None:
    # Previous speaker 0.10..0.55 bleeds past 0.40 into the clip, valley 0.55..0.75, main line
    # 0.75..1.40.
    audio = track((0.10, 0.55, 0.1), (0.75, 1.40, 0.1))
    start, _ = voice_span(audio, RATE, 0.40, 1.50, prev_end=0.35)
    assert start == pytest.approx(0.75 - KEEP_BEFORE)


def test_final_word_that_stops_before_next_line_is_not_trimmed() -> None:
    # Two words in the same line (0.30..0.90 and 1.05..1.24), silence after 1.24.
    audio = track((0.30, 0.90, 0.1), (1.05, 1.24, 0.1))
    _, end = voice_span(audio, RATE, 0.20, 1.25, next_start=1.30)
    assert end == pytest.approx(1.25)
