"""Plain-text input cleaning for Garden Planning forms and API endpoints."""

import re

from django.utils.html import strip_tags


ACTIVE_HTML_CONTENT = re.compile(
    r"<(script|style|iframe|object|embed|svg|math)\b[^>]*>.*?</\1\s*>|"
    r"<(script|style|iframe|object|embed|svg|math)\b[^>]*/\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)


def clean_plain_text(value):
    """Remove HTML from plain-text fields. Output must still be escaped when rendered."""
    if not isinstance(value, str):
        raise ValueError("Expected text.")
    cleaned = strip_tags(ACTIVE_HTML_CONTENT.sub("", value))
    # Malformed markup can survive strip_tags. These fields do not require angle brackets.
    return cleaned.replace("<", "").replace(">", "").strip()


def clean_text_fields(body, fields):
    """Clean selected fields in a JSON request without changing other values."""
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    return {
        key: clean_plain_text(value) if key in fields else value
        for key, value in body.items()
    }


def clean_json_text(value):
    """Clean text inside JSON profiles while preserving numbers and booleans."""
    if isinstance(value, str):
        return clean_plain_text(value)
    if isinstance(value, list):
        return [clean_json_text(item) for item in value]
    if isinstance(value, dict):
        return {clean_plain_text(key): clean_json_text(item) for key, item in value.items()}
    return value
