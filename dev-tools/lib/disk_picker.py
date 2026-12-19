"""Shared display and terminal handling for disk usage pickers."""

import os
import shutil
import signal
import subprocess
import sys


def sanitize_environment(command):
    """Keep only absolute tool directories and discard inherited shell and fzf options."""
    env = os.environ
    env["PATH"] = os.pathsep.join(
        entry for entry in env.get("PATH", "").split(os.pathsep) if os.path.isabs(entry)
    )
    if not env["PATH"]:
        sys.exit(f"{command}: PATH needs an absolute tool directory")
    for name in list(env):
        if name.startswith(("FZF_", "BASH_FUNC_")) or name in (
            "BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "CDPATH",
        ):
            del env[name]
    env["SHELL"] = "/bin/bash"


ESCAPES = [
    bytes([byte]) if 0x20 <= byte <= 0x7e else f"\\x{byte:02x}".encode()
    for byte in range(256)
]
ESCAPES[9], ESCAPES[10], ESCAPES[13], ESCAPES[92] = b"\\t", b"\\n", b"\\r", b"\\\\"


def escape_path(path):
    """Encode arbitrary path bytes as reversible, single-line ASCII."""
    return b"".join(ESCAPES[byte] for byte in path)


def human_size(kib):
    """Return separate value and binary unit strings for aligned picker rows."""
    if kib == 0:
        return "0", "B"
    if kib < 1024:
        return str(kib), "KiB"
    scale = 1
    for unit in ("MiB", "GiB", "TiB", "PiB", "EiB", "ZiB"):
        scale *= 1024
        tenths = (kib * 10 + scale // 2) // scale
        if tenths < 10240:
            break
    return f"{tenths // 10}.{tenths % 10}", unit


def pick_record(command, records, prompt, header, *, compact=False):
    """Return the exact LF-terminated display key, or None on cancellation."""
    fzf = shutil.which("fzf")
    if not fzf or not os.path.isabs(fzf):
        sys.exit(f"{command}: fzf required; use --list")

    args = [
        "/bin/bash", "-p", "-c", 'source "$1" && shift && styled_fzf "$@"',
        command, os.path.join(os.path.dirname(__file__), "styled-fzf.sh"), fzf,
        "--tall", "--no-sort", "--bind=enter:accept-non-empty",
        f"--prompt={prompt}", f"--header={header}",
    ]
    if compact:
        args.extend(["--padding=0", "--border=none", "--height=100%", "--no-info"])
    result = subprocess.run(args, input=b"".join(records), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    if result.returncode in (130, -signal.SIGINT):
        return None
    if result.returncode or result.stdout not in records:
        sys.exit(f"{command}: fzf failed or returned an invalid selection; use --list")
    return result.stdout


def write_output(command, output):
    """Flush a complete byte listing or selection, tolerating a closed pipe."""
    try:
        sys.stdout.buffer.write(output)
        sys.stdout.flush()
    except OSError as error:
        # Python flushes stdout again at shutdown.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        if not isinstance(error, BrokenPipeError):
            sys.exit(f"{command}: could not write output")
    return 0
