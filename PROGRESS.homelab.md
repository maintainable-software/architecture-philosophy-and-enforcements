# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M3 live fixture verified after reboot.** Builder deployment record reconciliation and independent review are pending. |
| Last verified result | M1–M2 remain accepted by `~/.local/state/verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` (GO, 83/83 checks). Fixture A is `72b3b890272b77b13faa99db4e797cf00281c646`, distinct from M2 A. Enrolled builder built and GC-rooted system `/nix/store/3snrz39aczhyysmzr2g02cdkbn9yijii-nixos-system-app-26.11.20261201.3fa8acb`. App switched and rebooted once. Before any repair-capable command, pinned SSH observed new boot ID `a79564d7-b4f6-4262-9bd4-d43b45b1941f`, matching booted/running/profile paths, the same domain and disk, and the original marker. The builder fetched the full SHA over verified HTTPS using the root retrieved by pinned administrative SSH. Wrong CA, wrong hostname, cross-network upstream, direct root SSH, operator SSH from the builder and a wrong app host pin were rejected. The upstream identity read the exact synthetic bytes and the proxy identity received permission denied. See `~/.local/state/nixos-homelab/reports/m3-fixture-a-ZTa9CDbx/`. |
| Work in progress | Runtime credential staging completed in `run-B5xuTQtrTi`. The real transfer and switch succeeded in `run-PlwAyimidb`, but reboot shut down the SSH transport before it returned the activation helper's exit status. The command exited 1, the builder has no active deployment job, and its durable pending candidate still names fixture A. Workstation and retained builder reports preserve this failure. |
| Decisions and blockers | Reconcile the interrupted operation from the observed stable state. The same candidate's existing already-current path can finalize the builder record from the new boot, without another copy, switch or reboot. |
| Next action | Reconcile `run-PlwAyimidb`, confirm the existing deploy command records fixture A as already current, and obtain independent review of the completed evidence. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
