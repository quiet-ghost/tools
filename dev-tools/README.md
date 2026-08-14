# Dev Tools

Personal Git, GitHub, and worktree workflow commands.

Add `~/dev/tools/dev-tools/bin` to `PATH`. Shared worktree path logic lives in
`lib/wt-paths.sh`, and worktrees are created below
`${WT_ROOT:-$HOME/dev/worktrees}`.

## Handoff

Worktrees stay machine-local. Use `wth` to commit and push all current changes:

```bash
wth
wth "wip: finish parser"
```

On the other machine, run `wt` and select the branch. `wt` already fetches and
prunes remotes before listing branches.
