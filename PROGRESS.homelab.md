# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **1.2, workstation diagnostics and disposable storage probe, started.** Step 1.1, pinned development shell, passed independent verification at `dd40ba9ce36f083f40db1dcce5c144ac52347db6`. Current goal is milestones 1–2, OS-only; application code and milestones 3–6 are excluded. Milestone pass conditions remain pending. |
| Last verified result | Fresh independent verification of `dd40ba9ce36f083f40db1dcce5c144ac52347db6` passed fully cleared shell entry without enrollment, all 46 executable paths pinned, corrected cleared-environment `nixos-rebuild --help` and `list-generations`, `nixos-anywhere --help`, five journal cases, 39 Node tests and lint, 85 rebuild tests, and flake and skills checks. Observed versions: just 1.59.0, virsh 12.8.0, QEMU 11.1.2. Evidence: `reports/step-1.1-dd40ba9-GreIYTNG/report.json` in the [workstation state directory](PLAN.homelab.md#machines-network-and-state). Earlier evidence `reports/step-1.1-af51742-ywGf6E5O/report.json` remains preserved. Python documentation checks did not run because `markdown_it` and `yaml` dependencies were unavailable; those checks are outside step 1.1. |
| Work in progress | Begin step 1.2 by running `just doctor` read-only diagnostics, then perform the actual disposable QEMU storage probe on `/mnt/ssd` as specified in the plan. No step 1.2 command or probe result is claimed yet. |
| Decisions and blockers | Keep private material and raw logs in operator custody. At the verified shell run, root had 34.95 GiB free, the Nix store used 102.73 GiB, and `/mnt/ssd` had about 327.57 GiB free. No lab changes were made. Python documentation checks remain unrun because `markdown_it` and `yaml` were missing; they are outside step 1.1. Do not mark milestone 1 or 2 passed. |
| Next action | Run the step 1.2 `just doctor` diagnostics, then verify disposable QEMU storage access, sparse growth, locking, permissions and persistence on `/mnt/ssd`; record the observed outcome and evidence before advancing. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
