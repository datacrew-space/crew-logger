"""Hostile JSON-like text must be redacted in time that grows with its length, not its square."""

import time
from typing import Callable, Dict

import pytest

from crew_logger.redaction import redact, redact_body

BACKSLASH = "\\"

HOSTILE: Dict[str, Callable[[int], str]] = {
    # One string that never closes, full of escaped quotes: every escaped quote used to restart a scan
    # of the whole rest of the text.
    "escaped_quotes_unclosed": lambda n: '{"' + (BACKSLASH + '"') * (n // 2),
    "escaped_quotes_key_without_colon": lambda n: (
        '{"' + (BACKSLASH + '"') * (n // 2) + '"'
    ),
}

SIZE = 40_000
# Linear takes a few milliseconds here; the quadratic matcher took 10 to 20 seconds.
LIMIT_SECONDS = 1.0


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_redact_body_time_does_not_grow_with_the_square_of_the_text(name: str) -> None:
    text = HOSTILE[name](SIZE)
    start = time.perf_counter()
    redact_body(text)
    assert time.perf_counter() - start < LIMIT_SECONDS


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_redact_time_does_not_grow_with_the_square_of_the_text(name: str) -> None:
    text = HOSTILE[name](SIZE)
    start = time.perf_counter()
    redact({"body": text})
    assert time.perf_counter() - start < LIMIT_SECONDS
