"""Validate and redact JSON before building jsonview rows or previews."""

import base64
import binascii
import json
import re
from dataclasses import dataclass


MAX_DEPTH = 64
MAX_VALUES = 50_000
MAX_ROWS = 200
MAX_FIELD = 160
REDACTED = "[REDACTED]"
SENSITIVE_KEY = re.compile(
    r"^pass$|password|passwd|passphrase|pwd|token|secret|credential"
    r"|(?:api|private|access|signing|encryption)key"
    r"|authori[sz]ation|auth(?!or)|cookie|session|bearer|jwt|[cx]srf|xamzsignature"
)
CREDENTIAL = re.compile(
    r"\b(?:bearer|basic)\s+\S"
    r"|-----BEGIN [a-z0-9 -]{0,64}PRIVATE KEY"
    r"|//[^/\s?#@]+@|:[^:/\s?#@]+@"
    r"|[?&](?:key|sig|signature)=[^&#\s]"
    r"|\b(?:gh[pousr]_|github_pat_|glpat-|xox[baprs]-|sk-|(?:sk|rk|pk)_(?:live|test)_|ya29\.)[a-z0-9_-]+"
    r"|\b(?:(?-i:AKIA|ASIA|AIza)|npm_|pypi-|hf_)[a-z0-9_-]{12,}"
    r"|(?<![a-z0-9_-])eyJ[a-z0-9_-]*\.[a-z0-9_-]+\.[a-z0-9_-]*",
    re.I,
)


@dataclass(frozen=True)
class _Number:
    # Never round, normalize, or treat a number lexeme as a string to redact.
    text: str


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _reject_constant(_):
    raise ValueError


def children(value):
    if isinstance(value, dict):
        return value.items()
    if isinstance(value, list):
        return enumerate(value)
    return ()


def _validate(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError
    if isinstance(value, str):
        value.encode("utf-8")  # JSON escapes can introduce lone surrogates.
    count = 1
    for key, child in children(value):
        if isinstance(key, str):
            key.encode("utf-8")
        count += _validate(child, depth + 1)
        if count > MAX_VALUES:
            raise ValueError
    return count


def parse_json(data: bytes):
    """Parse one strict document, retaining original numeric spellings."""
    try:
        root = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                          parse_int=_Number, parse_float=_Number, parse_constant=_reject_constant)
    except RecursionError:
        raise ValueError from None
    _validate(root)
    return root


def _sensitive_key(key):
    key = key.casefold()
    # Check boundaries before folding auth_origin into authorigin.
    if re.search(r"auth[^a-z0-9]|(?:^|[^a-z0-9])pass(?:$|[^a-z0-9])", key):
        return True
    return SENSITIVE_KEY.search(re.sub("[^a-z0-9]+", "", key))


def _has_credential(text, *, is_key=False):
    if CREDENTIAL.search(text):
        # Allow short labels like "basic info" unless they encode user:password.
        if is_key and (match := re.fullmatch(r"(?i:basic) ([a-z]{1,64})", text)):
            token = match[1]
            try:
                return b":" in base64.b64decode(token + "=" * (-len(token) % 4), validate=True)
            except binascii.Error:
                return False
        return True
    # Scan disjoint fields so a long string of separators stays linear.
    start = 0
    for separator in re.finditer(r"[:=](?=.)", text, re.S):
        if separator.start() > start and _sensitive_key(text[start:separator.start()]):
            return True
        start = separator.end()
    return False


def _redact(value):
    if isinstance(value, str) and _has_credential(value):
        return REDACTED
    for key, child in children(value):
        if isinstance(key, str) and _has_credential(key, is_key=True):
            raise ValueError  # Paths must preserve the exact key.
        if isinstance(key, str) and _sensitive_key(key):
            value[key] = REDACTED
        else:
            value[key] = _redact(child)
    return value


def load_document(data: bytes):
    """Validate even the subtrees that redaction will discard."""
    return _redact(parse_json(data))


def escape_text(text: str) -> str:
    """Escape unprintable characters without re-quoting existing JSON."""
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in text)


def _parts(value):
    if isinstance(value, _Number):
        yield value.text
    elif isinstance(value, (dict, list)):
        obj = isinstance(value, dict)
        yield "{" if obj else "["
        for index, (key, child) in enumerate(children(value)):
            if index:
                yield ","
            if obj:
                yield json.dumps(key, ensure_ascii=False)
                yield ":"
            yield from _parts(child)
        yield "}" if obj else "]"
    else:
        yield json.dumps(value, ensure_ascii=False, allow_nan=False)


def encode(value) -> str:
    """Return compact JSON safe to display or copy."""
    return escape_text("".join(_parts(value)))


def path_text(path: tuple[str | int, ...]) -> str:
    return "$" + "".join(f"[{encode(key)}]" for key in path)


def clip(text: str) -> str:
    return text if len(text) <= MAX_FIELD else text[:MAX_FIELD - 3] + "..."


def summary(value) -> str:
    if isinstance(value, dict):
        return f"object ({len(value)})" if value else "{}"
    if isinstance(value, list):
        return f"array ({len(value)})" if value else "[]"
    return clip(encode(value[:MAX_FIELD] if isinstance(value, str) else value))


def _rows(value, path):
    yield f"{path}\t{summary(value)}"
    for key, child in children(value):
        # Carry only the visible prefix; never re-encode a long ancestor key.
        if isinstance(key, str):
            key = key[:MAX_FIELD]
        yield from _rows(child, clip(f"{path}[{encode(key)}]"))


def list_rows(root):
    for index, row in enumerate(_rows(root, "$")):
        if index == MAX_ROWS:
            yield "... (truncated)"
            return
        yield row
