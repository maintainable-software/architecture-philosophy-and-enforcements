# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M4 passed.** Independent review gave GO for implementation `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. Enrolled target `lab` serves fixture A `72b3b890272b77b13faa99db4e797cf00281c646` at `https://app.lab.test/`. |
| Last verified result | Integrated candidate `f75d2271a2a90fb7eb32fd926e7341102467c60a` passed all 18 required checks and teardown in `m4-b-pass-04` under corrected implementation `d9e5192`. A freshly installed accepted A fixture and the candidate boot served the expected revisions over pinned HTTPS on the same disposable disk, filesystem and marker, with distinct boot IDs. The matching passing pair advanced the real local test base. |
| Work in progress | None. The required fixture check exited 41 in `m4-f-reject-01`. The independent reaper reclaimed `m4-runner-loss-01`. The corrected runs rejected the wrong lock hash in `m4-wrong-pin-01` and verified supersession, safe late cleanup and closure in `m4-review-old-02` and `m4-review-successor-02`. The local gate rejected moved source, moved base and failed evidence. Persistent A's read-only observations match entry, the disposable inventory is empty, and the persistent journal is verified and unlocked. See `~/.local/state/nixos-homelab/reports/m4-acceptance-Sbz0q46o/INDEX.md` and `independent-review.md` in the same directory. |
| Decisions and blockers | One disposable guest at a time fit measured workstation capacity. Trivy recorded its advisory age and coverage limits for NixOS, BusyBox and Caddy's unversioned main module. The exact nested KVM derivation matched accepted M1–M2 evidence. The two distinct Nixpkgs imports and concurrent admission ordering passed focused regression tests. |
| Next action | Stop at the M4 boundary. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
