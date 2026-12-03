# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M6 in progress.** M5 passed at `d1a542e` and its accepted release history remains on hold. |
| Last verified result | Before M6 changes, `run-P8LmZruZX7` was verified and unlocked. `just lab-status` observed both enrolled guests with their original FD-backed roots, the active lab network, and the allocated backup disk detached. `just release-status lab` observed accepted headless `5068af45bcf93cc590305f08f6754babaa232f06`, matching the enrolled disk `hap-f8edf1f1d1bc4b8b`, its filesystem IDs and marker. M5 evidence is under `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. |
| Work in progress | Builder `d139c90` switched in `run-ia69h2ncrY`. Cold attachment `run-9CwGHfiY2J` verified separate root and backup FD sets. Init `run-vOJgZ2R5Uk` stopped before format on an argument mismatch. The wrapper was corrected at `daa1fed`. Switch `run-T1LsvbujU6` reached the exact profile but reported failure because the autostart unit tried the still-blank volume. Both attempts were reconciled incomplete after pinned observations of the expected serial, no signatures or format intent, and no active listener. Autostart now also requires a completed format record. |
| Decisions and blockers | Keep the M5 promotion hold on `5c4fd8f` and use separate manual M6 fixture release records. Use the already allocated `hbk-16120beb47d6420c` volume and stage replacement installation against a different allocation. Run builds and drills sequentially. |
| Next action | Build and activate the exact enrolled builder revision, attach the backup allocation, and verify the mounted repository before running fixture backups. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
