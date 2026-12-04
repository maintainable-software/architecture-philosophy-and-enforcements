# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Both follow-up drills passed on 2026-12-04.** The enrolled `counter` runs v1 with four completed jobs. The isolated one-job historical restore is parked. [Live handover](docs/homelab-scenarios.md#hand-the-live-counter-back-to-v1--proven) · [Historical restore](docs/homelab-scenarios.md#restore-the-historical-one-job-snapshot-on-v1--proven) |
| Last verified result | On controller `8d68567`, run `run-ucXtbFfXRm` restored the original one-job snapshot on isolated disk `counter-e04efa0b70fd`. The fenced bytes matched, and independent live HTTP and SQLite reads simultaneously showed (1,1) on the copy and (4,4) on the enrolled target. After parking in `run-fr6YV37beF`, the enrolled target kept the same boot, services, disk and four jobs. |
| Work in progress | Both drills are complete. Handover `run-2iX5wodhqH` on `6849fc9` preserved jobs 1–3 from v2, accepted job 4 on v1 and verified all four after reboot. The earlier two-job copy, historical one-job copy and original v2 source each have their own retained disk. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | Preserve the three enrolled disks, archived source disks, parked copies, snapshots, private release records and workstation recovery kits. Use the [v1 runbook](PLAN.homelab.md#returning-the-original-counter-to-v1) for the starting conditions and evidence for each drill. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

The local lab has passed acceptance. When starting further work, reconcile the requested target and scope with this checkpoint, Git, the operation journal and the live lab.

Inside `nix develop`, check the workstation [operation journal](docs/DICTIONARY.md#operation-journal) with `bash scripts/homelab-operation.sh status`. At handoff its latest run was `run-fr6YV37beF`, verified with the local lock free. Run `just release-status TARGET` for each of the three targets below to compare the accepted release with the live boot, both services and current counts. During a disk-loss rehearsal, `just recovery-status counter-recovery` reports the saved phase and current libvirt disk mappings even while the writers are fenced. [Counter release runbook](PLAN.homelab.md#promote-a-persistent-counter-release)

| Target | Last verified release and disk | Handoff |
|---|---|---|
| `counter` | v1 `5bacbe53` on `counter-ffc226e72ab2` | Authoritative on the original SSH endpoint. Jobs 1–4 complete. The v2 source disk is offline and archived. |
| `counter-partial` | v2 `390e57c1` on `counter-e3ab6078e06f` | The interrupted promotion was reconciled. Both jobs are complete. |
| `counter-recovery` | v1 `ea54cab4` on `counter-2cd703d592f1` | Recovery phase `complete`, both jobs complete, release hold cleared. Source disk `counter-ddba7275915e` is archived and detached. The backup timer is disabled. |

The retained records below are relative to `${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab/`.

**Authoritative handover.** Keep `reports/counter-authoritative-v1-01/` with its private procedure, converted payload, receipts and archived v2 enrollment in `original/`. The saved `original-domain.xml` refers to the former canonical path now occupied by the live replacement. The archived source is `original/assets/system.qcow2` and uses the same SSH identity and ports as the live replacement. Keep the workstation enrollment kit under `recovery/counter/`. Independent proof is in `reports/counter-handovers-independent-6O2hlAOk/{handover,handover-files}.json`; the normal-command reads and peer comparisons are in `reports/counter-sequential-du5dNjWa/`. The earlier two-job rehearsal and the enrolled `counter-recovery` disk are separate from this handover.

**Parked v1 recovery disks.** The two-job copy is in `counter/v1-rehearsals/lossless-01/v1-guest/`. The one-job historical copy is in `counter/v1-historical-rehearsals/history-01/v1-guest/`. Keep each directory intact with its overlay, `runner-image` backing image reference, ownership record and SSH identity. Both transient domains are absent from libvirt. The enrolled `counter-recovery` in the table above serves a different v1 release and has its own disk. [V1 rehearsal runbook](PLAN.homelab.md#returning-the-original-counter-to-v1)

| Record | Location |
|---|---|
| Historical one-job restore and parking | `operations/run-ucXtbFfXRm/historical-restore.json`, `operations/run-fr6YV37beF/historical-park.json` and the private procedure and receipts under `reports/counter-historical-20261204/` |
| Simultaneous independent verification and final post-parking read | `reports/counter-handovers-independent-6O2hlAOk/historical.json` and `reports/counter-handovers-independent-6O2hlAOk/after-parking.json` |
| Original `counter` disk enrollment and ownership marker | `operations/run-lAaOjxBlAE/counter-enrollment.json` |
| Scenario 1 verification of both processes, disk, migrated job and snapshot | `reports/counter-promotion-YVs0NdJh/verification.json` |
| Original `counter` v2 acceptance and schema-1 database | `operations/run-zp8R129vQO/counter-acceptance.json` and `operations/run-zp8R129vQO/pre-migration.sqlite3` |
| Original `counter` readback for starting scenario 3, including boot, packages, retained release and job 1 | `reports/counter-partial-fuFtaMf1/original-after.json` |
| Scenario 3 verified refusal, independent before/after readbacks and repeated smoke | `operations/run-XostPUBOyY/counter-rollback.json` and `reports/counter-rollback-oezWKNIX/verification.json` |
| Source export, converted v1 database and fenced readback | In `counter/v1-rehearsals/lossless-01/`, `source.json`, `payload.json` and `v1-fenced.json` identify the files and checksums. Preserve the journal directories they reference along with the receipts `verified.json` and `parked.json`. |
| Independent verification of v1 serving both acknowledged jobs | `reports/counter-v1-NN9NAy4o/verification.json` indexes the live v1 and v2 observations. The controller fetched the restored file while both v1 services were fenced. The independent verifier reopened those saved bytes and recorded the file comparisons in `sqlite-files.json` in the same report directory. |
| Independent readbacks before, during and after recovery of the pending counter job | `reports/counter-partial-fuFtaMf1/verification.json` |
| Held v2 promotion, schema-1 snapshot, and v2 acceptance after recovery | `operations/run-z0ghFsM6b7/counter-partial-activation.json`, `operations/run-z0ghFsM6b7/pre-migration.sqlite3` and `operations/run-e5z0ZwNLCT/counter-acceptance.json` |
| Scenario 4 independent source, snapshot, fenced replacement and post-reboot observations | `reports/counter-recovery-816d5294/verification.json` indexes the four readbacks, their hashes, qualification and operation IDs, and measured times. |
| Scenario 4 accepted replacement | `operations/run-6ddxJgmKWn/counter-recovery.json` records the recovery. `counter-recovery/releases/counter-recovery/state.json` records the accepted disk and refers to `operations/run-6ddxJgmKWn/counter-acceptance.json`. |
| Lab M1–M6 and all seven local acceptance cases | `reports/local-acceptance-ayyWPukA/INDEX.md` |
| Counter app browser and disposable VM acceptance | `reports/counter-app-y7ApI2h8/` |

`counter-v1-01` passed. The controller’s reconciliation checks then changed, so the operator repeated qualification. Promotion used `counter-v1-02`, which records the tested controller hashes. The final controller regression logs in `reports/counter-promotion-YVs0NdJh/` record 306 Python tests run with 17 skipped and 39 Node tests passed.

Scenario 2 used `partial-v1-01` and `partial-v2-01`. The workstation suite at `5409ad1` ran 318 Python tests with 17 skipped and passed all 39 Node tests. Each disposable fresh install ran 318 Python tests with 18 skipped. The qualification reports include the browser suite, scanner results and teardown evidence.

The scenario 3 controller suite ran 321 Python tests with 17 skipped. All 39 Node tests passed. Workstation test logs are in `reports/counter-rollback-oezWKNIX/`.

At `df26634`, the workstation ran 341 Python tests with 17 skipped. All 39 Node tests, ESLint, operation-journal checks and skill synchronization passed. The logs are in `reports/counter-v1-NN9NAy4o/`.

**Scenario 4 recovery material.** The scheduled snapshot ID was `0d333e4ff8b9d4b7172d7dd601a4fcf628f328045832be6c59d07c16b400717e`. The private kit at `recovery/counter-recovery/` contains its payload and manifest under `snapshots/<snapshot-id>/` and the saved enrollment and installer image reference under `enrollment-<source-domain-uuid>/`. The current enrollment is `counter-recovery/persistent/`. Keep its private release repository, artifact roots and release history with the kit. [Disk-loss measurements and readbacks](docs/homelab-scenarios.md#4-recover-sqlite-after-disk-loss--proven)

The rehearsal directory `counter-recovery/recoveries/<snapshot-id>/` holds `progress.json`, the detached source enrollment in `original/`, and the saved `original-domain.xml`. That XML contains the pre-recovery path `persistent/assets/system.qcow2`, which now names the accepted replacement. Use the XML as historical evidence. The archived source image is `original/assets/system.qcow2` within the rehearsal directory.

The first timer disable attempt, `run-huVL4yJUKQ`, removed the running timer's unit link and systemd reported `failed/resources`. The scheduled backup had already succeeded. The operator reconciled the disable attempt as `incomplete`. With the stop-before-unlink fix in `71b8ae6`, a fresh enable/disable cycle ended in verified run `run-j0OsyxlMMv` with both timer and service inactive before source shutdown.

Scenario 4 used `recovery-v1-01`. At controller `9219274`, the workstation ran 331 Python tests with 17 skipped and passed all 39 Node tests. Operation-journal checks and skill synchronization passed. The log is `reports/counter-recovery-816d5294/9219274-regression.log`.

For the next eligible GitLab HTTP change, qualify the new tip against accepted baseline `9917d03c71fa314af8edfa1ddb1d1777e14c51af`. The last persistent promotion is recorded in `~/.local/state/gitlab-runner-lab/qualification-controller/persistent-acceptance-w6nz5oNJ/verification.json`. For GitLab work, use this checkout for the controller and the sibling `../gitlab-runner-lab/` directory for the runner VM. The [deployment runbook](PLAN.homelab.md#persistent-gitlab-http-deployment) identifies the GitLab target's separate journal and release state.
