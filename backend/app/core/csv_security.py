"""CSV security helpers protecting exported spreadsheets against formula injection."""

from typing import Any, Iterable, List

# Formula-trigger characters per OWASP CSV Injection guidance:
# Excel, Google Sheets, and LibreOffice Calc may interpret cells starting with
# '=', '+', '-', '@', horizontal tab ('\t'), or carriage return ('\r') as expressions.
CSV_FORMULA_TRIGGER_CHARS = frozenset({"=", "+", "-", "@", "\t", "\r"})


def sanitize_csv_cell(value: Any) -> str:
    """Neutralizes spreadsheet formula triggers while preserving legitimate customer data.

    Rules:
    - `None` becomes an empty string (`""`).
    - Strings (including Urdu and arbitrary Unicode text) are preserved verbatim when safe.
    - Any value starting with a dangerous character (`=`, `+`, `-`, `@`, `\\t`, `\\r`)
      or starting with leading whitespace followed immediately by a dangerous character
      is prefixed with a leading single apostrophe (`'`) so spreadsheet applications
      treat the cell strictly as literal text without mutating database records.
    """
    if value is None:
        return ""

    text = value if isinstance(value, str) else str(value)
    if not text:
        return ""

    for ch in text:
        if ch in CSV_FORMULA_TRIGGER_CHARS:
            return f"'{text}"
        if not ch.isspace():
            break

    return text


def sanitize_csv_row(values: Iterable[Any]) -> List[str]:
    """Applies `sanitize_csv_cell` uniformly to every value in a CSV row."""
    return [sanitize_csv_cell(item) for item in values]


__all__ = [
    "CSV_FORMULA_TRIGGER_CHARS",
    "sanitize_csv_cell",
    "sanitize_csv_row",
]
