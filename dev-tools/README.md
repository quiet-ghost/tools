# Dev Tools

Personal Git, GitHub, and worktree workflow commands.

Add `~/dev/tools/dev-tools/bin` to `PATH`. Shared worktree path logic lives in
`lib/wt-paths.sh`, and worktrees are created below
`${WT_ROOT:-$HOME/dev/worktrees}`.

The Blood tools (`bdu`, `bfd` and `bgrep`) are optional. Keep `lib/` next to
`bin/` for the shared helpers and Python modules.

## Worktree sizes

`wl` and `wdu` require Bash and use GNU `du` as the size fallback.
`wl --size` needs Git with `git worktree list --porcelain -z` support.

Run `wl` from any worktree to list worktrees without scanning. `wl --size` adds
allocated disk usage in KiB for each worktree, including the main checkout.
It tries `bdu`, falls back to `du -sk` if needed, and shows `unavailable` if
neither returns a valid total.

Scanning large trees can take time. Each total includes hidden and ignored
files and is measured independently. The main checkout may include the shared
`.git` directory, so totals don't indicate how much space removal would free.

## Worktree disk usage

Run `wdu` in a terminal to browse disk usage under `WT_ROOT` with
`fzf`. The prompt shows the current location (e.g. `worktrees/projects/`).
Child directories appear largest first, with sizes in binary units such as
KiB, MiB and GiB. Press Enter to descend, select `..` to go back, or press
Esc or Ctrl-C to quit. `wdu --help` shows usage. Browsing is read-only and
includes all real directories, even hidden ones, whether or not they're Git
worktrees.

