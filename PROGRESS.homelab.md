# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M4 started.** Qualify revisions in disposable environments. Enrolled target `lab` serves fixture A `72b3b890272b77b13faa99db4e797cf00281c646` at `https://app.lab.test/`. |
| Last verified result | Integrated candidate `f75d2271a2a90fb7eb32fd926e7341102467c60a` passed all 18 required checks and teardown in `m4-b-pass-04` under corrected implementation `d9e5192`. A freshly installed accepted A fixture and the candidate boot served the expected revisions over pinned HTTPS on the same disposable disk, filesystem and marker, with distinct boot IDs. The matching passing pair advanced the real local test base. |
| Work in progress | Corrected live reruns rejected the mismatched lock hash before build in `m4-wrong-pin-01`, then demonstrated supersession, safe late cleanup and closure in `m4-review-old-02` and `m4-review-successor-02`. The earlier F exit-41 and runner-loss observations cover the unchanged paths. Persistent A's final read-only observations match entry, the session libvirt inventory is empty, and the persistent journal is verified and unlocked. See `~/.local/state/nixos-homelab/reports/m4-acceptance-Sbz0q46o/INDEX.md` and its checksum manifests. |
| Decisions and blockers | M1–M2 remain accepted by `~/.local/state/verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` (GO, 83/83 checks). Observe persistent A read-only. Workstation entry capacity was about 11 GiB available memory, with 34 GiB free on the operator state filesystem and 95 GiB on the Nix store filesystem. |
| Next action | Obtain a fresh independent review of the corrected implementation and combined evidence before marking M4 passed. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
