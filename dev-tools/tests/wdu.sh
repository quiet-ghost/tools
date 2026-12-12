#!/usr/bin/env bash
set -euo pipefail

unset CDPATH BASH_ENV ENV
export LC_ALL=C
fixture=$(mktemp -d "${TMPDIR:-/tmp}/wdu.XXXXXXXX")
trap 'rm -rf -- "$fixture"' EXIT
export TMPDIR="$fixture" HOME="$fixture/home" WT_ROOT="$fixture/missing"
wdu=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/bin/wdu
export fixture wdu fixture_bin="$fixture/bin"
cd -- "$fixture"
mkdir -p "$HOME/dev/worktrees/default" bin empty
ln -s "$BASH" bin/bash

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

cli() {
  PATH="$fixture_bin" "$wdu" "$@"
}

pty() {
  SHELL="$BASH" script -qec 'PATH="$fixture_bin" exec "$wdu"' /dev/null
}

check() {
  local want=$1 status=0
  shift
  "$@" </dev/null >out 2>err || status=$?
  [[ $status == "$want" ]] || fail "$*: got $status, expected $want"
  [[ ! -e bad-call ]] || fail "unexpected tool invocation: $(<bad-call)"
  if grep -Fq -e "$fixture" -e 'private' -e $'\e' err out; then
    fail "$*: leaked path, name, or diagnostic"
  fi
  if [[ $want == 0 ]]; then
    [[ ! -s err ]] || fail "$*: unexpected stderr"
  elif [[ $want == 1 ]]; then
    grep -q '^wdu:' err || [[ $1 == pty && $(<out) == *wdu:* ]] || fail "$*: missing diagnostic"
  else
    [[ ! -s out ]] && grep -qi usage err || fail "$*: missing usage on stderr"
  fi
}

for flag in -h --help; do
  check 0 cli "$flag"
  grep -q -- '--list' out || fail "help missing --list"
done
check 2 cli --unknown
check 2 cli --list extra
check 2 cli -h extra
check 1 cli
WT_ROOT="$fixture/empty" check 0 cli --list
[[ ! -s out ]] || fail "empty list"
WT_ROOT="$fixture/empty" check 0 pty
WT_ROOT="$HOME/dev/worktrees" check 1 cli --list
[[ ! -s out ]] || fail "invented total without scanners"

root="$fixture/root"
mkdir -p "$root/sub" outside/target
ln -s "$root" linked
: >file
names=('$(literal)' '-first' .hidden 'a space' $'b\tc' $'d\n' $'e\033[31m' 'glob[*]' sub)
for name in "${names[@]}"; do
  mkdir -p "$root/$name"
done
printf '%8192s' x >"$root/sub/data"
printf '%65536s' x >outside/target/data
ln -s "$fixture/outside" "$root/sub/link"
ln -s "$fixture/outside" "$root/link"
: >"$root/file"

export WT_ROOT="$root/"
ln -s "$(command -v du)" bin/du
for name in "${names[@]}"; do
  total=$(cd -- "$root/$name" && du -skP -- .)
  printf '%s\t%q\n' "${total%%$'\t'*}" "$name"
done >expected
check 0 cli
cmp expected out || fail "du totals, order, escaping, or symlink handling"
if command -v bdu >/dev/null; then
  mkdir real
  ln -s "$BASH" real/bash
  ln -s "$(command -v bdu)" real/bdu
  fixture_bin="$fixture/real" check 0 cli --list
  cmp expected out || fail "real bdu and du disagree"
fi

