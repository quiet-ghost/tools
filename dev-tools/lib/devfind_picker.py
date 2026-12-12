"""Select a devfind hit and preview only revalidated text."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import asdict


SCRIPT = os.path.realpath(__file__)
LIB = os.path.dirname(SCRIPT)
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, LIB)

from devfind_search import Hit, recheck, run_tool


def picker_env():
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("FZF_", "BAT_", "BASH_FUNC_"))
        and key not in ("BASH_ENV", "ENV", "RIPGREP_CONFIG_PATH")
    }
    env["PATH"] = os.pathsep.join(
        part for part in os.get_exec_path() if os.path.isabs(part)
    )
    env["SHELL"] = "/bin/bash"
    return env


def pick(hits: list[Hit], rows: list[str]) -> Hit | None:
    """Accept one exact original fzf record, or None on cancellation."""
    records = {
        f"{index}\t{row}\n".encode(): hit
        for index, (hit, row) in enumerate(zip(hits, rows, strict=True), 1)
    }
    if not records:
        return None
    env = picker_env()
    fzf = shutil.which("fzf", path=env["PATH"])
    if not fzf or not os.path.isabs(fzf):
        raise OSError

    width, height = shutil.get_terminal_size()
    args = [
        "/bin/bash", "-p", "-c", 'source "$1" && shift && styled_fzf "$@"',
        "devfind", os.path.join(LIB, "styled-fzf.sh"), fzf,
        "--height=80%", "--no-sort", "--keep-right", "--delimiter=\t", "--with-nth=2..",
        "--with-shell=/bin/bash -p -c", "--bind=enter:accept-non-empty",
        "--prompt=devfind> ", "--header=Enter: open in nvim | Esc/Ctrl-C: quit",
    ]
    if width >= 64 and height >= 20:
        layout = "right,55%" if width >= 115 else "down,45%"
        args.extend([
            '--preview=exec "$DEVFIND_PYTHON" -I "$DEVFIND_PREVIEW" {1}',
            f"--preview-window={layout},border-rounded",
        ])
    elif height < 12:
        args.extend(["--padding=0", "--border=none", "--height=100%"])

    # fzf substitutes only the numeric ID; file names never enter shell source.
    with os.fdopen(os.memfd_create("devfind-hits"), "w") as meta:
        json.dump([asdict(hit) for hit in hits], meta)
        meta.flush()
        env.update(DEVFIND_PYTHON=sys.executable, DEVFIND_PREVIEW=SCRIPT,
                   DEVFIND_METADATA=f"/proc/{os.getpid()}/fd/{meta.fileno()}")
        result = subprocess.run(args, input=b"".join(records), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env)
    if result.returncode in (130, -signal.SIGINT):
        return None
    if result.returncode or result.stdout not in records:
        raise ValueError
    return records[result.stdout]


def preview_text(raw):
    # Bound the input before decoding unusually long lines.
    text = raw[:512].decode("utf-8", "ignore").expandtabs(4)
    text = "".join(char if char.isprintable() else "�" for char in text)
    return text.encode()[:512].decode("utf-8", "ignore").encode()


def highlight(lines, name):
    args = [
        "--no-config", "--color=always", "--style=plain", "--paging=never",
        "--wrap=never", "--file-name=" + preview_text(os.fsencode(name)).decode(), "-",
    ]
    try:
        code, stdout = run_tool("bat", args, time.monotonic() + 2,
                                data=b"\n".join(lines) + b"\n", limit=1024 * 1024)
    except (OSError, ValueError, subprocess.SubprocessError):
        return lines
    if code:
        return lines
    colored = stdout.removesuffix(b"\n").split(b"\n")
    # Only SGR styling may differ from the sanitized excerpt.
    if [re.sub(rb"\x1b\[[0-9;]*m", b"", row) for row in colored] != lines:
        return lines
    return colored


def preview(index):
    if not re.fullmatch(r"[1-9][0-9]{0,2}", index):
        raise ValueError
    with open(os.environ["DEVFIND_METADATA"], encoding="ascii") as meta:
        hit = Hit(**json.load(meta)[int(index) - 1])
    path, data = recheck(hit)
    lines = data.removesuffix(b"\n").split(b"\n")
    count = max(1, min(60, int(os.environ.get("FZF_PREVIEW_LINES", "60"))))
    start = max(0, min(hit.line - 1 - count // 2, len(lines) - count))
    excerpt = [preview_text(line.removesuffix(b"\r")) for line in lines[start:start + count]]
    colored = highlight(excerpt, os.path.basename(path))
    for number, line in enumerate(colored, start + 1):
        marker = ">" if number == hit.line else " "
        sys.stdout.buffer.write(f"{marker} {number:5}  ".encode() + line + b"\n")


if __name__ == "__main__":
    try:
        _, index = sys.argv
        preview(index)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        print("Preview unavailable")
