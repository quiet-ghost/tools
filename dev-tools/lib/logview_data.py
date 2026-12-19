"""Read bounded JSONL and build logview events only from redacted objects."""

import re
from dataclasses import dataclass
from typing import BinaryIO

from jsonview_data import REDACTED, children, clip, encode, escape_text, load_document


MAX_LINE_BYTES = 64 * 1024
MAX_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 10_000
EXTRA_SECRET_KEY = re.compile(r"passcode|passkey|signature|^sig$", re.I)
HTTP_FIELDS = re.compile(
    r"(?:(?:request|response)[-_. ]?)?headers|query(?:[-_. ]?param(?:s|eters))?", re.I,
)
# Query names are arbitrary. Stop at each separator to keep the scan linear.
LOG_CREDENTIAL = re.compile(
    r"[?&#][^?&#=\s]*="
    r"|(?:pass(?:word|wd|phrase|code|key)|credentials?|secret|token|"
    r"(?:access|api|private|signing|encryption)[-_. ]?key|"
    r"bearer|auth(?:ori[sz]ation|entication)|cookie|session(?:[-_. ]?id)?|signature|"
    r"(?<![a-z0-9])(?:pass|pwd|basic(?=[:=])|jwt|auth|oauth2?|sig))"
    r"[^\w.-]\s*\S",
    re.I,
)


class LogError(ValueError):
    """Input failure safe to report with a physical line number."""


@dataclass(frozen=True)
class LogEvent:
    """One matching physical line, with compact public JSON and bounded display fields."""

    line: int
    data: bytes
    timestamp: str
    level: str
    message: str

    def row(self, narrow=False) -> str:
        """Return a printable single line, dropping the timestamp on narrow terminals."""
        if narrow:
            return f"{self.line} {self.level} {self.message}"
        return f"{self.line:>7}  {self.timestamp:<24}  {self.level:<8}  {self.message}"


def _redact_log(value, in_params=False):
    if isinstance(value, str) and LOG_CREDENTIAL.search(value):
        return REDACTED
    for key, child in children(value):
        child_in_params = in_params
        if isinstance(key, str):
            if LOG_CREDENTIAL.search(key):
                raise ValueError  # Renaming a key would change copied paths.
            name = key.casefold()
            if in_params and name in ("key", "code"):
                value[key] = REDACTED
                continue
            child_in_params = in_params or name in ("params", "parameters")
            # Header and query lists can store names separately from their values.
            if EXTRA_SECRET_KEY.search(key) or (
                    isinstance(child, (dict, list)) and HTTP_FIELDS.fullmatch(key)):
                value[key] = REDACTED
                continue
        value[key] = _redact_log(child, child_in_params)
    return value


def _scalar_text(value):
    return value if isinstance(value, str) else encode(value)


def _contains_text(value, needle):
    if not isinstance(value, (dict, list)):
        return needle in _scalar_text(value).casefold()
    for key, child in children(value):
        if isinstance(key, str) and needle in key.casefold():
            return True
        if _contains_text(child, needle):
            return True
    return False


def _field(record, *names):
    for name in names:
        value = record.get(name)
        if value is not None and not isinstance(value, (dict, list)):
            text = _scalar_text(value)
            if text.strip():
                return text
    return None


def _column(text, width):
    text = escape_text(text)
    return text if len(text) <= width else text[:width - 3] + "..."


def _read_event(raw, line, level, text):
    record = load_document(raw)
    if not isinstance(record, dict):
        raise ValueError
    _redact_log(record)
    severity = (_field(record, "level", "severity") or "-").strip()
    if level is not None and severity.casefold() != level:
        return None
    if text is not None and not _contains_text(record, text):
        return None

    timestamp = _field(record, "time", "timestamp", "@timestamp", "ts") or "-"
    compact = encode(record)
    message = _field(record, "message", "msg", "event") or compact
    return LogEvent(line, compact.encode(), _column(timestamp, 24),
                    _column(severity.upper(), 8), clip(escape_text(message)))


def read_events(stream: BinaryIO, level: str | None, text: str | None) -> list[LogEvent]:
    """Validate the entire binary stream before returning matches in source order."""
    if level is not None:
        level = level.casefold()
    if text is not None:
        text = text.casefold()
    events = []
    line = total = records = 0
    while raw := stream.readline(min(MAX_LINE_BYTES, MAX_BYTES - total) + 1):
        line += 1
        total += len(raw)
        if total > MAX_BYTES:
            raise LogError(f"line {line}: input exceeds 8 MiB")
        if len(raw) > MAX_LINE_BYTES:
            raise LogError(f"line {line}: line exceeds 64 KiB")
        if not raw.strip(b" \t\r\n"):
            continue
        records += 1
        if records > MAX_RECORDS:
            raise LogError(f"line {line}: more than 10,000 records")
        try:
            event = _read_event(raw, line, level, text)
        except (ValueError, RecursionError):
            raise LogError(f"line {line}: invalid or unsafe JSON object") from None
        if event is not None:
            events.append(event)
    return events
