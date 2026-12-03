# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M6 in progress.** M5 passed at `d1a542e` and its accepted release history remains on hold. |
| Last verified result | Before M6 changes, `run-P8LmZruZX7` was verified and unlocked. `just lab-status` observed both enrolled guests with their original FD-backed roots, the active lab network, and the allocated backup disk detached. `just release-status lab` observed accepted headless `5068af45bcf93cc590305f08f6754babaa232f06`, matching the enrolled disk `hap-f8edf1f1d1bc4b8b`, its filesystem IDs and marker. M5 evidence is under `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. |
| Work in progress | Builder `a7dfa50` serves the dedicated SFTP endpoint on ext4 UUID `73861fcd-275b-4fb9-aaf8-551734cdf213`. Encrypted Restic repository `2321de4aa7de21d2226df4d92eac8accc37eb7f195cdf1d2ee87b546c340b4b8` initialized and verified from independent workstation custody. Restricted SFTP accepted the enrolled client, refused a shell command, and rejected the operator key. Evidence is under `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/`. App build `run-FbM3y9JGKJ` passed but the copy stopped before activation because deploy inherited the operator PATH. The journal was reconciled with M5 still serving. |
| Decisions and blockers | Keep the M5 promotion hold on `5c4fd8f` and use separate manual M6 fixture release records. Use the already allocated `hbk-16120beb47d6420c` volume and stage replacement installation against a different allocation. Run builds and drills sequentially. |
| Next action | Activate format-1 fixture A with the corrected build-copy environment. Run the backup, scheduling, and replacement-disk drills before changing the fixture format. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
