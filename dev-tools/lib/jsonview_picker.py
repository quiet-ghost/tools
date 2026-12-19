"""Browse only redacted JSON, keeping document text out of shell commands."""

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import ExitStack


SCRIPT = os.path.realpath(__file__)
LIB = os.path.dirname(SCRIPT)
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, LIB)

from devfind_search import run_tool
from jsonview_data import children, clip, encode, escape_text, parse_json, path_text, summary


# Escaping a single DEL can take six bytes; redaction can also expand short values.
MAX_METADATA = 8 * 1024 * 1024


def _choices(value):
    yield None, value
    yield from children(value)


def _run_fzf(value, rows):
    fzf = shutil.which("fzf")
    if not fzf or not os.path.isabs(fzf):
        sys.exit("jsonview: fzf required; use --list")
    width, height = os.get_terminal_size(1)
    header = ("Enter: open | Ctrl-B: back | Esc: quit\n"
              "Ctrl-Y: copy JSON | Ctrl-P: copy path")
    if height < 12:
        header = "Enter open ^B back ^Y JSON ^P path Esc quit"
    args = [
        "/bin/bash", "-p", "-c", 'source "$1" && shift && styled_fzf "$@"',
        "jsonview", os.path.join(LIB, "styled-fzf.sh"), fzf,
        "--height=80%", "--no-sort", "--delimiter=\t", "--with-nth=3..", "--header-lines=1",
        "--with-shell=/bin/bash -p -c", "--bind=enter:accept-non-empty",
        "--expect=ctrl-b,ctrl-y,ctrl-p", "--prompt=jsonview> ",
        f"--header={header}",
    ]
    env = os.environ.copy()
    with ExitStack() as files:
        if width >= 64 and height >= 20:
            data = encode(value).encode()
            if len(data) > MAX_METADATA:
                raise ValueError
            meta = files.enter_context(os.fdopen(os.memfd_create("jsonview"), "wb"))
            meta.write(data)
            meta.flush()
            env.update(JSONVIEW_PREVIEW=SCRIPT,
                       JSONVIEW_METADATA=f"/proc/{os.getpid()}/fd/{meta.fileno()}")
            layout = "right,55%" if width >= 115 else "down,45%"
            args.extend([
                '--preview=unset FZF_CURRENT_ITEM FZF_QUERY; '
                'exec /usr/bin/python3 -I "$JSONVIEW_PREVIEW" {1}',
                f"--preview-window={layout},border-rounded",
            ])
        elif height < 12:
            args.extend(["--padding=0", "--border=none", "--height=100%"])
        return subprocess.run(args, input=rows, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env)


def _pick(value, path):
    # A hidden NUL prevents fzf from exporting the row as FZF_CURRENT_ITEM.
    header = f"0\t\0\t{clip(path_text(path))}\n".encode()
    records = {}
    for index, (key, child) in enumerate(_choices(value), 1):
        label = "current" if key is None else clip(path_text((key,))[1:])
        row = f"{index}\t\0\t{label}  {summary(child)}\n".encode()
        records[row] = key, child
    rows = header + b"".join(records)
    while True:
        result = _run_fzf(value, rows)
        if result.returncode != 1:
            break
        if result.stdout == b"ctrl-b\n":
            return b"ctrl-b", None, value
        if result.stdout not in (b"ctrl-y\n", b"ctrl-p\n"):
            raise ValueError
    if result.returncode in (130, -signal.SIGINT):
        return None
    action, _, record = result.stdout.partition(b"\n")
    if (result.returncode or action not in (b"", b"ctrl-b", b"ctrl-y", b"ctrl-p")
            or record not in records):
        raise ValueError
    return action, *records[record]


def _tool_output(tool, args, data, *, limit=1024 * 1024):
    try:
        code, output = run_tool(tool, args, time.monotonic() + 2, data=data, limit=limit)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return output if not code else None


def browse(root):
    """Navigate a redacted document until cancellation or one explicit copy."""
    parents = []
    path = ()
    value = root
    while True:
        choice = _pick(value, path)
        if choice is None:
            return
        action, key, child = choice
        if action == b"ctrl-b":
            if not parents:
                return
            value = parents.pop()
            path = path[:-1]
            continue
        selected = path if key is None else path + (key,)
        if action in (b"ctrl-y", b"ctrl-p"):
            text = encode(child) if action == b"ctrl-y" else path_text(selected)
            if _tool_output("wl-copy", ["--type", "text/plain"], text.encode(),
                            limit=MAX_METADATA) is None:
                sys.exit("jsonview: copy failed; check wl-copy")
            return
        if key is not None:
            parents.append(value)
            value, path = child, selected


def _format_preview(value):
    compact = encode(value)
    data = compact.encode()
    if len(data) <= 64 * 1024:
        for tool in ("bjq", "jq"):
            output = _tool_output(tool, ["-M", "."], data)
            if not output:
                continue
            try:
                # Even a successful formatter can round numbers or change their spelling.
                if encode(parse_json(output)) == compact:
                    return output.decode().strip()
            except ValueError:
                continue
    return compact


def _preview_bytes(text):
    lines = text.split("\n", 60)
    if len(lines) > 60:
        lines[59:] = ["... (truncated)"]
    for index, line in enumerate(lines):
        line = escape_text(line[:513])
        lines[index] = line if len(line) <= 512 else line[:509] + "..."
    plain = ("\n".join(lines) + "\n").encode()
    args = ["--no-config", "--color=always", "--style=plain", "--paging=never",
            "--wrap=never", "--language=json", "-"]
    colored = _tool_output("bat", args, plain)
    if colored and re.sub(rb"\x1b\[[0-9;]*m", b"", colored) == plain:
        return colored
    return plain


def _preview(index):
    for name in list(os.environ):
        if name.startswith("FZF_"):
            del os.environ[name]
    if not re.fullmatch(r"[1-9][0-9]{0,4}", index):
        raise ValueError
    with open(os.environ["JSONVIEW_METADATA"], "rb") as meta:
        data = meta.read(MAX_METADATA + 1)
    if len(data) > MAX_METADATA:
        raise ValueError
    value = parse_json(data)
    _, selected = list(_choices(value))[int(index) - 1]
    sys.stdout.buffer.write(_preview_bytes(_format_preview(selected)))


if __name__ == "__main__":
    try:
        _, index = sys.argv
        _preview(index)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        print("Preview unavailable")
