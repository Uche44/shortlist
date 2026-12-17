"""Read a CV and strip phone numbers, home address and date of birth (rule 6)."""

from __future__ import annotations

import io
import re
from pathlib import Path

REDACTED = "[removed]"

_PHONE = re.compile(r"(?<![\w/])(?:\+?\d[\d\s().-]{7,}\d)(?![\w/])")
_DOB_LABEL = re.compile(
    r"^(?P<label>[ \t]*(?:date of birth|d\.?\s?o\.?\s?b\.?|born)\b[^\n:]*[:\-]?)[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
_ADDRESS_LABEL = re.compile(
    r"^(?P<label>[ \t]*(?:home\s+)?address\b[^\n:]*[:\-]?)[^\n]*$", re.IGNORECASE | re.MULTILINE
)
_STREET = re.compile(
    r"\b\d{1,5}[A-Za-z]?,?\s+(?:[A-Z][\w'.-]*\s+){1,4}"
    r"(?:Street|St\.?|Road|Rd\.?|Avenue|Ave\.?|Close|Crescent|Lane|Ln\.?|Drive|Dr\.?|Way|Estate|Boulevard|Blvd\.?)\b[^\n]*",
)
_PO_BOX = re.compile(r"\bP\.?\s?O\.?\s+Box\s+\d+[^\n]*", re.IGNORECASE)


def read_text(path: Path) -> str:
    return read_bytes(path.name, path.read_bytes())


def read_bytes(name: str, data: bytes) -> str:
    """Read a CV from memory. Nothing is written to disk."""
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
    if suffix == ".docx":
        import docx

        document = docx.Document(io.BytesIO(data))
        parts = [p.text for p in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)
    if suffix in (".txt", ".md"):
        return data.decode("utf-8", errors="replace")
    raise ValueError(f"Unsupported CV format: {suffix} (use .pdf, .docx, .txt or .md)")


def redact(text: str) -> str:
    text = _DOB_LABEL.sub(lambda m: f"{m['label']} {REDACTED}", text)
    text = _ADDRESS_LABEL.sub(lambda m: f"{m['label']} {REDACTED}", text)
    text = _STREET.sub(REDACTED, text)
    text = _PO_BOX.sub(REDACTED, text)
    text = _PHONE.sub(_phone_or_keep, text)
    return text


def _phone_or_keep(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    # Keep year ranges like "2019 - 2023" and other short numbers.
    if len(digits) < 9 or re.fullmatch(r"(19|20)\d{2}\s*[-–]\s*(19|20)\d{2}", match.group().strip()):
        return match.group()
    return REDACTED
