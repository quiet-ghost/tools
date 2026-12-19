"""Pick redacted log events by source line, then browse one event in jsonview."""

import os
import re
import shutil
import signal
import subprocess
import sys
from contextlib import ExitStack


SCRIPT = os.path.realpath(__file__)
LIB = os.path.dirname(SCRIPT)
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, LIB)

import jsonview_data
import jsonview_picker


# Allow six-byte DEL escapes, redaction expansion and the source line prefix.
MAX_PREVIEW_RECORD = 512 * 1024
MAX_METADATA = 64 * 1024 * 1024


def _write_previews(meta, events):
    size = 0
    for event in events:
        record = f"{event.line}\t".encode() + event.data + b"\n"
        size += len(record)
        if len(record) > MAX_PREVIEW_RECORD or size > MAX_METADATA:
            raise ValueError
        meta.write(record)
    meta.flush()


def _pick_event(events, previous=None):
    fzf = shutil.which("fzf")
    if not fzf or not os.path.isabs(fzf):
        sys.exit("logview: fzf required; use --list")
    width, height = os.get_terminal_size(1)
    # The hidden NUL keeps event text out of FZF_CURRENT_ITEM.
    records = {
        f"{event.line}\t\0\t{event.row(narrow=width < 72)}\n".encode(): event
        for event in events
    }
    header = "Enter: open JSON | Esc: quit list | Ctrl-B: back from JSON"
    if width < 72 or height < 12:
        header = "Enter JSON | Esc quit | Ctrl-B back from JSON"
    args = [
        "/bin/bash", "-p", "-c", 'source "$1" && shift && styled_fzf "$@"',
        "logview", os.path.join(LIB, "styled-fzf.sh"), fzf,
        "--height=80%", "--no-sort", "--delimiter=\t", "--with-nth=3..",
        "--with-shell=/bin/bash -p -c", "--bind=enter:accept-non-empty",
        "--prompt=logview> ", f"--header={header}",
    ]
    if previous is not None:
        args.append(f"--bind=load:pos({events.index(previous) + 1})")
    env = os.environ.copy()
    with ExitStack() as files:
        if width >= 64 and height >= 20:
            meta = files.enter_context(os.fdopen(os.memfd_create("logview"), "wb"))
            _write_previews(meta, events)
            env.update(LOGVIEW_PREVIEW=SCRIPT,
                       LOGVIEW_METADATA=f"/proc/{os.getpid()}/fd/{meta.fileno()}")
            layout = "right,50%" if width >= 144 else "down,45%"
            args.extend([
                '--preview=unset FZF_CURRENT_ITEM FZF_QUERY; '
                'exec /usr/bin/python3 -I "$LOGVIEW_PREVIEW" {1}',
                f"--preview-window={layout},border-rounded",
            ])
        elif height < 12:
            args.extend(["--padding=0", "--border=none", "--height=100%"])
        result = subprocess.run(args, input=b"".join(records), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env)
    if result.returncode in (130, -signal.SIGINT):
        return None
    if result.returncode or result.stdout not in records:
        raise ValueError
    return records[result.stdout]


def browse_events(events):
    """Return to the selected log event after each nested JSON browsing session."""
    previous = None
    while (event := _pick_event(events, previous)) is not None:
        jsonview_picker.browse(jsonview_data.parse_json(event.data))
        previous = event


def _preview(line):
    for name in list(os.environ):
        if name.startswith("FZF_"):
            del os.environ[name]
    if not re.fullmatch(r"[1-9][0-9]{0,6}", line):
        raise ValueError
    prefix = line.encode() + b"\t"
    with open(os.environ["LOGVIEW_METADATA"], "rb") as meta:
        if os.fstat(meta.fileno()).st_size > MAX_METADATA:
            raise ValueError
        while record := meta.readline(MAX_PREVIEW_RECORD + 1):
            if len(record) > MAX_PREVIEW_RECORD or not record.endswith(b"\n"):
                raise ValueError
            if record.startswith(prefix):
                value = jsonview_data.parse_json(record[len(prefix):])
                text = jsonview_picker._format_preview(value)
                sys.stdout.buffer.write(jsonview_picker._preview_bytes(text))
                return
    raise ValueError


if __name__ == "__main__":
    try:
        _, line = sys.argv
        _preview(line)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Preview unavailable")
