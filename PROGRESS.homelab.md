# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M6 passed.** Independent review gave GO for `cbce0bcf61b47f595ca2911954f62fd2013d6e6f` against the [M6 pass condition](PLAN.homelab.md#6-prove-backup-restore-and-state-safe-rollback). The evidence index and review are under `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/`. |
| Last verified result | Builder `a7dfa50` uses dedicated disk `hbk-16120beb47d6420c`, ext4 UUID `73861fcd-275b-4fb9-aaf8-551734cdf213`, restricted SFTP, and Restic repository `2321de4aa7de21d2226df4d92eac8accc37eb7f195cdf1d2ee87b546c340b4b8`. On-demand, ordinary timer, and power-off catch-up backups matched the independent fixture checksum. The partial export, failed hook, unreachable endpoint, and physically missing volume added zero accepted snapshots. The original disk serves format-2 C and `run-bri60t9GIa` accepted final snapshot `1c90a6fd6c9afb7833d26b4e2c4f883c8d532d4cecb7b311f4a32154f51f2803`. The journal is verified and unlocked. |
| Work in progress | Live M6 drills are complete. Recovery `run-cMSsa6yEj1` restored 38 record bytes and 2 format bytes from ordinary snapshot `7d232af645de9d2da831f4a1f91a61dde352dac1355de5a3fd063573297cef4e` to blank `hap-dad63004bd124865`. The staged interruption, inactive units, retry, new append across reboot, and handback to `hap-f8edf1f1d1bc4b8b` all passed. A `19157ec` read B `04782c6`'s acknowledged write after rollback and appended again. The failed and delayed migration reused the same pre-change snapshot. C preserved all 128 final record bytes and the same boot after refusing the incompatible format-1 rollback. The Python suite ran 249 tests with 17 skipped and the journal suite passed. |
| Decisions and blockers | Snapshot age at shutdown was 292.6 seconds. Time to usable service was 101.4 seconds, including a 15.3-second fetch while detached. Handback took 136.9 seconds. Through handback, sampled combined QEMU RSS peaked at 5.04 GiB and allocated images at 13.28 GiB. The plan leaves numeric recovery objectives unspecified. The intentional M5 promotion hold on `5c4fd8f` is byte-for-byte unchanged. Corrected-main redeployment and the joint cold-start verification remain open for full-plan acceptance. |
| Next action | Stop at the M6 boundary. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
