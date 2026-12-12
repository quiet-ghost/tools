"""Emit the validated scan root and newest relative paths as NUL records."""

import os
import re
import shutil
import stat
import subprocess
import sys
import time


MAX_DEPTH = 32
MAX_MATCHES = 10_000
MAX_ROWS = 200
SENSITIVE_PREFIXES = (
    b".", b"id_rsa", b"id_ed25519", b"id_ecdsa", b"id_dsa", b"id_ed448",
    b"private_key", b"private-key", b"privatekey", b"api_key", b"api-key",
    b"kubeconfig", b"auth.json",
)
SENSITIVE_SUFFIXES = (
    b".pem", b".key", b".p12", b".pfx", b".jks", b".gpg", b".kdbx",
    b".kdb", b".keystore", b".ppk", b".asc", b".pgp", b".pkcs8",
    b".pkcs12", b".p8", b".der", b".ovpn", b".age",
)
SENSITIVE_WORDS = (
    b"credential", b"secret", b"password", b"passwd", b"passphrase",
)


def sensitive_name(name):
    name = name.lower()
    return (name.startswith(SENSITIVE_PREFIXES) or name.endswith(SENSITIVE_SUFFIXES)
            or re.search(rb"tokens?(?![a-z])", name) is not None
            or any(word in name for word in SENSITIVE_WORDS))


def root_device(root):
    path = b""
    for part in root[1:].split(b"/"):
        path += b"/" + part
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError
    return info.st_dev


def scan_root(raw, home):
    if not raw or b".." in raw.split(b"/") or not os.path.isabs(home):
        raise ValueError
    root = b"/" + os.path.abspath(raw).lstrip(b"/")
    parts = root[1:].split(b"/")
    if len(parts) < 2 or parts[0] in (b"dev", b"proc", b"sys") or any(map(sensitive_name, parts)):
        raise ValueError
    for base in (os.path.abspath(home), os.path.realpath(home)):
        if os.path.commonpath([base, root]) == root or root == os.path.join(base, b"dev"):
            raise ValueError
    root_device(root)
    if not os.access(root, os.R_OK | os.X_OK):
        raise ValueError
    return root


def inside_git(path):
    while True:
        marker = os.path.join(path, b".git")
        try:
            mode = os.lstat(marker).st_mode
        except FileNotFoundError:
            if path == b"/":
                return False
            path = os.path.dirname(path)
            continue
        return stat.S_ISDIR(mode) or stat.S_ISREG(mode)


def global_fd_ignore(home):
    configs = [os.path.join(home, b".config")]
    if os.environb.get(b"XDG_CONFIG_HOME"):
        configs.append(os.environb[b"XDG_CONFIG_HOME"])
    return any(os.path.lexists(os.path.join(path, b"fd/ignore")) for path in configs)


def run_scanner(tool, args, root):
    binary = shutil.which(tool)
    if not binary or not os.path.isabs(binary):
        raise OSError
    # A failed scanner may have raced a directory replacement before fallback.
    root_device(root)
    result = subprocess.run([binary, *args], cwd=root, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=15, check=True)
    if result.stderr:
        raise ValueError
    return result.stdout


def recent_paths(root, output, duration_ns):
    records = output.split(b"\0")
    if records.pop():
        raise ValueError
    if len(records) > MAX_MATCHES:
        raise OverflowError
    if len(set(records)) != len(records):
        raise ValueError

    cutoff = time.time_ns() - duration_ns
    device = root_device(root)
    matches = []
    for record in records:
        relative = record[2:]
        parts = relative.split(b"/")
        if (not record.startswith(b"./") or len(parts) > MAX_DEPTH
                or any(part in (b"", b".", b"..") for part in parts)):
            raise ValueError
        # Ignore negations can make otherwise hidden or sensitive names visible.
        if any(map(sensitive_name, parts)):
            continue
        path = root
        for part in parts[:-1]:
            path += b"/" + part
            info = os.lstat(path)
            if info.st_dev != device or not stat.S_ISDIR(info.st_mode):
                raise ValueError
        info = os.lstat(path + b"/" + parts[-1])
        if info.st_dev != device or not stat.S_ISREG(info.st_mode):
            raise ValueError
        if cutoff <= info.st_mtime_ns <= time.time_ns():
            matches.append((-info.st_mtime_ns, relative))
    return [path for _, path in sorted(matches)[:MAX_ROWS]]


def discover(root, home, window):
    unit = window[-1]
    duration_ns = int(window[:-1]) * {"m": 60, "h": 3600, "d": 86400}[unit] * 10**9
    within = window[:-1] + "min" if unit == "m" else window
    args = [
        "-t", "f", "-0", "--one-file-system", "--show-errors", "--max-depth", str(MAX_DEPTH),
        "--max-results", str(MAX_MATCHES + 1), "--changed-within", within, "--changed-before", "0s",
    ]
    git = inside_git(root)
    if not git:
        args.append("--no-require-git")
    args.extend(["", "."])
    # Only this bfd version and ignore context have fd-compatible semantics.
    if git and not global_fd_ignore(home):
        try:
            if run_scanner("bfd", ["--version"], root) == b"bfd 0.1.2\n":
                return recent_paths(root, run_scanner("bfd", args, root), duration_ns)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return recent_paths(root, run_scanner("fd", args, root), duration_ns)


def main():
    _, window, raw = sys.argv
    if not re.fullmatch(r"[1-9][0-9]{0,2}[mhd]", window):
        raise ValueError
    home = os.environb.get(b"HOME", b"")
    root = scan_root(os.fsencode(raw), home)
    paths = discover(root, home, window)
    sys.stdout.buffer.write(b"\0".join([root, *paths, b""]))


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, ValueError, OverflowError):
        sys.exit("recent: cannot scan files safely")
    except KeyboardInterrupt:
        sys.exit("recent: scan interrupted")
