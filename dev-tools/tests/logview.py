#!/usr/bin/python3 -I
"""Exercise logview with synthetic NDJSON, private tools and a controlling tty."""

import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest


sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsonview import CLIPBOARD, FORMATTER, STUB, controlling_tty


CLI = Path(__file__).resolve().parents[1] / "bin/logview"
FZF = r"""
listing = "--prompt=logview> " in args
assert "--with-nth=3.." in args and "--delimiter=\t" in args and "--no-sort" in args
assert any(a.startswith("--header=") for a in args)
assert listing or "--prompt=jsonview> " in args
assert os.environ["SHELL"] == "/bin/bash"
if listing:
    assert "--with-shell=/bin/bash -p -c" in args
    assert "--bind=enter:accept-non-empty" in args
    assert not any(a.startswith(("--header-lines", "--expect")) for a in args)
rows = {}
for row in data.splitlines(keepends=True):
    number, label = row.split(b"\t\0\t")
    assert number.isdigit() and number not in rows and row.endswith(b"\n")
    assert label[:-1].decode().isprintable()
    if listing:
        assert int(number) > 0 and label.split()[0] == number
    rows[number] = row
with (base / "screens").open("a") as log:
    print(json.dumps([args, data.decode()]), file=log)
steps = (base / "steps").read_text().splitlines()
key, index, *action = steps.pop(0).split()
row = rows[index.encode()]
if action:
    command = next(a.split("=", 1)[1] for a in args if a.startswith("--preview="))
    assert "{1}" in command and "{}" not in command and not (base / "unsafe").exists()
    paths = [p for p in os.environ.values() if p.startswith("/proc/") and "/fd/" in p]
    assert paths
    for path in paths:
        assert os.readlink(path).startswith("/memfd:")
        assert b"HIDDEN" not in Path(path).read_bytes()
    os.environ.update(FZF_CURRENT_ITEM="PAYLOAD", FZF_QUERY="PAYLOAD", FZF_PREVIEW_LINES="24")
    line = "0" + index if action == ["invalid-preview"] else index
    command = command.replace("{1}", "'" + line + "'")
    preview = subprocess.run(["/bin/bash", "-p", "-c", command],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
    assert not preview.stderr and preview.returncode == 0
    (base / "preview").write_bytes(preview.stdout)
(base / "steps").write_text("\n".join(steps))
if key == "cancel":
    sys.exit(130)
if key == "forge":
    row = row[:-1] + b" changed\n"
if key == "prefix" or not listing:
    row = (b"" if key in ("enter", "prefix") else key.encode()) + b"\n" + row
sys.stdout.buffer.write(row)
"""


def terminal(rows, columns):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
    return master, slave