# Keep the real du symlink separate from the scanner doubles.
mkdir doubles
cat >doubles/bdu <<'SCANNER'
#!/usr/bin/env bash
set -euo pipefail
tool=${0##*/}
if [[ $tool == bdu && $* != '--no-tui -sk -- .' || $tool == du && $* != '-skP -- .' ]]; then
  printf '%s %s\n' "$tool" "$*" >"$fixture/bad-call"
  exit 2
fi
case "$tool:${PWD##*/}" in
  *:private-partial|bdu:partial) printf '91\t.\n'; exit 1 ;;
  *:private-warning|bdu:warning) printf '92\t.\n'; printf '\033[31mprivate\n' >&2 ;;
  *:private-extra|bdu:extra) printf '93\t.\n94\t.\n' ;;
  *:private-target|bdu:target) printf '95\tx\n' ;;
  *:private-number|bdu:number) printf '1.5\t.\n' ;;
  *:private-huge|bdu:huge) printf '123456789012345678\t.\n' ;;
  *:private-blank|bdu:blank) printf '96\t.\n\n' ;;
  *:private-text|bdu:text) printf '96 .\n' ;;
  bdu:'$cash'|bdu:A) printf '772\t.\n' ;;
  bdu:archive) printf '1125899906842624\t.\n' ;;
  bdu:big) printf '87174612\t.\n' ;;
  bdu:early) printf '63619\t.\n' ;;
  bdu:edge) printf '1024\t.\n' ;;
  bdu:'go 2 [in]') printf '63620\t.\n' ;;
  bdu:roundup) printf '1048575\t.\n' ;;
  bdu:zero) printf '0\t.\n' ;;
  bdu:*) printf '17\t.\n' ;;
  du:*) printf '23\t.\n' ;;
esac
SCANNER
chmod +x doubles/bdu
ln -s bdu doubles/du
ln -s "$BASH" doubles/bash
fixture_bin="$fixture/doubles"

for rejected in root "$fixture/file" "$fixture/linked/" "$fixture/linked/sub" \
  "$root/." "$root/sub/.." "$HOME" "$HOME/dev/" "$fixture"; do
  WT_ROOT="$rejected" check 1 cli
  [[ ! -s out ]] || fail "listed invalid root"
done

ln -s "$HOME" home-link
for rejected in "$HOME" "$HOME/dev"; do
  HOME="$fixture/home-link" WT_ROOT="$rejected" check 1 cli
  [[ ! -s out ]] || fail "listed physical home or dev"
done
chmod 000 empty
if [[ ! -r empty ]]; then
  WT_ROOT="$fixture/empty" check 1 cli
fi
chmod 700 empty

mkdir -p untrusted/child/tools
cat >untrusted/child/tools/bdu <<'SCANNER'
#!/usr/bin/env bash
echo 'scanner from relative PATH' >"$fixture/bad-call"
SCANNER
chmod +x untrusted/child/tools/bdu
fixture_bin="tools:$fixture_bin" WT_ROOT="$fixture/untrusted" check 0 cli --list
[[ $(<out) == $'17\tchild' ]] || fail "relative PATH displaced trusted scanner"

unset WT_ROOT
check 0 cli
[[ $(<out) == $'17\tdefault' ]] || fail "default root"
mkdir -p "$HOME/custom"$'\n/override'
export WT_ROOT=$'~/custom\n/'
check 0 cli --list
[[ $(<out) == $'17\toverride' ]] || fail "tilde root or trailing newline"

export WT_ROOT="$fixture/scans"
mkdir -p scans/{blank,extra,huge,number,partial,target,text,warning,zero}
printf '23\t%s\n' blank extra huge number partial target text warning >expected
printf '0\tzero\n' >>expected
check 0 cli
cmp expected out || fail "bdu validation or fallback"
SHELL="$BASH" check 0 script -qec '[[ -t 0 ]] && PATH="$fixture_bin" "$wdu" >piped' /dev/null
cmp expected piped || fail "redirected output with tty input must list"
mkdir scans/private-{blank,extra,huge,number,partial,target,text,warning}
check 1 cli
cmp expected out || fail "bad du results must not suppress good rows"

export WT_ROOT="$fixture/sample work trees"
mkdir -p "$WT_ROOT"/{'$cash',A,archive,big,early,edge,zero} "$WT_ROOT/go 2 [in]"/{child,roundup}
printf '%s\t%q\n' 772 '$cash' 772 A 1125899906842624 archive 87174612 big \
  63619 early 1024 edge 63620 'go 2 [in]' 0 zero >expected
check 0 cli --list
cmp expected out || fail "--list must keep raw KiB and basename order"
check 0 cli
cmp expected out || fail "non-terminal output must match --list"
SHELL="$BASH" check 0 script -qec '[[ -t 0 ]] && PATH="$fixture_bin" "$wdu" >piped' /dev/null
cmp expected piped || fail "redirected output must match --list"
export FZF_DEFAULT_OPTS='--preview=private' FZF_DEFAULT_COMMAND=private
export FZF_DEFAULT_OPTS_FILE="$fixture/private-fzf-opts"
printf '%s\n' '--bind=start:execute(private)' >"$FZF_DEFAULT_OPTS_FILE"
check 1 pty
grep -q -- '--list' out || fail "missing fzf hint"
cat >doubles/fzf <<'FZF'
#!/usr/bin/env bash
set -euo pipefail
if [[ -v FZF_DEFAULT_OPTS || -v FZF_DEFAULT_OPTS_FILE || -v FZF_DEFAULT_COMMAND || -t 0 ]]; then
  echo 'fzf defaults or input' >"$fixture/bad-call"
  exit 2
