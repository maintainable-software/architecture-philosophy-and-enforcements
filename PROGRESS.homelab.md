# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M6 in progress.** M5 passed at `d1a542e` and its accepted release history remains on hold. |
| Last verified result | Format-1 fixture A `19157ecc48aac9ae6f1992a9a1a7e2936881db87` booted on original `hap-f8edf1f1d1bc4b8b` in `run-AHxNme5nwS`. `run-cQdXES51Ip` verified on-demand snapshot `17152147efd69d9ec804036a0b370d63e04d061e7c0fbdd7af0acf0907d34da9` against the independent 38-byte records file. Partial export, failed export hook, unreachable SFTP, and absent volume returned failure and left the repository's accepted list identical. Builder `a7dfa50` and the recovered endpoint retained ext4 UUID `73861fcd-275b-4fb9-aaf8-551734cdf213` and Restic ID `2321de4aa7de21d2226df4d92eac8accc37eb7f195cdf1d2ee87b546c340b4b8`. |
| Work in progress | Schedule `run-laYURaV65k` verified ordinary snapshot `7d232af645de9d2da831f4a1f91a61dde352dac1355de5a3fd063573297cef4e` and power-off catch-up `3f6b0fc8670d9e1614cf04d466bbaa143040a6fa98d4dd17e18763d6672c6024`. Live recovery `run-cMSsa6yEj1` restored 38 record bytes and 2 format bytes to replacement `hap-dad63004bd124865`, recovered from staged exit 75 with all three units held, and verified a new append after reboot. Original disk `hap-f8edf1f1d1bc4b8b` resumed after the replacement stopped and retained its newer 58-byte records. The ordinary snapshot was 292.6 seconds old at shutdown. Read-only smoke passed after 101.4 seconds, including the verified fetch while detached. Evidence is in `recovery-drill/lab/run-SzHljlGV79/record.json` under private operator state. |
| Decisions and blockers | Keep the M5 promotion hold on `5c4fd8f` and use separate manual M6 fixture release records. Use the already allocated `hbk-16120beb47d6420c` volume and stage replacement installation against a different allocation. Run builds and drills sequentially. |
| Next action | Compatible B `04782c6` acknowledged `m6-written-under-b`. Rollback `run-v76q9wn8IM` booted retained A, verified B's bytes through read-only smoke, and acknowledged `m6-written-after-rollback-a`. Both hashes match independent records. Run the delayed and failed format-2 migration and verify refusal of an incompatible rollback. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
