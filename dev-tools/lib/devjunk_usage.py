"""Measure allocated KiB for pinned devjunk and devsize directories."""

import os
import resource
import shutil
import subprocess
from contextlib import ExitStack

import devjunk_scan


BATCH_SIZE = 64
OUTPUT_LIMIT = 4096
TOOL_ERRORS = (OSError, ValueError, subprocess.SubprocessError)


def _run(binary, args, timeout, fds=()):
    if not binary or not os.path.isabs(binary):
        raise OSError

    # Bound both streams even when a tool ignores its summary flags.
    def bound_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_LIMIT, OUTPUT_LIMIT))

    with os.fdopen(os.memfd_create("devjunk-out"), "rb") as out, \
            os.fdopen(os.memfd_create("devjunk-err"), "rb") as err:
        subprocess.run([binary, *args], stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                       pass_fds=fds, preexec_fn=bound_output, timeout=timeout, check=True)
        if os.fstat(err.fileno()).st_size or os.fstat(out.fileno()).st_size >= OUTPUT_LIMIT:
            raise ValueError
        out.seek(0)
        return out.read(OUTPUT_LIMIT)


def _optional_bdu():
    try:
        binary = shutil.which("bdu")
        if binary and _run(binary, ["--version"], 2) == b"bdu 0.1.1\n":
            return binary
    except TOOL_ERRORS:
        pass
    return None


def _batch_sizes(binary, flags, fds, timeout):
    # Trailing /. resolves only the pinned descriptor, not links inside the tree.
    operands = [f"/proc/self/fd/{fd}/.".encode() for fd in fds]
    output = _run(binary, [*flags, "--", *operands], timeout, fds)
    rows = output.split(b"\n")
    if rows.pop():
        raise ValueError
    sizes = []
    for row, operand in zip(rows, operands, strict=True):
        size, _, path = row.partition(b"\t")
        if path != operand or len(size) > 17 or not size.isdigit():
            raise ValueError
        sizes.append(int(size))
    return sizes


def measure(items, open_directory=devjunk_scan.open_artifact, *, count_links=False) -> list[int]:
    """Return KiB in input order; count hard links once per batch unless charged per name."""
    if not items:
        return []
    bdu = _optional_bdu()
    link_flags = ["-l"] if count_links else []
    sizes = []
    for start in range(0, len(items), BATCH_SIZE):
        with ExitStack() as stack:
            fds = [stack.enter_context(open_directory(item))
                   for item in items[start:start + BATCH_SIZE]]
            if bdu:
                try:
                    sizes.extend(_batch_sizes(bdu, ["--no-tui", "-sk", "-x", *link_flags], fds, 10))
                    continue
                except TOOL_ERRORS:
                    bdu = None
            sizes.extend(_batch_sizes(shutil.which("du"), ["-skPx", *link_flags], fds, 120))
    return sizes
