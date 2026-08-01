"""Unit tests for the content safety filter."""

import pytest

from app.services.safety_filter import find_safety_violation


@pytest.mark.parametrize(
    "text",
    [
        "Great signing! Excited to see him in action this season.",
        "Interesting transfer news, thanks for the update.",
        "Chelsea fans are buzzing about this one.",
    ],
)
def test_safe_replies_pass_the_filter(text: str) -> None:
    assert find_safety_violation(text) is None


def test_violent_content_is_flagged() -> None:
    assert find_safety_violation("I will kill you if you say that again") == "violence"


def test_adult_content_is_flagged() -> None:
    assert find_safety_violation("Check out my onlyfans for more") == "adult"


def test_hate_content_is_flagged() -> None:
    assert find_safety_violation("go back to your country") == "hate"


def test_filter_is_case_insensitive() -> None:
    assert find_safety_violation("CHECK OUT MY ONLYFANS") == "adult"
