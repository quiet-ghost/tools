#!/usr/bin/env bash
set -euo pipefail

unset CDPATH BASH_ENV ENV
export LC_ALL=C
recent=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/bin/recent
fixture=$(mktemp -d "${TMPDIR:-/tmp}/recent.XXXXXXXX")
trap 'rm -rf -- "$fixture"' EXIT
export fixture recent fixture_bin="$fixture/bin" TMPDIR="$fixture"
export HOME="$fixture/home" XDG_CONFIG_HOME="$fixture/config"
cd -- "$fixture"
mkdir -p "$HOME/dev" "$XDG_CONFIG_HOME/fd" bin fake missing project
for path in bin fake missing; do
  ln -s "$BASH" "$path/bash"
  ln -s "$(command -v python3)" "$path/python3"
done
ln -s "$(command -v fd)" bin/fd

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

cli() {
  PATH="$fixture_bin" "$recent" "$@"
}

project_cli() (
  cd project
  cli "$@"
)

pty() {
  SHELL="$BASH" script -qec 'PATH="$fixture_bin" exec "$recent" "$window" "$browse"' /dev/null
}

check() {
  local want=$1 status=0
  shift
  "$@" </dev/null >out 2>err || status=$?
  [[ $status == "$want" ]] || fail "$*: got $status, expected $want"
  [[ ! -e bad-call ]] || fail "$*: unexpected command or arguments"
  if grep -Fq -e "$fixture" -e private-diagnostic -e $'\e' out err; then
    fail "$*: leaked path, control byte or diagnostic"
  fi
  if [[ $want == 0 ]]; then
    [[ ! -s err ]] || fail "$*: unexpected stderr"
  elif [[ $1 == pty ]]; then
    grep -q '^recent:' out || fail "$*: missing terminal diagnostic"
  else
    [[ ! -s out && -s err ]] || fail "$*: partial output or missing diagnostic"
    [[ $want != 1 ]] || grep -q '^recent:' err || fail "$*: missing recent diagnostic"
  fi
}

for flag in -h --help; do
  check 0 cli "$flag"
  grep -q -- '--list' out || fail "help missing --list"
done
for invalid in '' 0m 01h 1000d 1 1s 1H 2min -1h +1d 1.5h '1 h' --unknown project; do
  check 2 cli "$invalid"
done
check 2 cli --list --list
check 2 cli -h 1h
check 2 cli --list --help
check 2 cli 1h project extra

now=$(date +%s)
deep=$(printf 'level/%.0s' {1..31})
(
  cd project
  mkdir -p nested .hidden Credentials.d SECRETS-old
  printf 'ignored-by-git\n!*.pem\n!tokens\n!.env*\n' >.gitignore
  printf 'ignored-by-ignore\n' >.ignore
  printf 'ignored-by-fd\n' >.fdignore
  touch .env.local .hidden/file Credentials.d/file SECRETS-old/file credentials.json secrets.yml \
    tokens apiToken.txt password id_rsa.pub id_ed25519 id_ecdsa.old id_dsa foo.{pem,KEY,p12,pfx,jks,gpg,kdbx} \
    ignored-by-{git,ignore,fd}
  ln -s nested link-dir
  ln -s nested/report link-file
  ln -s "$fixture/home" escape
  touch "$HOME/outside"
  mkdir -p "${deep}level"
  touch "${deep}level/beyond-depth"
  touch -d "@$((now + 3600))" future
  touch -d "@$((now - 90000))" yesterday
  touch -d "@$((now - 3600))" "${deep}at-depth" nested/report tokenizer.py
  touch -d "@$((now - 120)).123456789" z
  touch -d "@$((now - 120)).123456788" a B
)
check 0 project_cli
printf '%s\n' z B a "${deep}at-depth" nested/report tokenizer.py >expected
cmp expected out || fail "default scope, ordering, ignore rules, depth or symlinks"
check 0 project_cli --list 5m
[[ $(<out) == $'z\nB\na' ]] || fail "minute window"
check 0 project_cli 1m
[[ ! -s out ]] || fail "empty result"
check 0 project_cli --list 999d ./
printf 'yesterday\n' >>expected
cmp expected out || fail "day window"

mkdir -p -- '-with spaces/sub'
names=('$(>bad-call)' '-first' 'a space' $'b\tc' $'d\n' $'e\033[31m' 'glob[*]' 'sub/file')
for name in "${names[@]}"; do
  touch -d "@$now" -- "-with spaces/$name"
