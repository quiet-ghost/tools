"""Discover devfind candidates and validate files before use."""

import os
import re
import resource
import shutil
import stat
import subprocess
import time
from bisect import bisect_right
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace


ROOTS = {
    "projects": "dev/projects",
    "worktrees": "dev/worktrees",
    "tools": "dev/tools",
    "school": "dev/school",
    "dotfiles": ".dotfiles",
}
MAX_DEPTH = 32
MAX_FILES = 100_000
MAX_ROWS = 200
MIB = 1024 * 1024
CONFIG_DIRS = {b"nvim", b"alacritty", b"kitty", b"ghostty", b"hypr", b"tmux", b"fish"}
EXCLUDE = (".git", "node_modules", "target", "dist")
SENSITIVE = re.compile(
    rb"credential|secret|password|passwd|passphrase|vault|tokens?(?![a-z])|(?:api|private|access)[-_. ]?key"
    rb"|^(?:id_rsa|id_ed25519|id_ecdsa|id_dsa|id_ed448|kubeconfig|auth\.json)"
    rb"|(?:^|\.)env(?:rc|$|[._-])"
    rb"|\.(?:pem|key|p12|pfx|jks|gpg|kdbx?|keystore|ppk|asc|pgp|pkcs8|pkcs12|p8|der|ovpn|age)(?:$|[._ ~-])",
    re.I,
)
BINARY = re.compile(
    rb"\.(?:png|jpe?g|gif|bmp|webp|ico|tiff?|heic|avif|pdf|psd|mp[34]|m4a|mov|wav|ogg|flac|"
    rb"avi|webm|mkv|ttf|woff2?|otf|zip|gz|tgz|tar|bz2|xz|7z|rar|zst|jar|war|class|pyc|pyo|"
    rb"exe|dll|dylib|so|bin|o|a|wasm|db|sqlite3?|docx?|xlsx?|pptx?)$",
    re.I,
)


@dataclass(frozen=True)
class Hit:
    """Relative path plus identity at discovery; line zero denotes a filename hit."""

    label: str
    relative: str
    line: int
    device: int
    inode: int
    mtime_ns: int
    size: int


def _visible(part):
    return (not part.startswith(b".") and not SENSITIVE.search(part)
            and os.fsdecode(part) not in EXCLUDE)


def _root(label):
    home = os.environ.get("HOME", "")
    if label not in ROOTS or not os.path.isabs(home):
        raise ValueError
    raw = os.environ.get(f"DEVFIND_{label.upper()}_ROOT", os.path.join(home, ROOTS[label]))
    parts = [part for part in raw.split("/") if part]
    if (not raw.startswith("/") or len(parts) < 2 or parts[0] in ("dev", "proc", "sys")
            or "." in parts or ".." in parts):
        raise ValueError
    root = "/" + "/".join(parts)
    for base in (os.path.abspath(home), os.path.realpath(home)):
        if os.path.commonpath((base, root)) == root or root == os.path.join(base, "dev"):
            raise ValueError
    if label == "dotfiles" and parts[-1] == ".dotfiles":
        parts.pop()
    if not all(_visible(os.fsencode(part)) for part in parts):
        raise ValueError
    return root


@contextmanager
def _directory(parts, parent=None):
    # Pin each ancestor rather than following a path replaced during discovery.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open("/", flags) if parent is None else os.dup(parent)
    try:
        device = os.fstat(fd).st_dev
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if parent is not None and os.fstat(fd).st_dev != device:
                raise ValueError
        yield fd
    finally:
        os.close(fd)