fi
mapfile -t rows
step=$(<"$fixture/steps")
case "$action:$step" in
  cancel:) location=scans ;;
  walk:x) location='...work\ trees/go\ 2\ \[in\]' ;;
  *) location='sample\ work\ trees' ;;
esac
expected_args=(
  --height=40% --min-height=7+ --layout=reverse --border=rounded --padding=1 --info=inline-right --no-separator
  --color=bg+:#26233a,bg:#191724,spinner:#9ccfd8,hl:#c4a7e7,fg:#e0def4,header:#9ccfd8,info:#ebbcba,pointer:#9ccfd8,marker:#eb6f92,fg+:#e0def4,prompt:#c4a7e7,hl+:#c4a7e7,border:#6e6a86
  --no-sort --prompt="$location/ " --bind=enter:accept-non-empty
  --header='Enter open   .. back   Esc quit'
)
# Extra arguments could enable previews or actions.
if (( $# != ${#expected_args[@]} )); then
  echo 'unexpected fzf argument count' >"$fixture/bad-call"
  exit 2
fi
for expected_arg in "${expected_args[@]}"; do
  if [[ $1 != "$expected_arg" ]]; then
    printf 'expected fzf argument %q, got %q\n' "$expected_arg" "$1" >"$fixture/bad-call"
    exit 2
  fi
  shift
done
printf x >>"$fixture/steps"
if [[ $action:$step == cancel: ]]; then exit 130; fi
if [[ $action:$step == walk:x ]]; then
  expected_rows=('            ..' '   1.0 GiB  roundup' '    17 KiB  child')
else
  # Rounded sizes collide; equal totals sort by raw name, not its escaped form.
  expected_rows=(
    '   1.0 EiB  archive'
    '  83.1 GiB  big'
    '  62.1 MiB  go\ 2\ \[in\]'
    '  62.1 MiB  early'
    '   1.0 MiB  edge'
    '   772 KiB  \$cash'
    '   772 KiB  A'
    '     0 B    zero'
  )
fi
if (( ${#rows[@]} != ${#expected_rows[@]} )); then
  echo 'unexpected fzf row count' >"$fixture/bad-call"
  exit 2
fi
for i in "${!expected_rows[@]}"; do
  if [[ ${rows[i]} != "${expected_rows[i]}" ]]; then
    printf 'expected fzf row %q, got %q\n' "${expected_rows[i]}" "${rows[i]}" >"$fixture/bad-call"
    exit 2
  fi
done
case "$action:$step" in
  walk:|swap:)
    if [[ $action == swap ]]; then
      mv "$WT_ROOT/go 2 [in]" "$fixture/moved"
      ln -s "$fixture/outside" "$WT_ROOT/go 2 [in]"
    fi
    printf '%s\n' "${rows[2]}" ;;
  walk:x) printf '%s\n' "${rows[0]}" ;;
  walk:xx) exit 130 ;;
  back:) printf '%s\n' '            ..' ;;
  forged:) printf '%s\n' "${rows[2]/62.1/62.2}" ;;
  partial:) printf '%s' "${rows[2]}" ;;
  multiple:) printf '%s\n' "${rows[2]}" "${rows[3]}" ;;
  *) printf 'private\n' >&2; exit 2 ;;
esac
FZF
chmod +x doubles/fzf
for tool in mv ln; do
  ln -s "$(command -v "$tool")" "doubles/$tool"
done
export action
for action in walk back forged partial multiple error cancel swap; do
  : >steps
  case $action in
    walk) check 0 pty; [[ $(<steps) == xxx ]] || fail "enter/back/cancel" ;;
    cancel) WT_ROOT="$fixture/scans" check 1 pty ;;
    *) check 1 pty ;;
  esac
  [[ $action == walk || $(<steps) == x ]] || fail "$action: unexpected navigation"
done

printf 'wdu tests passed\n'
