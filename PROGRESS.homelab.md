# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M3 started.** Compose and deploy HTTP fixture release A on the enrolled persistent lab. M1 and M2 passed at the OS-only boundary. |
| Last verified result | The accepted M1–M2 audit remains at `/home/gerkules/.local/state/verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` (GO, 83/83 checks). Fresh read-only observations match the accepted builder and M2 app B systems, host pins, original app disk and persistent marker. The app ran and booted M2 B `a923c1f029c43be0f122856e1005da63992005d5`. The builder had no pending deployment, and workstation operation `run-qPlDiTnL2o` was verified with the lock free. See `~/.local/state/nixos-homelab/reports/m3-fixture-a-ZTa9CDbx/baseline-*`. |
| Work in progress | The HTTP fixture, HTTPS proxy and read-only smoke check are implemented. Shell and Nix parsing, the existing OS command tests (46 run, 17 skipped), and operation journal tests passed. Pinned artifact evaluation, credential staging, live deployment and the post-reboot observations are pending. |
| Decisions and blockers | Preserve the enrolled identities, disk and original marker. Fixture release A has its own revision, separate from OS-only M2 A. Use the existing builder, deploy command and operation journal. |
| Next action | Implement and check the scoped fixture, then deploy a clean commit and collect verified HTTPS, isolation, credential and reboot evidence. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
