# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 live acceptance in progress.** Trusted tooling `3644fc9` preserves the journal context through a tooling refresh. M4 passed at `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. |
| Last verified result | Lockfile-only push B `a8a6411e04e5a3408eefbd276a5e07e322a4d369` passed 18 checks and confirmed teardown in `event-9efbffbc685240619807b48af9ebdf29`. Git tagged that exact tip. The first activation stopped at copy, leaving enrolled A unchanged. A retry used the existing tag and issued one switch. Pinned SSH observed the exact new boot after its SSH reboot acknowledgement was lost. Read-only HTTPS passed and the controller accepted B in `reconcile-tr870r45`. A repeat promotion preserved the same boot ID and tag. |
| Work in progress | Review `event-cfd6c574925f467682f3d20140ff560c` exited 41, confirmed teardown and was rejected by the merge gate. After main moved, the gate rejected the stale source/base pair. The docs-only event `event-981a1660c00241998f8b8b683dfc48cd` passed qualification. A tooling refresh interrupted evaluation before cutover. The pinned app still served B, and the same report evaluated as ineligible after journal reconciliation. A real skipped tip started no qualification. The batched docs tip `a179ffb` is qualifying with the one-time GRUB recovery drill. Evidence is in `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. |
| Decisions and blockers | Use one disposable guest at a time and drive Git pushes from an isolated fixture repository. |
| Next action | Verify the first push-driven deployment, run the recovery and headless drills, then request independent review. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