`wdu --list` (also the default if stdin or stdout isn't a terminal) needs no
`fzf`. It lists only the root's direct child directories in C locale name
order, one per line: allocated KiB, a tab, then the basename escaped with
Bash `printf %q`.

Both modes measure allocated space per subtree. Files count toward totals, but
neither files nor symlinks get rows. Both modes use `bdu --no-tui` without
following symlinks and fall back to `du` if `bdu` is missing, fails, or
returns malformed output. If neither gets a clean total, `wdu` skips that
directory, warns, and exits 1.

The root must be an existing, readable, searchable absolute directory after
`~` expansion, with no symlink, `.` or `..` components. `wdu` refuses `/`,
its direct children, `$HOME` and its ancestors, `$HOME/dev`, and anything
under `/proc`, `/sys` or `/dev`.

## Devsize

`devsize [--list] [DIR]` browses allocated space one directory at a time.
It defaults to `.` and doesn't depend on Git or `WT_ROOT`. Use `-- DIR`
for a literal directory name starting with `-`, or `-h` / `--help` alone
for usage. Browsing is read-only: no previews, editor or deletion.

Preview both modes from the repository root using only a temporary tree.
The sample remains at `$sample` after you quit:

```bash
sample=$(mktemp -d /tmp/devsize.XXXXXXXX) &&
  mkdir -p "$sample/app/dist" "$sample/empty" &&
  printf '%8192s' sample > "$sample/app/dist/bundle.js" &&
  printf 'example\n' > "$sample/notes.txt" &&
  ./dev-tools/bin/devsize --list "$sample" &&
  ./dev-tools/bin/devsize "$sample"
```

The picker shows human-readable sizes. Press Enter on a directory (`D`)
to descend or on `..` to go back. Enter on a file (`F`) stays in the
same view. Esc or Ctrl-C quits. An empty root exits quietly; an empty
subdirectory offers only `..`.

`--list` (automatic if stdin or stdout isn't a terminal) prints one line
per visible child: allocated KiB, a tab and the basename escaped as in
[Devjunk](#devjunk), with `/` appended only to directories. No header or
total. Both modes sort largest first, breaking ties by ascending raw
basename bytes.

Use a narrow relative or absolute directory. `.` components are allowed;
`..`, symlinks, hidden names and Devfind's sensitive names are not.
Devsize refuses `/`, its direct children, `$HOME` and its ancestors,
`$HOME/dev` (even after resolving links), `/home/USER`, `/tmp/opencode`
itself and the system trees rooted at
`/bin`, `/boot`, `/dev`, `/etc`, `/lib`, `/lib64`, `/proc`, `/root`,
`/run`, `/sbin`, `/sys`, `/usr` and `/var`.

Only regular files and real directories get rows. Hidden and sensitive
names are skipped. Directory sizes include the whole subtree, even
hidden, sensitive and ignored entries and symlink blocks, so visible
rows need not add up to the parent size. Scans read no file contents or
ignore rules, never follow symlinks and skip other device IDs. Same-device
bind mounts can count. Hard links count per name, and blocks can be shared:
sizes don't predict reclaimable space.

Requires Linux with `/proc` and memfd, Python 3.10+ at `/usr/bin/python3`
and GNU `du`; the picker also needs Bash and `fzf`. Directory sizing tries
optional `bdu` 0.1.1 first, falling back to `du` on failure or invalid output.
Each scan allows 120 seconds and 10,000 direct entries, including skipped
ones. Scan errors and limit violations produce no partial rows. Exit status
is 0 for success, no rows or cancellation, 1 for operational errors and
2 for invalid usage.

## Recent files

`recent [--list] [WINDOW] [ROOT]` finds regular files modified within the
last 24 hours under the current directory by default. Use `recent --help`
for usage. To specify a root, give the window first: 1–999 (no leading
zeros) followed by `m` (minutes), `h` (hours), or `d` (days).

```bash
recent
recent 30m src
recent --list 7d "project notes"
```

In a terminal, select a file with `fzf` and press Enter to open it in
`nvim`. Esc or Ctrl-C cancels. `--list` (also the default if stdin or
stdout isn't a terminal) needs neither tool. Both modes show up to 200
root-relative paths without `./`, one per line, escaped with Bash
`printf %q` in the C locale. Newest modification time comes first, with
nanosecond ties broken by path in ascending byte order. Future timestamps
are excluded.

Use a project directory or a narrower root. Relative and absolute paths
work. `recent` refuses `/`, its direct children, `$HOME` and its ancestors,
`$HOME/dev`, the `/proc`, `/sys` and `/dev` trees, and roots containing
`..` or symlinks. Scans never follow symlinks, cross filesystems, or go
deeper than 32 levels. Project and parent ignore rules apply
(`.gitignore` even outside Git, `.ignore`, and `.fdignore`). Hidden and
potentially sensitive names are excluded even in the root path or when
explicitly unignored. Conservative, case-insensitive checks match substrings
like `secret` and `password`, key prefixes like `id_rsa`, and suffixes like
`.pem`. They can exclude benign names and don't detect secrets in files.

Requires Bash, Python 3 and `fd`. `recent` tries optional `bfd` 0.1.2 first
only inside a Git checkout (including linked worktrees) with no global
`fd` ignore file. It always checks `$HOME/.config/fd/ignore` and also checks
`$XDG_CONFIG_HOME/fd/ignore` when `$XDG_CONFIG_HOME` is set.

If a scan fails, times out after 15 seconds, or returns inconsistent data,
`recent` discards all partial results and retries with `fd` if the scanner
was `bfd`. More than 10,000 raw matches is an error. Exit status is 0 on
success, no matches or cancellation, 1 on operational errors, and 2 on
invalid arguments.

## Jsonview

`jsonview [--list] [--] [FILE|-]` reads one UTF-8 JSON document from a
local regular file or piped stdin (omit the file or use `-`). It never
fetches URLs. Limits: 1 MiB, depth 64 (root is 0) and 50,000 values
including the root. Duplicate keys, unpaired surrogates, `NaN` and
`Infinity` are errors. Number spelling is preserved.

Try a synthetic document from the repository root. The temporary file
remains at `$sample`:

```bash
sample=$(mktemp) &&
  printf '%s\n' '{"users":[{"name":"Ada","token":"example"}]}' > "$sample" &&
  ./dev-tools/bin/jsonview --list "$sample" &&
  ./dev-tools/bin/jsonview < "$sample"
```

The picker shows the current value and its direct children. Enter opens
a child, Ctrl-B goes back (quits at the root), and Esc/Ctrl-C cancels.
Ctrl-Y copies compact JSON, including quotes on strings; Ctrl-P copies
the full path, e.g. `$["users"][0]["a.b"]`. Both require `wl-copy` and
exit after copying. Nothing is copied automatically.

`--list` runs without subprocesses. It's automatic if stdout isn't a
terminal or there's no controlling terminal. Piped input alone still
allows browsing. Each row is `PATH<TAB>SUMMARY`, root first, then
depth-first in input order. Fields are clipped to 160 characters.
After 200 rows, `... (truncated)` indicates more values.

Requires Linux and Python 3.10+ at `/usr/bin/python3`. The picker needs
Bash, `fzf`, `/proc` and memfd. At 64 columns by 20 rows or larger,
previews show up to 60 lines of 512 characters each. For values up to
64 KiB, formatting tries `bjq` then `jq`; larger values or failed checks
use compact JSON. Optional `bat` adds highlighting. Tested with `fzf`
0.75.0, `bjq` 0.1.1 and `jq` 1.8.2.

Before display or copying, Jsonview replaces sensitive fields (including
whole subtrees) and credential-like strings with `"[REDACTED]"`. It may
reject keys that expose credentials. These checks can miss secrets or
hide harmless data. Use sanitized input; clipboard managers may keep copies.

## Logview

`logview [--list] [--level LEVEL] [--filter TEXT] [--] [FILE|-]` reads one
UTF-8 JSON object per nonblank line (JSONL). Give a regular file (the
final path component can't be a symlink) or pipe finite input to stdin
(omit the file or use `-`). Logview rejects nonblocking stdin to avoid
partial results. It reads to EOF, not as a live tail. Use `--` before
a filename starting with a dash.

Try a synthetic file and a piped picker preview from the repository root.
The temporary file remains at `$sample`:

```bash
sample=$(mktemp) &&
  printf '%s\n' '{"level":"WARN","msg":"Retry scheduled"}' > "$sample" &&
  ./dev-tools/bin/logview --list --level warn --filter retry "$sample"
printf '%s\n' '{"ts":42,"level":"info","msg":"Ready"}' | ./dev-tools/bin/logview
```

`--level` matches the exact severity. Logview trims surrounding whitespace
from the event's severity before matching and display. `--filter` matches
a literal substring of any one decoded key or scalar value, including nested
values and numbers as written. Both are case-insensitive, apply together
after redaction but before clipping, and accept one nonempty argument
each (up to 1,024 UTF-8 bytes). Neither value can be an option name or `--`.

`--list` prints matching rows in source order without a header: physical
line number, timestamp, uppercase severity and message. Fields use the
first nonblank scalar in `time`/`timestamp`/`@timestamp`/`ts`,
`level`/`severity` and `message`/`msg`/`event`, respectively. Missing
timestamps and levels show `-`; missing messages show clipped redacted
JSON. Logview clips timestamps, levels and messages to 24, 8 and 160
characters respectively, marking truncation with `...`. No matches means
no output.

Logview shares [Jsonview](#jsonview)'s dependencies, preview tools and
automatic list mode. In the picker, Enter opens the event in Jsonview.
Ctrl-B goes up, returning to the list at the root. Esc or copying with
Ctrl-Y (JSON) or Ctrl-P (path) also returns to the list. The picker
restores the selected position, not the fuzzy query. Esc or Ctrl-C at
the list quits. Below 72 columns the picker omits timestamps.

Limits before filtering: 8 MiB total, 64 KiB per physical line including
line endings, and 10,000 nonblank records. Jsonview's strict parsing,
depth and value limits apply per object. Invalid or oversized input
fails without partial results. Exit status is 0 for success, no matches
or cancellation, 1 for data or tool errors and 2 for invalid usage.

Use sanitized logs. Beyond Jsonview's checks, Logview masks credential-like
messages, URLs with query assignments, structured headers (maps and arrays),
structured queries and sensitive request parameters.
It may reject risky keys. Redaction can miss secrets or hide harmless data.
Filter arguments may appear in shell history and process listings;
clipboard managers may retain copies.

## Devfind

`devfind [--list] [-c|--content] [-r|--root NAME] [--] QUERY` searches
filenames (basename only) or, with `-c`, file contents. Give one nonempty,
case-sensitive literal of at most 1,024 bytes. Content queries must be a
single UTF-8 line. Use `--` before a leading dash.

```bash
devfind README
devfind -c -r projects 'parse request'
devfind --list --content -- '--dry-run'
```

The terminal picker requires Bash, `fzf` and `nvim`. Press Enter to open
the file at the matching line (if any), or Esc/Ctrl-C to cancel. At 64
columns by 20 rows or larger, previews show up to 60 lines centered on
the match, clipping each line to 512 bytes. Optional `bat` highlights
syntax; otherwise the preview shows plain numbered text.

`--list` (automatic if stdin or stdout isn't a terminal) skips the
picker, preview and editor. Rows look like `[projects] src/main.py` or
`[projects] src/main.py:42`, with backslashes and nonprintable bytes
escaped and no content snippets.

Roots are searched in this order: `projects` (`~/dev/projects`),
`worktrees` (`~/dev/worktrees`), `tools` (`~/dev/tools`), `school`
(`~/dev/school`) and `dotfiles` (`~/.dotfiles`). Use `-r` to select one
name or set `DEVFIND_PROJECTS_ROOT`, `DEVFIND_WORKTREES_ROOT`,
`DEVFIND_TOOLS_ROOT`, `DEVFIND_SCHOOL_ROOT` or `DEVFIND_DOTFILES_ROOT`
to override its directory. Use narrow absolute paths without symlinks,
`.` or `..`. Hidden or sensitive path components are forbidden except
for a final `.dotfiles` on the `dotfiles` root. Missing roots are skipped
unless explicitly selected or none are available. Broad or unsafe roots
are errors.

Requires Linux with `/proc` and memfd, Python 3.10+ at `/usr/bin/python3`,
`fd` and `rg`. Only files listed by both scanners qualify. Each root is
an explicit starting directory. Inside it, standard project, parent and
global ignore rules apply, including `.gitignore` outside Git, `.ignore`,
`.fdignore` and `.rgignore`. Devfind skips `bfd` because it lacks
`--no-require-git` and misses global `fd` ignores. Content search tries
optional `bgrep` 0.1.7 and falls back to `rg` if unavailable, incompatible
or unreliable. Both receive validated text on stdin, not file paths.

Scans stay on one filesystem and skip symlinks, hard links, binary files,
hidden and sensitive names, and generated directories such as `node_modules`,
`target` and `dist`. Under `dotfiles` only, `.config` may appear
at the root or inside one visible Stow package, followed by `nvim`,
`alacritty`, `kitty`, `ghostty`, `hypr`, `tmux` or `fish` and visible
descendants. Live `~/.config` is excluded. Name filters can miss secrets
or reject harmless files. Previews can reveal contents, and queries can
appear in shell history and process arguments.

Results stop at 200 rows, ordered by root, relative path bytes, then line
number. Scans go 32 levels deep and skip files over 1 MiB. Limits are
100,000 raw files per scanner per root, 32 MiB per scanner output stream,
128 MiB read per root and 30 seconds overall. The search fails without
partial output on limit violations, scanner diagnostics or unreadable files.
Exit status is 0 for success, no matches or cancellation, 1 for operational
errors and 2 for invalid usage.

## Devjunk

`devjunk [--list] [-r|--root NAME]` shows allocated space under directories
named exactly `node_modules`, `target`, `.next`, `dist` or `build`. Names
are heuristics, not proof that anything is disposable. Devjunk is read-only:
it never opens an editor or deletes anything.

```bash
devjunk
devjunk -r worktrees
devjunk --list
DEVJUNK_PROJECTS_ROOT=/srv/code/projects devjunk --list -r projects
```

Preview the picker from the repository root using only a temporary tree.
The sample directory remains at `$sample` after you quit:

```bash
sample=$(mktemp -d) &&
  mkdir -p "$sample/app/dist" "$sample/api/target" &&
  printf '%8192s' sample > "$sample/app/dist/bundle.js" &&
  DEVJUNK_PROJECTS_ROOT="$sample" ./dev-tools/bin/devjunk -r projects
```

The picker shows a total and human-readable sizes. Press Enter to print
just the escaped `root/relative/path`, or Esc/Ctrl-C to
quit. `--list` (automatic if stdin or stdout isn't a terminal) prints
allocated KiB, a tab and the escaped path per line, without a header or
total. Both sort largest first, then by raw labeled path bytes. Printable
ASCII stays literal except `\` becomes `\\`; tabs, newlines and carriage
returns become `\t`, `\n` and `\r`. Other bytes use lowercase `\xhh`.

Devjunk shares Devfind's root names, defaults, search order, dotfiles
allowlist and sensitive-name checks via `lib/devfind_search.py`. Override
each root with
`DEVJUNK_PROJECTS_ROOT`, `DEVJUNK_WORKTREES_ROOT`, `DEVJUNK_TOOLS_ROOT`,
`DEVJUNK_SCHOOL_ROOT` or `DEVJUNK_DOTFILES_ROOT`. `-r` checks only the
named root. Devjunk fails if a selected or overridden root is missing
or no roots are available. It skips other missing defaults. Overlaps
use the outermost root, ties the first name. Use narrow absolute
directories without symlinks, `.` or `..`.
Devjunk refuses `/`, its direct children, `$HOME`, its ancestors, `$HOME/dev`
and the `/proc`, `/sys` and `/dev` trees. Root paths cannot contain hidden,
sensitive, cache or VCS names, `vendor` or `venv`. Only `dotfiles` allows
a final `.dotfiles`.

Discovery checks directory entries below each root, not the root itself.
It reads no file contents or ignore rules, so ignored artifacts count.
It skips sensitive and hidden names (except `.next` and Devfind's dotfiles
`.config` allowlist), `cache`, `caches`, `__pycache__`, `CVS`, `*.git`,
`vendor` and `venv`. Each match gets one row for its whole subtree, not
separate rows for nested matches. Neither phase follows symlinks. Both
omit nested filesystems with different device IDs. Same-device bind
mounts may count.

Requires Linux with `/proc` and memfd, Python 3.10+ at `/usr/bin/python3`
and GNU `du`; the picker also needs Bash and `fzf`. Optional `bdu` 0.1.1 runs
first, falling back to `du` on failure. Sizes don't predict reclaimable
space: blocks may be shared. In each batch of up to 64 directories in raw
labeled path order, hard-linked files count once, against the first match
containing them. Later batches may count them again.

Discovery limits are 1,000,000 entries overall, 32 directory levels below
each root and 4,096 matches. Discovery and sizing share a 120-second limit.
Errors and limit violations produce no partial results. Exit status is 0
for success, no matches or cancellation, 1 for operational errors and 2
for invalid usage.

## Shared picker

`wdu`, `devsize`, `recent`, `jsonview`, `logview`, `devfind` and `devjunk`
use `lib/styled-fzf.sh` for a reverse-layout `fzf` picker with a rounded
border and shared colors. All ignore `FZF_DEFAULT_OPTS`,
`FZF_DEFAULT_OPTS_FILE` and `FZF_DEFAULT_COMMAND`.

`wdu`, `devsize` and `devjunk` use taller pickers than `recent`. `devfind`
uses 80% of the terminal height, or full height without a border below 12
rows. The count normally shares the prompt line. Below 50 columns or 12
rows, `devsize` uses full height without a border, padding or count.
`devfind`, `jsonview` and `logview` offer previews. `wdu`, `devsize`,
`recent` and `devjunk` run no previews or focus commands.

Use a recent `fzf`. Version 0.75.0 was tested, not established as the
minimum. On older builds, you may need `--list`.

## Tests

Run the synthetic fixture tests from the repository root as a regular user.
Use Linux with `/proc` and memfd, Bash, GNU coreutils, `grep`, `diff`, `cmp`,
util-linux `script` and a recent Git supporting `git worktree add --orphan`.
The Python tests need Python 3.11+ for `termios.tcsetwinsize`. The fixtures
expect `python3`, `bash`, `sh`, `fd`, `rg` and GNU `du` under `/usr/bin`.
The tests use stand-ins for `nvim`, `wl-copy` and `fzf`, except for one
isolated Logview PTY test that runs real `/usr/bin/fzf` when installed.
Size tests compare fixtures with real `bdu` when a compatible version is
available. `tests/wl.sh` uses `/tmp` regardless of `TMPDIR`. For
`tests/devsize.py`, set `TMPDIR=/tmp` if the default temp path is hidden,
symlinked or otherwise disallowed.

```bash
bash dev-tools/tests/wl.sh
bash dev-tools/tests/wdu.sh
dev-tools/tests/devsize.py
bash dev-tools/tests/recent.sh
dev-tools/tests/jsonview.py
dev-tools/tests/logview.py
dev-tools/tests/devfind.py
dev-tools/tests/devjunk.py
```

## Handoff

Worktrees stay machine-local. Use `wth` to commit and push all current changes:

```bash
wth
wth "wip: finish parser"
```

On the other machine, run `wt` and select the branch. `wt` already fetches and
prunes remotes before listing branches.
