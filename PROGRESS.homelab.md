# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **1.1, pinned development shell. Ready to start.** All six infrastructure milestones are pending. |
| Last verified result | In a clean checkout of `40d106921a2ea5e3ee6c68773fee542e338afa08`, `codex debug prompt-input` loaded the resume rule and checkpoint link. All five `bash scripts/test-homelab-operation.sh` cases passed, including recovery after a killed supervisor. The operator report is `reports/handoff-40d1069-g_n39joj.json` in the [workstation state directory](PLAN.homelab.md#machines-network-and-state). |
| Work in progress | At handoff the workstation journal reported `unrecorded` with a free local lock. The interruption drill used disposable state. On resume, inspect `git status --short --branch` and `bash scripts/homelab-operation.sh status` for newer work. |
| Decisions and blockers | Keep shared progress on this branch and machine-specific operation evidence in operator state. Step 1.1 can proceed. The storage and nested-KVM proofs belong to later steps in milestone 1. |
| Next action | Implement the pinned `nix develop` shell from [step 1.1](PLAN.homelab.md#1-boot-the-builder-and-prove-the-workstation-can-run-the-lab). Verify the pinned tools through that shell, including `just --version`, `virsh --version`, `qemu-img --version`, and the operation-journal tests. Record the tested revision and results here. The next step after that proof is 1.2, implementing `just doctor`. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
