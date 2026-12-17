from pathlib import Path

from shortlist import cv

EXAMPLE = Path(__file__).parent.parent / "examples" / "cv.example.md"


def test_redacts_phone_address_and_birth_date():
    text = cv.redact(cv.read_text(EXAMPLE))
    assert "803 555 0199" not in text
    assert "Palmgrove" not in text
    assert "1996" not in text


def test_keeps_work_details():
    text = cv.redact(cv.read_text(EXAMPLE))
    assert "2021 – 2025" in text
    assert "2.1% to 0.4%" in text
    assert "1,200 GitHub stars" in text
    assert "300 merchants" in text


def test_redacts_inline_phone_and_street():
    text = cv.redact("Call me on 0803 555 0123 or visit 22 Adeola Odeku Street, VI.")
    assert "0803" not in text and "Adeola" not in text
