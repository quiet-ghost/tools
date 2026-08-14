# Tools

One repository split into two functional directories:

- `dev-tools/` contains Git, GitHub, and worktree workflows.
- `project-bootstrap/` contains project generators and repository templates.

Add both `bin/` directories to `PATH`. Worktrees are created below
`${WT_ROOT:-$HOME/dev/worktrees}`. `repo-init` reads source templates from
`project-bootstrap/templates/repo` in this checkout.

Worktrees are intentionally excluded from Syncthing. Use `wth` to commit and
push in-progress work, then use `wt` on the other machine to fetch and open it.
