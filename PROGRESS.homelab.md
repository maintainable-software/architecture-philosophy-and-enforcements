# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 started.** Implement and verify the isolated local Git release controller on `nixos-project-setup`. M4 passed at `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. |
| Last verified result | The clean checkout started at `371b470`. Pinned SSH, builder HTTPS and libvirt observations match the final M4 handoff. HTTP fixture A `72b3b890272b77b13faa99db4e797cf00281c646` serves on the same enrolled application disk and boot. The persistent journal is verified and unlocked, the builder activation unit is inactive and the disposable inventory is empty. |
| Work in progress | Separate implementation work covers release policy and headless qualification. Entry snapshots are in `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. M4 review, failure, teardown and enrollment evidence is at `~/.local/state/nixos-homelab/reports/m4-acceptance-Sbz0q46o/INDEX.md`. |
| Decisions and blockers | Use one disposable guest at a time and drive Git pushes from an isolated fixture repository. |
| Next action | Integrate the release controller and trusted lab transport, exercise deterministic policy branches, then run HTTP and headless live acceptance and independent review. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
