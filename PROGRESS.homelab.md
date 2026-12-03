# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 passed.** Independent review gave GO for implementation `e3f2c5e4920f5d70bb6559612ac258a683d6d08d`. HTTP live cases used `3644fc9` and headless live cases used `37568a2`. Final tooling `81bd9ca` has the reviewed source and is registered on the workstation and builder. |
| Last verified result | Real private Git pushes automatically promoted HTTP docs tip `a179ffb` in `event-531d9579e92b429f8bbc9b21463d72d9` and headless tip `5c4fd8f` in `event-966fedeae9a34b44babfcfe3da24a979`. The same controller qualified, promoted, smoke-tested and manually rolled back both fixtures. The live target serves and accepts headless `5068af45bcf93cc590305f08f6754babaa232f06` after rollback `run-CyWNpYwfjL`. Pinned SSH matched its revision and new boot ID, and the HTTP fixture ports had no listeners. The enrolled disk and marker match entry. |
| Work in progress | None. The disposable failed boot and recovery to the previous generation passed before teardown. HTTP failed-smoke and interrupted-switch holds preserved the earlier accepted release, and manual rollback restored it with pinned HTTPS. See `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/INDEX.md` and `independent-review.md` in the same directory. |
| Decisions and blockers | The final journal is verified and unlocked and the disposable inventory is empty. The recovered promotion hold remains because fixture main still points to the rolled-back headless tip `5c4fd8f`. Ordering cases used real isolated Git refs and a simulated target. The current policy and qualification suites passed 24 and 35 focused tests respectively. |
| Next action | Stop at the M5 boundary. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