class Logview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="logview-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.stub("fzf", FZF)
        self.stub("wl-copy", CLIPBOARD)
        self.env = dict(HOME=tmp.name, TMPDIR=tmp.name, PATH=str(self.bin),
                        LC_ALL="C.UTF-8", TERM="xterm-256color")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB + body + "\n")
        path.chmod(0o700)

    def cli(self, *args, data=b"{}", status=0, line=None, steps=None, size=(36, 120),
            detached=False, copied=None, stdout=subprocess.PIPE):
        for name in ("calls", "screens", "preview", "copied"):
            (self.base / name).unlink(missing_ok=True)
        (self.base / "steps").write_text(steps or "")
        tty = steps is not None or detached
        master, slave = terminal(*size)
        try:
            proc = subprocess.run([CLI, *args], cwd=self.base, env=self.env, timeout=15,
                                  start_new_session=True,
                                  preexec_fn=controlling_tty if steps is not None else None,
                                  stdin=slave if data is None else None, input=data,
                                  stdout=slave if tty else stdout, stderr=subprocess.PIPE)
            out = proc.stdout or b""
            if tty and select.select([master], [], [], 0)[0]:
                out = os.read(master, 65536).replace(b"\r\n", b"\n")
        finally:
            os.close(slave)
            os.close(master)
        self.assertFalse((self.base / "unsafe").exists())
        self.assertEqual(proc.returncode, status, proc.stderr)
        if status:
            self.assertEqual(out, b"")
            self.assertTrue(proc.stderr)
            if status == 2:
                self.assertEqual(proc.stderr, b"Usage: logview [--list] [--level LEVEL] "
                                 b"[--filter TEXT] [--] [FILE|-]\n")
            else:
                self.assertTrue(proc.stderr.startswith(b"logview: "))
        else:
            self.assertEqual(proc.stderr, b"")
        if line:
            self.assertRegex(proc.stderr.decode(), rf"^logview: line {line}: [^\n]+\n$")
        for marker in (b"HIDDEN", b"private-diagnostic", b"Traceback",
                       bytes(self.base), b"\x1b"):
            self.assertNotIn(marker, proc.stderr + out)
        clip = self.base / "copied"
        self.assertEqual(clip.read_bytes() if clip.exists() else None, copied)
        self.assertEqual((self.base / "steps").read_text(), "")
        if not steps:
            self.assertFalse((self.base / "calls").exists())
        return out.decode()

    def screens(self):
        return [json.loads(line) for line in (self.base / "screens").read_text().splitlines()]

    def test_input_and_output_modes(self):
        data = b' \t\r\n{}\n\n{"msg":"first"}\r\n{"msg":"first"}'
        expected = "".join(f"{n:7}  {'-':24}  {'-':8}  {msg}\n"
                           for n, msg in ((2, "{}"), (4, "first"), (5, "first")))
        (self.base / "-file").write_bytes(data)
        self.assertEqual(self.cli("--", "-file"), expected)
        self.assertEqual(self.cli("-", data=data, detached=True), expected)
        self.assertEqual(self.cli("--list", data=data, steps=""), expected)
        with (self.base / "out").open("wb") as out:
            self.cli(data=data, stdout=out)
        self.assertEqual((self.base / "out").read_text(), expected)
        for empty in (b"", b" \r\n\t", b'{"level":"info"}'):
            self.assertEqual(self.cli("--level", "warn", data=empty, steps=""), "")

    def test_usage_and_file_errors(self):
        for flag in ("-h", "--help"):
            self.assertIn("Usage: logview", self.cli(flag, data=None, steps=""))
        self.cli(data=None, steps="", status=2)
        for args in (("--help", "-"), ("--bad",), ("a", "b"), ("--list", "--list"),
                     ("--level",), ("--filter", ""), ("--level", "é" * 513),
                     ("--filter", "x", "--filter", "x"), ("--level", "a", "--level", "b")):
            with self.subTest(args=args):
                self.cli(*args, status=2)
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        target = self.base / "valid"
        target.write_bytes(b"{}\n")
        link = self.base / "link"
        link.symlink_to(target)
        for path in (self.base / "HIDDEN", self.base, fifo, link):
            self.cli(path, status=1)
        (self.base / "HIDDEN").write_bytes(b"{}\n\n{")
        self.cli("HIDDEN", line=3, status=1)
        self.env["PATH"] = str(self.base / "missing")
        self.cli(steps="", status=1)

    def test_nonblocking_stdin_never_emits_a_valid_prefix(self):
        reader, writer = os.pipe()
        try:
            os.set_blocking(reader, False)
            os.write(writer, b'{"msg":"visible"}\n')
            proc = subprocess.run([CLI, "--list"], cwd=self.base, env=self.env,
                                  stdin=reader, capture_output=True, timeout=5)
        finally:
            os.close(reader)
            os.close(writer)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout, b"")
        self.assertTrue(proc.stderr.startswith(b"logview: "))

    def test_aliases_and_decoded_filters_before_clipping(self):
        data = b"\n".join((
            br'{"time":"a","timestamp":"b","level":"info","message":"first","msg":"other"}',
            br'{"time":[],"timestamp":"b","level":" ","severity":"iNFo","msg":"two"}',
            br'{"@timestamp":3,"severity":" warn ","message":{},"msg":" ","event":false}',
            br'{"ts":"d","level":"information","extra":[{"a.b":"caf\u00e9"},1.00e+90,true]}',
        ))
        rows = self.cli(data=data).splitlines()
        self.assertEqual([r.split() for r in rows[:3]],
                         [["1", "a", "INFO", "first"], ["2", "b", "INFO", "two"],
                          ["3", "3", "WARN", "false"]])
        self.assertIn('{"ts":"d","level":"information","extra":[{"a.b":"café"},1.00e+90,true]}',
                      rows[3])
        for text in ("A.B", "CAFÉ", "1.00E+90", "TrUe"):
            self.assertEqual(self.cli("--filter", text, data=data).splitlines(), rows[3:])
        for text in ("a.*b", 'a.b":"caf', "inf.*"):
            self.assertEqual(self.cli("--filter", text, data=data), "")
        matched = self.cli("--level", "InFo", "--filter", "two", data=data)
        self.assertEqual(matched.splitlines(), rows[1:2])
        self.assertEqual(self.cli("--level", "INFO", data=data).splitlines(), rows[:2])
        self.assertEqual(self.cli("--level", "warn", data=data).splitlines(), rows[2:3])
        long = {"ts": "t" * 25, "level": "warninggg", "msg": "m" * 160 + "é" * 512}
        row = self.cli("--filter", "É" * 512, data=json.dumps(long).encode())
        self.assertEqual(row, f"      1  {'t' * 21}...  WARNI...  {'m' * 157}...\n")

    def test_invalid_lines_never_emit_partial_results(self):
        nested = b'{"password":' + b"[" * 63 + b"0" + b"]" * 63 + b"}"
        self.assertIn("[REDACTED]", self.cli(data=nested))
        prefix = b'{"msg":"visible"}\n' * 300 + b"\r\n"
        for bad in (b"null", b"0", b"[]", b'"HIDDEN"', b"{HIDDEN", b"{} {}", b'{"x":"\xff"}',
                    br'{"password":"\ud800"}', b'{"password":{"a":1,"a":2}}',
                    b'{"password":NaN}',
                    b'{"Bearer HIDDEN":1}', b'{"token HIDDEN":1}', b'{"x":' + nested + b"}"):
            with self.subTest(bad=bad):
                self.cli("--filter", "visible", data=prefix + bad, line=302, status=1)

    def test_limits_include_terminators_blanks_and_filtered_records(self):
        full = b"{}".ljust(65534) + b"\r\n"
        self.assertEqual(len(self.cli(data=full).splitlines()), 1)
        self.cli(data=b"{}" + b" " * 65534 + b"\n", line=1, status=1)
        total = (b" " * 65535 + b"\n") * 127 + full
        self.assertEqual(self.cli(data=total).split()[0], "128")
        self.cli(data=total + b"\n", line=129, status=1)
        records = b"{}\n\n" * 10000
        self.assertEqual(self.cli("--filter", "none", data=records), "")
        self.cli("--filter", "none", data=records + b"{}", line=20001, status=1)

    def test_redaction_precedes_search_preview_and_explicit_copy(self):
        notes = [
            "Bearer HIDDEN", "password HIDDEN", "token HIDDEN", "Authorization: Basic HIDDEN",
            "OAuth HIDDEN", "OAuth2 HIDDEN",
            "userPassword HIDDEN", "PGPASSWORD HIDDEN", "sessionToken HIDDEN",
            "appSecret HIDDEN", "password|HIDDEN", "<password>HIDDEN</password>",
            "token\x00HIDDEN",
            "password\u200bHIDDEN", "https://example.invalid/path?foo=HIDDEN",
            "https://example.invalid/#code=HIDDEN",
        ]
        event = {"password": {"HIDDEN": 1}, "message": "token HIDDEN", "notes": [notes]}
        data = json.dumps(event).encode()
        self.assertEqual(self.cli("--filter", "HIDDEN", data=data, steps=""), "")
        self.assertIn("[REDACTED]", self.cli(data=data))
        masked = {"password": "[REDACTED]", "message": "[REDACTED]",
                  "notes": [["[REDACTED]"] * len(notes)]}
        copied = json.dumps(masked, separators=(",", ":")).encode()
        self.cli(data=data, steps="enter 1 preview\nctrl-y 1\ncancel 1", copied=copied)
        self.assertEqual(json.loads((self.base / "preview").read_bytes()), masked)
        self.assertEqual((self.base / "calls").read_text().splitlines(),
                         ["fzf", "fzf", "wl-copy", "fzf"])

    def test_structured_credentials_are_not_searchable(self):
        headers = [{"name": "Authorization", "value": "HIDDEN"}, ["Authorization", "HIDDEN"]]
        for event in ({"headers": headers}, {"query": {"key": "HIDDEN"}},
                      {"request": {"params": {"key": "HIDDEN"}}}):
            with self.subTest(event=event):
                data = json.dumps(event).encode()
                self.assertEqual(self.cli("--filter", "HIDDEN", data=data), "")
        self.assertIn('{"params":{"limit":20}}', self.cli(data=b'{"params":{"limit":20}}'))

    def test_physical_identity_and_navigation(self):
        data = b'\n{"msg":"same","id":1}\n{"msg":"HIDDEN"}\n{"msg":"same","id":2}'
        steps = ("enter 4 preview\nenter 3\nctrl-b 1\nctrl-b 1\nenter 2\ncancel 1\n"
                 "enter 4\nctrl-p 3\ncancel 2")
        self.cli("--filter", "same", data=data, steps=steps, copied=b'$["id"]')
        screens = self.screens()
        self.assertEqual([r.split("\t")[0] for r in screens[0][1].splitlines()], ["2", "4"])
        for n, position in ((4, 2), (6, 1), (8, 2)):
            args, rows = screens[n]
            self.assertEqual(rows, screens[0][1])
            self.assertIn(f"--bind=load:pos({position})", args)
        self.assertIn("current  2", screens[2][1])
        self.assertEqual(json.loads((self.base / "preview").read_bytes())["id"], 2)
        for action in ("forge", "prefix"):
            self.cli("--filter", "same", data=data, steps=action + " 2", status=1)

    def test_hostile_defaults_filename_filter_and_controls(self):
        startup = self.base / "startup"
        startup.write_text(": >unsafe\n")
        self.env.update(BASH_ENV=str(startup), ENV=str(startup), SHELL=str(startup),
                        FZF_DEFAULT_COMMAND=": >unsafe", FZF_DEFAULT_OPTS_FILE=str(startup),
                        FZF_DEFAULT_OPTS="--bind=start:execute(: >unsafe)",
                        BAT_PAGER=": >unsafe")
        name = "-PAYLOAD ' $(>unsafe)"
        text = "PAYLOAD ' $(>unsafe) `>unsafe` 雪\t\n\x00\x1b\x7f\x85\u202e\u2028"
        (self.base / name).write_text(json.dumps({"msg": text}))
        row = self.cli("--", name)
        self.assertEqual(len(row.splitlines()), 1)
        self.assertTrue(row.rstrip("\n").isprintable())
        self.assertIn("雪", row)
        self.stub("bat", "sys.stdout.buffer.write(data)")
        self.cli("--filter", "PAYLOAD ' $(>unsafe)", "--", name, steps="cancel 1 preview")
        self.assertEqual(json.loads((self.base / "preview").read_bytes()), {"msg": text})

    def test_terminal_sizes(self):
        data = b'{"ts":"stamp","severity":"warn","msg":"message"}'
        for size in ((11, 80), (12, 80), (19, 100), (20, 63), (20, 64), (20, 71), (20, 72),
                     (20, 115), (20, 144)):
            height, width = size
            self.cli(data=data, steps="cancel 1", size=size)
            args, rows = self.screens()[0]
            self.assertEqual("stamp" in rows, width >= 72)
            self.assertIn("message", rows)
            if width < 72:
                self.assertEqual(rows, "1\t\0\t1 WARN message\n")
            has_preview = any(a.startswith("--preview=") for a in args)
            self.assertEqual(has_preview, height >= 20 and width >= 64)
            if has_preview:
                layout = "right,50%" if width >= 144 else "down,45%"
                self.assertIn(f"--preview-window={layout},border-rounded", args)
            for arg in ("--border=none", "--padding=0"):
                self.assertEqual(arg in args, height < 12)

    def test_preview_rejects_noncanonical_line_number(self):
        self.cli(data=b'{"msg":"visible"}', steps="cancel 1 invalid-preview")
        self.assertEqual((self.base / "preview").read_bytes(), b"Preview unavailable\n")

    def test_preview_fallbacks_and_bounds(self):
        def preview(*tools, data=b'{"n":1.00,"ok":true}'):
            self.cli(data=data, steps="cancel 1 preview")
            self.assertEqual((self.base / "calls").read_text().splitlines(), ["fzf", *tools])
            return (self.base / "preview").read_bytes().strip()

        compact = preview()
        self.assertEqual(compact, b'{"n":1.00,"ok":true}')
        self.stub("jq", FORMATTER)
        self.assertIn(b"\n", preview("jq"))
        self.stub("bjq", 'sys.exit("private-diagnostic")')
        self.assertIn(b"\n", preview("bjq", "jq"))
        self.stub("jq", 'print(\'{"n":1,"ok":true}\')')
        self.assertEqual(preview("bjq", "jq"), compact)
        self.stub("bjq", FORMATTER)
        many = preview("bjq", data=json.dumps({"n": list(range(80))}).encode())
        self.assertEqual(len(many.splitlines()), 60)
        long = preview(data=b'{"msg":"' + b"\x7f" * 12000 + b'"}')
        self.assertLessEqual(len(long), 512)
        self.assertTrue(long.endswith(b"..."))

    @unittest.skipUnless(os.access("/usr/bin/fzf", os.X_OK), "system fzf unavailable")
    def test_real_fzf_pipe_enter_back_escape(self):
        tools = self.base / "real"
        tools.mkdir()
        (tools / "fzf").symlink_to("/usr/bin/fzf")
        master, slave = terminal(16, 96)
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with subprocess.Popen([CLI], cwd=self.base, env=dict(self.env, PATH=str(tools)),
                              stdin=subprocess.PIPE, stdout=slave, stderr=subprocess.PIPE,
                              start_new_session=True, preexec_fn=controlling_tty) as proc:
            try:
                proc.stdin.write(b'{"msg":"synthetic"}\n')
                proc.stdin.close()
                keys = ((b"logview>", b"\r"), (b"jsonview>", b"\x02"), (b"logview>", b"\x1b"))
                for prompt, key in keys:
                    deadline = time.monotonic() + 6
                    screen = b""
                    while prompt not in screen or b"synthetic" not in screen:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                            self.fail(f"missing {prompt!r}: {screen[-512:]!r}")
                        screen += os.read(master, 65536)
                        if b"\x1b[6n" in screen:
                            os.write(master, b"\x1b[1;1R")
                            screen = screen.replace(b"\x1b[6n", b"")
                    os.write(master, key)
                self.assertEqual(proc.wait(timeout=6), 0, proc.stderr.read())
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
