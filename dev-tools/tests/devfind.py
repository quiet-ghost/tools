#!/usr/bin/python3 -I
"""CLI integration tests with synthetic roots and a private tool path."""

import json
import os
from pathlib import Path
import pty
import subprocess
import tempfile
import termios
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/devfind"

STUB = """#!/usr/bin/python3 -I
import json, os, subprocess, sys
from pathlib import Path
base = Path(__file__).parent.parent
args = sys.argv[1:]
if any(k.startswith("FZF_DEFAULT_") or k in ("BASH_ENV", "ENV", "RIPGREP_CONFIG_PATH")
       for k in os.environ):
    (base / "unsafe").touch()
"""

FZF = r"""
rows = sys.stdin.buffer.read().splitlines(keepends=True)
(base / "rows").write_bytes(b"".join(rows))
(base / "options").write_text(json.dumps(args))
mode = (base / "mode").read_text()
if mode == "cancel":
    sys.exit(130)
row = rows[-1]
if mode == "forge":
    row = row.split(b"\t")[0] + b"\t[projects] invented\n"
elif mode == "double":
    row += row
elif mode == "truncate":
    row = row[:-1]
elif mode in ("preview", "change", "swap"):
    meta = Path(os.environ["DEVFIND_METADATA"])
    assert os.readlink(meta).startswith("/memfd:") and b"FINDME" not in meta.read_bytes()
    folder = base / "home/dev/projects/src"
    if mode == "change":
        (folder / "PICKME").write_bytes(b"forbidden replacement")
    if mode == "swap":
        folder.rename(base / "old")
        folder.symlink_to(base / "outside")
    command = next(a.split("=", 1)[1] for a in args if a.startswith("--preview="))
    number = row.partition(b"\t")[0]
    assert number.isdigit() and "{1}" in command
    assert "PICKME" not in command and "FINDME" not in command and "{}" not in command
    os.environ.update(FZF_PREVIEW_LINES="24", FZF_PREVIEW_COLUMNS="60")
    result = subprocess.run(["/bin/bash", "-c", command.replace("{1}", number.decode())],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    (base / "preview").write_bytes(result.stdout + result.stderr)
sys.stdout.buffer.write(row)
"""

BGREP = r"""
mode = (base / "mode").read_text()
if args in (["--version"], ["-V"]):
    print("bgrep 0.1.8" if mode == "version" else "bgrep 0.1.7")
    sys.exit()
data = sys.stdin.buffer.read()
with (base / "searched").open("ab") as log:
    log.write(data)
if (mode == "version" or not {"-", "-F", "--no-config", "-e"} <= set(args)
        or args[args.index("-e") + 1] != "needle" or any(str(base) in arg for arg in args)):
    (base / "unsafe").touch()
if mode == "error":
    print("private-diagnostic", file=sys.stderr)
    sys.exit(2)
if mode == "noise":
    print("private-diagnostic", file=sys.stderr)
    sys.exit(1)
if mode == "bad":
    print("not-a-line")
else:
    print("1:needle")
"""


RG = r"""
if "--files" in args:
    os.execv("/usr/bin/rg", ["rg", *args])
mode = (base / "mode").read_text()
if mode == "fast":
    (base / "unsafe").touch()
    sys.exit(2)
if mode == "noise":
    print("private-diagnostic", file=sys.stderr)
print("2:needle" if mode == "bad" else "1:needle")
"""


