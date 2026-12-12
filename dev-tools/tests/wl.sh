#!/usr/bin/env bash
set -euo pipefail

wl="$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin" && pwd)/wl"
tmp="$(mktemp -d /tmp/wl.XXXXXXXX)"
trap 'rm -rf -- "$tmp"' EXIT
bin="$tmp/bin"
repo="$tmp/main"
linked="$tmp/dev/worktrees/other/main/feat/with spaces"

# Keep host scanners, Git config, hooks and repository variables out of the fixture.
mkdir "$bin" "$tmp/templates"
for tool in bash git basename dirname; do
  ln -s "$(type -P "$tool")" "$bin/$tool"
done
sandbox=(env -i HOME="$tmp" PATH="$bin" GIT_CONFIG_NOSYSTEM=1 GIT_TEMPLATE_DIR="$tmp/templates")
cd "$tmp"
"${sandbox[@]}" git init -q -b main "$repo"
"${sandbox[@]}" git -C "$repo" worktree add -q --orphan -b linked "$linked"

cat > "$bin/du" <<'SCANNER'
#!/usr/bin/env bash
set -eu
tool="${0##*/}"
printf '%s\n' "$tool" >> "$HOME/calls"
if [[ $tool == bdu ]]; then
  [[ $1 == --no-tui ]]
  shift
fi
[[ $# == 3 && $1 == -sk && $2 == -- ]]
if IFS= read -r -n 1; then exit 1; fi
path="$3"
printf 'scanner diagnostic\n' >&2
if [[ $tool == du ]]; then
  if [[ $MODE == invalid_du && $path == "$HOME/main" ]]; then
    printf '42\t%s\textra\n' "$path"
    exit 0
  fi
  printf '42\t%s\n' "$path"
  [[ $MODE != failed || $path != "$HOME/main" ]]
  exit
fi
case "$MODE" in
  success) printf '0\t%s\n' "$path" ;;
  malformed) printf 'junk 3\t%s\n' "$path" ;;
  negative) printf '%s\t%s\n' -3 "$path" ;;
  extra) printf '3\t%s\n\n' "$path" ;;
  multiple) printf '3\t%s\n4\t%s\n' "$path" "$path" ;;
  wrong) printf '3\t%s/other\n' "$path" ;;
  partial|failed) printf '3\t%s\n' "$path"; exit 1 ;;
esac
SCANNER
chmod +x "$bin/du"
ln -s du "$bin/bdu"

cd "$linked"
"${sandbox[@]}" git worktree list > "$tmp/list"
mapfile -t lines < "$tmp/list"
# Legacy labels stop at the first space, but the original Git lines stay intact.
printf '=== Git Worktrees ===\n\n→ main\t%s\n  feat/with\t%s\n\n' \
  "${lines[0]}" "${lines[1]}" > "$tmp/expected"
"${sandbox[@]}" "$wl" > "$tmp/out"
diff -u "$tmp/expected" "$tmp/out"

printf 'Usage: wl [--size]\n' > "$tmp/usage"
for flag in -h --help; do
  "${sandbox[@]}" "$wl" "$flag" > "$tmp/out"
  diff -u "$tmp/usage" "$tmp/out"
done
check_invalid() {
  local status=0
  "${sandbox[@]}" "$wl" "$@" > "$tmp/out" 2> "$tmp/err" || status=$?
  [[ $status == 2 && ! -s "$tmp/out" ]]
  diff -u "$tmp/usage" "$tmp/err"
}
check_invalid --unknown
check_invalid --size extra
[[ ! -s "$tmp/calls" ]]

check_sizes() {
  local mode="$1" main_size="$2" linked_size="$3" calls="$4"
  local -a actual
  : > "$tmp/calls"
  "${sandbox[@]}" MODE="$mode" "$wl" --size <<< 'input' > "$tmp/out" 2> "$tmp/err"
  printf '=== Git Worktrees ===\n\n→ main\t%s\t%s\n  feat/with spaces\t%s\t%s\n\n' \
    "$main_size" "$repo" "$linked_size" "$linked" > "$tmp/expected"
  diff -u "$tmp/expected" "$tmp/out"
  mapfile -t actual < "$tmp/calls"
  if [[ -s "$tmp/err" || ${actual[*]} != "$calls" ]]; then
    printf '%s: expected "%s", got "%s"; stderr: %s\n' "$mode" "$calls" "${actual[*]}" "$(<"$tmp/err")" >&2
    exit 1
  fi
}

check_sizes success '0 KiB' '0 KiB' 'bdu bdu'
for mode in partial malformed negative extra multiple wrong; do
  check_sizes "$mode" '42 KiB' '42 KiB' 'bdu du bdu du'
done
check_sizes failed unavailable '42 KiB' 'bdu du bdu du'
rm "$bin/bdu"
check_sizes absent '42 KiB' '42 KiB' 'du du'
check_sizes invalid_du unavailable '42 KiB' 'du du'

cd "$repo"
(
  trap 'chmod u+rwx "$linked"' EXIT
  for permissions in 300 600; do
    chmod "$permissions" "$linked"
    if [[ ! -r $linked || ! -x $linked ]]; then
      check_sizes unreadable '42 KiB' unavailable du
    fi
  done
)
mv "$linked" "$tmp/moved"
check_sizes missing '42 KiB' unavailable du
ln -s "$tmp/moved" "$linked"
check_sizes symlink '42 KiB' unavailable du
printf 'wl tests passed\n'
