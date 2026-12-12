# Keep user fzf defaults from injecting commands or changing picker output.
styled_fzf() (
  local fzf="$1"
  shift
  unset FZF_DEFAULT_OPTS FZF_DEFAULT_OPTS_FILE FZF_DEFAULT_COMMAND

  local -a size=(--height=20% --min-height=4+)
  if [[ ${1-} == --tall ]]; then
    size=(--height=40% --min-height=7+)
    shift
  fi

  exec "$fzf" \
    "${size[@]}" \
    --layout=reverse \
    --border=rounded \
    --padding=1 \
    --info=inline-right \
    --no-separator \
    --color=bg+:#26233a,bg:#191724,spinner:#9ccfd8,hl:#c4a7e7,fg:#e0def4,header:#9ccfd8,info:#ebbcba,pointer:#9ccfd8,marker:#eb6f92,fg+:#e0def4,prompt:#c4a7e7,hl+:#c4a7e7,border:#6e6a86 \
    "$@"
)
