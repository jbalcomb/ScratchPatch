# Working rules for any AI agent

These rules apply to every project in ScratchPatch, whichever agent or tool is doing the work.
A project folder may add its own notes (README, PLAN, AGENTS.md); those add to these rules.

## Before handing over a command or calling work ready

* Review the change first.
* Check every network call for timeouts, 5xx errors, partial reads and dropped connections; retry, and resume
  downloads and uploads rather than restarting them.
* Check shared resources: SQLite locking and concurrent writers, container names, ports (see the port table in
  `README.md`).
* Run the exact commands you hand over, end to end, including with simulated failures.
* Nothing is ready until it has actually run.

## Giving commands

* Each command in its own code block, so it can be copied on a phone.
* Real values only, never placeholders.
* James is often on his phone. Don't ask for desk-only steps (web dashboards, app setup) without checking he
  is at a computer.

## Files and naming

* Prefer TSV over CSV for tabular files.
* Stay tool-neutral: agent instructions go in `AGENTS.md`, use generic names and formats, and add no
  single-vendor conventions unless a tool requires them.

## Repository conventions

* One top-level folder per project, with its own README, dependencies and tests. Nothing project-specific at
  the root.
* Each project also has its own long-lived branch named after it (for example `recommender`, `pdf-parser`),
  worked in its own git worktree. Commit on the project branch, merge it into `main`, and push both.
* No pull requests.
* GitHub Actions workflows live in `.github/workflows/`, named after their project, with `working-directory`
  set to the project folder, triggered only by changes under it.
* Workstation services listen on localhost on an unused port and are reached through Tailscale Serve; the
  ports in use are in `README.md`. Secrets stay out of the repo.
