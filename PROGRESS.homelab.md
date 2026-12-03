# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M4 started.** Qualify revisions in disposable environments. Enrolled target `lab` serves fixture A `72b3b890272b77b13faa99db4e797cf00281c646` at `https://app.lab.test/`. |
| Last verified result | Integrated candidate `890d7f95af56ef30596b6ed5728f114af0fb5d8a` passed all 17 required checks and teardown in `m4-b-pass-03` under implementation `4b9e65b`. The freshly installed accepted A fixture and the candidate boot served the expected revisions over pinned HTTPS on the same disposable disk, filesystem and marker, with distinct boot IDs and matching booted, running and profile paths. See `~/.local/state/nixos-homelab/qualifications/m4-b-pass-03/report.json`. |
| Work in progress | The live drills at implementation `4b9e65b` passed. The independent audit withheld milestone acceptance because source reuse could skip a declared Nixpkgs hash, two extra inputs shared log names, and a review contender published its report before the submission lock. The corresponding fixes and three focused regression tests are present. The earlier failure, isolation and runner-loss observations remain available in `~/.local/state/nixos-homelab/reports/m4-acceptance-Sbz0q46o/INDEX.md`. |
| Decisions and blockers | M1–M2 remain accepted by `~/.local/state/verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` (GO, 83/83 checks). Observe persistent A read-only. Workstation entry capacity was about 11 GiB available memory, with 34 GiB free on the operator state filesystem and 95 GiB on the Nix store filesystem. |
| Next action | Rerun a complete passing qualification and local merge with the fixed dispatcher, reject an invalid lock hash, and repeat review supersession and closure. Obtain a fresh independent review before marking M4 passed. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