done
printf '%q\n' "${names[@]}" >expected
check 0 cli 1h '-with spaces/'
cmp expected out || fail "raw path order, escaping or leading dash"

mkdir many
for i in {0000..0200}; do : >"many/$i"; done
touch -d "@$now" many/*
printf '%s\n' {0000..0199} >expected
check 0 cli --list 1h many
cmp expected out || fail "200 most recent rows"

cat >bin/bfd <<'SCANNER'
#!/usr/bin/env bash
set -euo pipefail
if [[ $1 == --version || $1 == -V ]]; then
  : >"$fixture/probed"
  case $mode in
    wrong) printf 'bfd 0.1.3\n' ;;
    noisy) printf 'bfd 0.1.2\n'; printf 'private-diagnostic\n' >&2 ;;
    *) printf 'bfd 0.1.2\n' ;;
  esac
  exit 0
fi
: >"$fixture/scanned"
printf './one\0'
case $mode in
  good) ;;
  partial) exit 1 ;;
  warning) printf '\033[31mprivate-diagnostic\n' >&2 ;;
  unterminated) printf './two' ;;
  duplicate) printf './one\0' ;;
  missing) printf './missing\0' ;;
  empty) printf '\0' ;;
  relative) printf 'two\0' ;;
  traversal) printf './../outside\0' ;;
  absolute) printf '%s\0' "$fixture/tree/outside" ;;
  *) : >"$fixture/bad-call"; exit 2 ;;
esac
SCANNER
chmod +x bin/bfd
ln -s "$fixture/bin/bfd" fake/fd
export mode=good

# Never let a scope regression start a real scan of an unsafe directory.
mkdir -p .hidden/project secrets-store/project
ln -s project linked
for root in '' / /tmp /proc/self /sys/kernel /dev/shm "$HOME" "$HOME/dev/" "$fixture" \
  linked/ linked/nested project/../project .hidden/project secrets-store/project project/a missing-root; do
  fixture_bin="$fixture/fake" check 1 cli 1h "$root"
done
[[ ! -e scanned ]] || fail "unsafe root reached scanner"

mkdir -p tree/app
touch -d "@$now" tree/app/{one,two,ignored} tree/outside
printf 'ignored\n' >tree/.gitignore
check 0 cli 1h tree/app
[[ $(<out) == $'one\ntwo' && ! -e probed && ! -e scanned ]] || fail "non-Git fd or parent ignore"
mkdir tree/.git
mkdir -p "$HOME/.config/fd"
for config in "$XDG_CONFIG_HOME" "$HOME/.config"; do
  : >"$config/fd/ignore"
  check 0 cli 1h tree/app
  [[ $(<out) == $'one\ntwo' && ! -e probed && ! -e scanned ]] || fail "global fd ignore bypassed"
  rm -- "$config/fd/ignore"
done
for mode in wrong noisy; do
  rm -f -- probed
  check 0 cli 1h tree/app
  [[ $(<out) == $'one\ntwo' && -e probed && ! -e scanned ]] || fail "$mode version accepted"
done
mode=good
check 0 cli 1h tree/app
[[ $(<out) == one && -e scanned ]] || fail "compatible bfd not used"
for mode in partial warning unterminated duplicate missing empty relative traversal absolute; do
  rm -- scanned
  check 0 cli 1h tree/app
  [[ $(<out) == $'one\ntwo' && -e scanned ]] || fail "$mode: did not discard bfd result and retry fd"
  fixture_bin="$fixture/fake" check 1 cli 1h tree/app
done
fixture_bin="$fixture/missing" check 1 cli 1h tree/app
mv tree/.git tree/git-dir
printf 'gitdir: %s/tree/git-dir\n' "$fixture" >tree/.git
mode=good check 0 cli 1h tree/app
[[ $(<out) == one ]] || fail "linked worktree not detected"

export browse='-with spaces' window=1h action
export FZF_DEFAULT_OPTS='--preview=private-diagnostic' FZF_DEFAULT_COMMAND=private-diagnostic
export FZF_DEFAULT_OPTS_FILE="$fixture/private-diagnostic"
printf '%s\n' '--bind=start:execute(private-diagnostic)' >"$FZF_DEFAULT_OPTS_FILE"
cat >bin/fzf <<'FZF'
#!/usr/bin/env bash
set -euo pipefail
reject() { : >"$fixture/bad-call"; exit 2; }
[[ ! -v FZF_DEFAULT_OPTS && ! -v FZF_DEFAULT_OPTS_FILE && ! -v FZF_DEFAULT_COMMAND && ! -t 0 ]] || reject
expected_args=(
  --height=20% --min-height=4+ --layout=reverse --border=rounded --padding=1 --info=inline-right --no-separator
  --color=bg+:#26233a,bg:#191724,spinner:#9ccfd8,hl:#c4a7e7,fg:#e0def4,header:#9ccfd8,info:#ebbcba,pointer:#9ccfd8,marker:#eb6f92,fg+:#e0def4,prompt:#c4a7e7,hl+:#c4a7e7,border:#6e6a86
  --no-sort --prompt="recent $window> " --bind=enter:accept-non-empty
)
for arg in "${expected_args[@]}"; do
  [[ ${1-} == "$arg" ]] || reject
  shift
done
[[ $# == 1 && $1 == --header=?* ]] || reject
if [[ -e $fixture/header ]]; then
  [[ $(<"$fixture/header") == "$1" ]] || reject
fi
printf '%s\n' "$1" >"$fixture/header"
mapfile -t rows
printf '%s\n' "${rows[@]}" >"$fixture/rows"
case $action in
  cancel) exit 130 ;;
  forged) printf 'invented\n' ;;
  multiple) printf '%s\n' "${rows[0]}" "${rows[1]}" ;;
  select) printf '%s\n' "${rows[4]}" ;;
  dash) printf '%s\n' "${rows[1]}" ;;
  swap)
    mv -- "$fixture/$browse/sub" "$fixture/moved"
    ln -s "$fixture/outside" "$fixture/$browse/sub"
    printf '%s\n' "${rows[-1]}" ;;
  *) reject ;;
esac
FZF
cat >bin/nvim <<'NVIM'
#!/usr/bin/env bash
printf '%s\0' "$@" >>"$fixture/editor"
NVIM
chmod +x bin/{fzf,nvim}
for tool in mv ln; do ln -s "$(command -v "$tool")" "bin/$tool"; done
action=reject
mkdir empty
browse=empty check 0 pty
[[ ! -e rows && ! -e editor ]] || fail "empty result launched picker or editor"
printf '%q\n' "${names[@]}" >expected
check 0 cli 1h "$browse"
cmp expected out || fail "non-TTY list"
SHELL="$BASH" check 0 script -qec 'PATH="$fixture_bin" "$recent" "$window" "$browse" >piped' /dev/null
cmp expected piped || fail "redirected stdout"
for input in '--list' '</dev/null'; do
  SHELL="$BASH" check 0 script -qec "PATH=\"\$fixture_bin\" \"\$recent\" $input \"\$window\" \"\$browse\"" /dev/null
  tr -d '\r' <out | cmp expected - || fail "TTY list: $input"
done
mkdir outside
touch outside/file
action=cancel
printf '%s\n' {0000..0199} >expected
browse=many check 0 pty
cmp expected rows || fail "picker cap or order"
for i in {0201..9999}; do : >"many/$i"; done
touch -d "@$now" many/*
check 0 cli 1h many
cmp expected out || fail "10,000 matches or tie ordering"
: >many/10000
check 1 cli 1h many
printf '%q\n' "${names[@]}" >expected
for action in cancel forged multiple swap; do
  if [[ $action == cancel ]]; then
    window=2h check 0 pty
  else
    check 1 pty
  fi
  cmp expected rows || fail "$action: picker rows differ from list"
  [[ ! -e editor ]] || fail "$action: launched editor"
done
action=select
check 0 pty
printf '%s\0' -- "$fixture/$browse/${names[4]}" >expected
cmp expected editor || fail "nvim argv"

mkdir untrusted
printf '%s\n' '#!/usr/bin/env bash' ': >"$fixture/bad-call"' >untrusted/fd
chmod +x untrusted/fd
for tool in python3 fzf nvim; do ln -s fd "untrusted/$tool"; done
action=dash fixture_bin="untrusted:$fixture_bin" check 0 pty
printf '%s\0' -- "$fixture/$browse/-first" >>expected
cmp expected editor || fail "leading dash or relative PATH displaced trusted tools"

printf 'recent tests passed\n'