class Devfind(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="devfind-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.projects = self.home / "dev/projects"
        self.projects.mkdir(parents=True)
        self.config = self.base / "config"
        self.config.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name in ("fd", "rg", "bash", "sh", "python3"):
            (self.bin / name).symlink_to("/usr/bin/" + name)
        self.stub("bfd", '(base / "unsafe").touch()')
        self.stub("fzf", FZF)
        self.stub("nvim", """
(base / "editor").write_text(json.dumps(args))
(base / "shell").write_text(os.environ["SHELL"])
""")
        self.stub("bat", r"""
(base / "bat").write_text(json.dumps(args))
data = sys.stdin.buffer.read()
(base / "stdin").write_bytes(data)
padding = b" " * 40 if any(a.startswith("--highlight-line") for a in args) else b""
sys.stdout.buffer.write(data.replace(b"FINDME", b"\x1b[31mFINDME\x1b[0m" + padding))
""")
        self.env = dict(HOME=str(self.home), XDG_CONFIG_HOME=str(self.config),
                        TMPDIR=str(self.base), PATH=str(self.bin), SHELL="/bin/bash",
                        LC_ALL="C.UTF-8", TERM="xterm-256color")

    def stub(self, name, body):
        path = self.bin / name
        # Unlink first: a scanner may still point to the system binary.
        path.unlink(missing_ok=True)
        path.write_text(STUB + body + "\n")
        path.chmod(0o700)

    def put(self, path, data=b"needle\n"):
        path = self.projects / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def cli(self, *args, status=0, tty="", mode="select", size=(36, 120)):
        (self.base / "mode").write_text(mode)
        master, slave = pty.openpty()
        try:
            termios.tcsetwinsize(slave, size)
            proc = subprocess.run([CLI, *args], env=self.env, cwd=self.base, timeout=35,
                                  stdin=slave if "i" in tty else subprocess.DEVNULL,
                                  stdout=slave if "o" in tty else subprocess.PIPE,
                                  stderr=subprocess.PIPE)
            out = proc.stdout
            if "o" in tty:
                os.set_blocking(master, False)
                try:
                    out = os.read(master, 65536).replace(b"\r\n", b"\n")
                except BlockingIOError:
                    out = b""
        finally:
            os.close(slave)
            os.close(master)
        self.assertFalse((self.base / "unsafe").exists())
        self.assertEqual(proc.returncode, status, (args, proc.stderr))
        if status:
            self.assertEqual(out, b"")
            self.assertTrue(proc.stderr)
            if status == 1:
                self.assertTrue(proc.stderr.startswith(b"devfind:"))
            for value in (bytes(self.base), b"private-diagnostic", b"FINDME", b"PICKME",
                          b"needle", b"\x1b"):
                self.assertNotIn(value, proc.stderr)
        else:
            self.assertEqual(proc.stderr, b"")
        return out.decode()

    def test_usage(self):
        for flag in ("-h", "--help"):
            self.assertIn("--list", self.cli(flag))
        for args in ((), ("",), ("two", "args"), ("--list", "--help"), ("--bad",),
                     ("-r",), ("-r", "other", "x"), ("-c", "a\nb"), ("-c", "\r"),
                     ("é" * 513,)):
            with self.subTest(args=args):
                self.cli(*args, status=2)

    def test_roots_and_order(self):
        for directory in ("projects", "worktrees", "tools", "school"):
            self.put(self.home / "dev" / directory / "z.txt")
        self.put(self.home / ".dotfiles/z.txt")
        self.put("a/B.txt")
        self.put("z.txt-dir/no")
        self.assertEqual(self.cli("--list", ".txt"),
                         "[projects] a/B.txt\n[projects] z.txt\n[worktrees] z.txt\n"
                         "[tools] z.txt\n[school] z.txt\n[dotfiles] z.txt\n")
        self.put(self.base / "other root/only.txt")
        self.env["DEVFIND_TOOLS_ROOT"] = str(self.base / "other root")
        self.assertEqual(self.cli("--root", "tools", ".txt"), "[tools] only.txt\n")

    def test_missing_and_empty(self):
        self.assertEqual(self.cli("nothing"), "")
        self.cli("-r", "school", "FINDME", status=1)
        self.projects.rmdir()
        self.cli("FINDME", status=1)

    def test_literal_and_escaped(self):
        query = "-Ω [.*] $(>unsafe) ' "
        self.put(query + "\\\t\n\x1b", f"{query.lower()}\r\n{query}\r\n{query}".encode())
        row = "[projects] " + query + r"\\\t\n\x1b"
        self.assertEqual(self.cli("--", query), row + "\n")
        self.assertEqual(self.cli("--content", "--", query), f"{row}:2\n{row}:3\n")
        self.put(os.fsdecode(b"invalid-\xff"))
        self.assertEqual(self.cli("invalid-"), "[projects] invalid-\\xff\n")
        self.put(os.fsdecode(b"space-\xa0"))
        self.put("space-\u00a0")
        self.assertEqual(self.cli("space-"), "[projects] space-\\xa0\n[projects] space-\\u00a0\n")
        self.assertEqual(self.cli("-c", "needle "), "")

    def test_cap(self):
        for index in range(201):
            self.put(f"match-{index:03}", b"line\n" * 201)
        self.assertEqual(self.cli("match-"), "".join(
            f"[projects] match-{i:03}\n" for i in range(200)))
        self.assertEqual(self.cli("-c", "line"), "".join(
            f"[projects] match-000:{i}\n" for i in range(1, 201)))

    def test_prefilter_and_ignores(self):
        self.put("visible.txt")
        for path, rule in ((".gitignore", "git"), (".ignore", "common"), (".rgignore", "rg"),
                           (".fdignore", "fd"), (self.config / "fd/ignore", "user-fd"),
                           (self.config / "git/ignore", "user-git"),
                           (self.projects.parent / ".gitignore", "parent")):
            self.put(path, f"{rule}.txt\n!*.pem\n!.env*\n!tokens.txt\n".encode())
            self.put(rule + ".txt", b"forbidden needle")
        for path in (".env.local.txt", ".hidden/a.txt", "tokens.txt", "Credentials.d/f.txt",
                     "api-key.txt", "private_key.txt", "SECRETS-old/a.txt", "id_rsa.pub",
                     "access_key.json", "vault.yaml", "cert.pem.old", "server.key.bak",
                     "auth.json", "a.pem", "p.KEY", "node_modules/a.txt", "dist/a.txt",
                     "target/a.txt", "a.png", "d/" * 32 + "a.txt"):
            self.put(path, b"forbidden needle")
        for name, suffix in (("nul", b"\0"), ("bytes", b"\xff"), ("big", b"x" * 1048576)):
            self.put(name + ".txt", b"forbidden needle" + suffix)
        outside = self.put(self.base / "outside/a.txt", b"forbidden needle")
        os.link(self.projects / ".env.local.txt", self.projects / "alias.txt")
        (self.projects / "link.txt").symlink_to(outside)
        (self.projects / "dir").symlink_to(outside.parent)
        os.mkfifo(self.projects / "pipe.txt")
        self.stub("bgrep", BGREP)
        self.assertEqual(self.cli(".txt"), "[projects] visible.txt\n")
        self.assertEqual(self.cli("-c", "needle"), "[projects] visible.txt:1\n")
        data = (self.base / "searched").read_bytes()
        self.assertIn(b"needle", data)
        self.assertNotIn(b"forbidden", data)

    def test_dotfiles(self):
        root = self.home / ".dotfiles"
        allowed = [".config/nvim/lua/init.lua", "docs/info.lua", "terminal/.config/kitty/a.lua"]
        for path in allowed + [".config/other/a.lua", ".config/nvim/.hidden/a.lua",
                               "one/two/.config/fish/a.lua", ".config/nvim/password.lua"]:
            self.put(root / path)
        self.put("nvim/.config/nvim/init.lua")
        self.assertEqual(self.cli("-c", "needle"),
                         "".join(f"[dotfiles] {path}:1\n" for path in allowed))

    def test_unsafe_roots_never_scanned(self):
        for tool in ("fd", "rg"):
            self.stub(tool, '(base / "unsafe").touch()')
        (self.base / "link").symlink_to(self.home)
        for name in (".config", ".dotfiles", "SECRETS-old"):
            (self.home / name).mkdir()
        for root in ("/", "/tmp", "/proc/self", "/sys/kernel", "/dev/shm", self.base,
                     self.home, self.home / "dev", self.home / ".config", self.home / ".dotfiles",
                     self.home / "SECRETS-old",
                     self.base / "link/dev/projects", "home/dev/projects", f"{self.projects}/.",
                     f"{self.projects}/../projects"):
            with self.subTest(root=root):
                self.env["DEVFIND_PROJECTS_ROOT"] = str(root)
                self.cli("-r", "projects", "FINDME", status=1)
        self.env["DEVFIND_DOTFILES_ROOT"] = str(self.home / ".config")
        self.cli("-r", "dotfiles", "FINDME", status=1)

    def test_malformed_scanners(self):
        self.put("FINDME")
        for name in ("fd", "rg"):
            for tail in (b"./unterminated", b"./../outside\0", b"/absolute\0", b"\0"):
                with self.subTest(tool=name, tail=tail):
                    self.stub(name, f"sys.stdout.buffer.write(b'./FINDME\\0' + {tail!r})")
                    self.cli("FINDME", status=1)
            self.stub(name, r"""
sys.stdout.buffer.write(b"./FINDME\0")
print("private-diagnostic", file=sys.stderr)
sys.exit(2)
""")
            self.cli("FINDME", status=1)
            (self.bin / name).unlink()
            self.cli("FINDME", status=1)
            (self.bin / name).symlink_to("/usr/bin/" + name)

    def test_content_matchers(self):
        self.put("file")
        self.stub("rg", RG)
        for mode in ("bad", "noise"):
            self.cli("-c", "needle", mode=mode, status=1)
        self.stub("bgrep", BGREP)
        self.assertEqual(self.cli("-c", "needle", mode="fast"), "[projects] file:1\n")
        self.assertEqual((self.base / "searched").read_bytes(), b"needle\n")

    def test_bgrep_fallback(self):
        self.put("file", b"first\nneedle\n")
        self.stub("bgrep", BGREP)
        for mode in ("version", "error", "noise", "bad"):
            with self.subTest(mode=mode):
                self.assertEqual(self.cli("-c", "needle", mode=mode), "[projects] file:2\n")
                if mode != "version":
                    (self.base / "searched").unlink()

    def test_list_without_picker(self):
        self.put("name")
        for tty in ("", "i", "o", "io"):
            args = ["--list"] if tty == "io" else []
            self.assertEqual(self.cli(*args, "name", tty=tty), "[projects] name\n")
        self.assertEqual(self.cli("missing", tty="io"), "")
        for log in ("rows", "bat", "editor"):
            self.assertFalse((self.base / log).exists())

    def test_small_terminal(self):
        self.put("PICKME")
        self.cli("PICKME", tty="io", mode="cancel", size=(10, 40))
        options = json.loads((self.base / "options").read_text())
        self.assertFalse(any(arg.startswith("--preview=") for arg in options))

    def test_preview_and_open(self):
        startup = self.put(self.base / "startup", b": >unsafe\n")
        for name in ("fzf", "nvim", "bat"):
            self.put(self.base / name, b"#!/bin/bash\n: >unsafe\n").chmod(0o700)
        self.env["PATH"] = ".::" + str(self.bin)
        self.env.update(SHELL="/bin/sh", BASH_ENV=str(startup), ENV=str(startup),
                        RIPGREP_CONFIG_PATH=str(startup),
                        FZF_DEFAULT_COMMAND=": >unsafe", FZF_DEFAULT_OPTS_FILE=str(startup),
                        FZF_DEFAULT_OPTS="--bind=start:execute(: >unsafe)")
        self.put("first", b"FINDME")
        path = self.put("src/-PICKME '$(>unsafe)\t\n.py",
                        b"before\n" * 100 + b"FINDME\n" + b"after\n" * 100)
        self.cli("-c", "FINDME", tty="io", mode="preview")
        rows = (self.base / "rows").read_text().splitlines()
        self.assertEqual([r.split("\t", 1)[1] for r in rows],
                         ["[projects] first:1", r"[projects] src/-PICKME '$(>unsafe)\t\n.py:101"])
        options = json.loads((self.base / "options").read_text())
        self.assertIn("--with-nth=2..", options)
        self.assertIn("--border=rounded", options)
        excerpt = (self.base / "stdin").read_bytes().splitlines()
        self.assertLess(len(excerpt), 100)
        self.assertRegex((self.base / "preview").read_bytes(), rb"(?m)^> +101 +\x1b\[31mFINDME")
        bat = " ".join(json.loads((self.base / "bat").read_text())).replace("=", " ")
        self.assertIn("--file-name ", bat)
        self.assertEqual(json.loads((self.base / "editor").read_text()), ["+101", "--", str(path)])
        self.assertEqual((self.base / "shell").read_text(), "/bin/sh")

    def test_plain_preview_and_filename_open(self):
        (self.bin / "bat").unlink()
        path = self.put("PICKME", b"\x1b[31mvisible\n")
        self.cli("PICKME", tty="io", mode="preview")
        preview = (self.base / "preview").read_bytes()
        self.assertIn(b"visible", preview)
        self.assertNotIn(b"\x1b", preview)
        self.assertEqual(json.loads((self.base / "editor").read_text()), ["--", str(path)])

    def test_cancel_invalid_choice_and_stale_file(self):
        self.put("src/PICKME")
        self.put(self.base / "outside/PICKME", b"forbidden")
        for mode in ("cancel", "forge", "double", "truncate", "change", "swap"):
            with self.subTest(mode=mode):
                self.cli("PICKME", tty="io", mode=mode, status=0 if mode == "cancel" else 1)
                self.assertFalse((self.base / "editor").exists())
                self.assertFalse((self.base / "bat").exists())
                if mode in ("change", "swap"):
                    self.assertNotIn(b"forbidden", (self.base / "preview").read_bytes())


if __name__ == "__main__":
    unittest.main()