def run_tool(tool, args, deadline, *, cwd=None, data=b"", limit=32 * MIB):
    """Return (exit code, stdout) before the monotonic deadline; reject stderr or overflow."""
    binary = shutil.which(tool)
    if not binary or not os.path.isabs(binary):
        raise OSError

    # Bound both streams even if a scanner ignores its own result limit.
    def bound_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    with os.fdopen(os.memfd_create("devfind-out"), "rb") as out, \
            os.fdopen(os.memfd_create("devfind-err"), "rb") as err:
        result = subprocess.run([binary, *args], cwd=cwd, input=data, stdout=out, stderr=err,
                                preexec_fn=bound_output, timeout=deadline - time.monotonic())
        if os.fstat(err.fileno()).st_size or os.fstat(out.fileno()).st_size >= limit:
            raise ValueError
        out.seek(0)
        return result.returncode, out.read(limit)


def _records(tool, root_fd, label, deadline):
    args = ["--one-file-system", "--max-depth", str(MAX_DEPTH), "--no-require-git", "-0"]
    if label == "dotfiles":
        args.append("--hidden")
    if tool == "fd":
        for name in EXCLUDE:
            args.extend(["--exclude", name])
        args.extend(["-t", "f", "--show-errors", "--max-results", str(MAX_FILES + 1), "", "."])
    else:
        for name in EXCLUDE:
            args.extend(["-g", "!" + name])
        args.extend(["--no-config", "--files", "."])
    code, output = run_tool(tool, args, deadline, cwd=f"/proc/self/fd/{root_fd}")
    if code != (1 if tool == "rg" and not output else 0):
        raise ValueError
    if output.count(b"\0") > MAX_FILES:
        raise ValueError
    records = output.split(b"\0")
    if records.pop():
        raise ValueError
    paths = set()
    for record in records:
        relative = record[2:]
        parts = relative.split(b"/")
        if (not record.startswith(b"./") or len(parts) > MAX_DEPTH or relative in paths
                or any(part in (b"", b".", b"..") for part in parts)):
            raise ValueError
        paths.add(relative)
    return paths


def _allowed(label, relative):
    parts = relative.split(b"/")
    if BINARY.search(parts[-1]):
        return False
    if label == "dotfiles" and b".config" in parts:
        index = parts.index(b".config")
        if index > 1 or len(parts) < index + 3 or parts[index + 1] not in CONFIG_DIRS:
            return False
        parts.pop(index)
    return all(map(_visible, parts))


def _candidates(root_fd, label, deadline):
    paths = _records("fd", root_fd, label, deadline) & _records("rg", root_fd, label, deadline)
    return sorted(path for path in paths if _allowed(label, path))


def _identity(info):
    if info.st_nlink != 1:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def _read(root_fd, label, relative, remaining, expected=None):
    parts = relative.split(b"/")
    with _directory(parts[:-1], root_fd) as parent:
        info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_dev != os.fstat(parent).st_dev:
            raise ValueError
        # Another name for this inode could be ignored or outside the root.
        if info.st_nlink != 1 and expected is None:
            return None, b""
        hit = Hit(label, os.fsdecode(relative), 0, *_identity(info))
        if expected is not None and hit != replace(expected, line=0):
            raise ValueError
        if hit.size > MIB:
            return None, b""
        if hit.size > remaining:
            raise ValueError
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if _identity(os.fstat(fd)) != _identity(info):
                raise ValueError
            data = stream.read(hit.size)
            if len(data) != hit.size or _identity(os.fstat(fd)) != _identity(info):
                raise ValueError
    if b"\0" not in data:
        try:
            data.decode("utf-8")
            return hit, data
        except UnicodeDecodeError:
            pass
    return None, data


