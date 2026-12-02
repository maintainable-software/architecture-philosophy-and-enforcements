# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **1.2, workstation diagnostics and disposable storage probe, in progress.** The read-only diagnostics increment passed independent verification at `18ecd30f377cc83e16fd7ad2d3623ac1643f18b9`. The disposable storage probe is beginning. Step 1.1, pinned development shell, remains passed at `dd40ba9ce36f083f40db1dcce5c144ac52347db6`. Current goal is milestones 1–2, OS-only; application code and milestones 3–6 are excluded. Full step 1.2 and milestone pass conditions remain pending. |
| Last verified result | At `18ecd30f377cc83e16fd7ad2d3623ac1643f18b9`, the exact locked command `just doctor --read-only` exited 0. Its harness passed 46 assertions in 35 commands; four unsupported capability fixtures, an invalid mount and overlapping subnets failed closed. Evidence: `reports/step-1.2a-18ecd30-u45vk8y9/report.json` in the [workstation state directory](PLAN.homelab.md#machines-network-and-state). Checkout, lockfile, inventory and operation journal were unchanged; no QEMU process or VM image was created. Step 1.1 remains passed at `dd40ba9ce36f083f40db1dcce5c144ac52347db6`; its evidence is `reports/step-1.1-dd40ba9-GreIYTNG/report.json`. The earlier `159ca526c1f4bb251cb29677eae3fc94147bb9e2` failure remains in its private report/history. |
| Work in progress | Begin the disposable storage probe, which is the remaining part of step 1.2. The read-only increment does not prove QEMU access, sparse growth, locking, access restrictions, or marker persistence through reboot. No QEMU or VM-image experiment has run yet. |
| Decisions and blockers | Keep private material and raw logs in operator custody. The recorded capacity is about 34.95 GiB available on root, 102.72 GiB available on the separate `/nix` filesystem, and 327.57 GiB available on `/mnt/ssd` (NTFS3). Checkout, lockfile, inventory and journal were unchanged by the verified read-only increment. Do not mark full step 1.2 or milestones 1 or 2 passed before their required evidence. |
| Next action | Implement and independently verify the disposable QEMU storage probe for access, sparse growth, locking, restrictions and marker persistence through reboot. Recheck the selected mount identity before any write. Step 1.2 and milestones remain pending. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