def _grep(tool, query, data, deadline):
    args = ["--no-config", "--color=never", "--no-heading", "-n", "-F",
            "-m", str(MAX_ROWS), "-E", "none", "-e", query, "-"]
    code, output = run_tool(tool, args, deadline, data=data, limit=len(data) + 8192)
    if code != (0 if output else 1) or output.count(b"\n") > MAX_ROWS:
        raise ValueError
    rows = output.split(b"\n")
    if rows.pop():
        raise ValueError
    # Reject even a plausible but incomplete set of numbered matches.
    needle = query.encode("utf-8")
    cursor = number = 0
    numbers = []
    for row in rows:
        pos = data.find(needle, cursor)
        if pos < 0:
            raise ValueError
        number += data.count(b"\n", cursor, pos) + 1
        start = max(cursor, data.rfind(b"\n", cursor, pos) + 1)
        cursor = data.index(b"\n", pos) + 1
        if row != str(number).encode() + b":" + data[start:cursor - 1]:
            raise ValueError
        numbers.append(number)
    if len(numbers) < MAX_ROWS and data.find(needle, cursor) >= 0:
        raise ValueError
    return numbers


def _batches(files):
    batch, starts, data = [], [], bytearray()
    line = 1
    for hit, text in files:
        if not text:
            continue
        if not text.endswith(b"\n"):
            text += b"\n"
        starts.append(line)
        batch.append(hit)
        data.extend(text)
        line += text.count(b"\n")
        if len(data) >= MIB or len(batch) >= 1024:
            yield batch, starts, bytes(data)
            batch, starts, data = [], [], bytearray()
            line = 1
    if batch:
        yield batch, starts, bytes(data)


def _content_hits(batches, query, deadline):
    fast = False
    if shutil.which("bgrep"):
        try:
            fast = run_tool("bgrep", ["--version"], min(deadline, time.monotonic() + 2),
                            limit=4096) == (0, b"bgrep 0.1.7\n")
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    for batch, starts, data in batches:
        if fast:
            try:
                numbers = _grep("bgrep", query, data, min(deadline, time.monotonic() + 3))
            except (OSError, ValueError, subprocess.SubprocessError):
                fast = False
        if not fast:
            numbers = _grep("rg", query, data, deadline)
        for number in numbers:
            index = bisect_right(starts, number) - 1
            yield replace(batch[index], line=number - starts[index] + 1)


def _files(root_fd, label, query, content, deadline):
    remaining = 128 * MIB
    for relative in _candidates(root_fd, label, deadline):
        if not content and os.fsencode(query) not in os.path.basename(relative):
            continue
        hit, data = _read(root_fd, label, relative, remaining)
        remaining -= len(data)
        if hit is not None:
            yield hit, data


def search(query, content, label):
    """Return at most 200 literal matches in root, byte path, then line order."""
    deadline = time.monotonic() + 30
    encoded = query.encode("utf-8") if content else os.fsencode(query)
    if (not query or len(encoded) > 1024 or "\0" in query
            or content and ("\r" in query or "\n" in query)):
        raise ValueError
    hits = []
    with ExitStack() as stack:
        roots = {}
        for name in ROOTS if label is None else [label]:
            path = _root(name)
            try:
                roots[name] = stack.enter_context(_directory(path.split("/")[1:]))
            except FileNotFoundError:
                if label is not None:
                    raise
        if not roots:
            raise ValueError
        groups = (_files(fd, name, query, content, deadline) for name, fd in roots.items())
        if content:
            batches = (batch for files in groups for batch in _batches(files))
            matches = _content_hits(batches, query, deadline)
        else:
            matches = (hit for files in groups for hit, _ in files)
        for hit in matches:
            hits.append(hit)
            if len(hits) == MAX_ROWS:
                return hits
    return hits


def recheck(hit):
    """Reapply ignore policy and identity checks before preview or editor launch."""
    path = _root(hit.label)
    relative = os.fsencode(hit.relative)
    with _directory(path.split("/")[1:]) as root_fd:
        if relative not in _candidates(root_fd, hit.label, time.monotonic() + 30):
            raise ValueError
    # A pinned descriptor can outlive a replaced root on the editor's absolute path.
    with _directory(path.split("/")[1:]) as root_fd:
        current, data = _read(root_fd, hit.label, relative, MIB, hit)
        lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        if current is None or not 0 <= hit.line <= lines:
            raise ValueError
        return os.path.join(path, hit.relative), data
