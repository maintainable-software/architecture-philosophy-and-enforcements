# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Scenario 4 started on 2026-12-04 from `c53bc8a`.** Three persistent counter rehearsals have passed. The new rehearsal uses a separate `counter-recovery` disk and an ordinary workstation backup timer. [Scenario 4 criteria](docs/homelab-scenarios.md#4-recover-sqlite-after-disk-loss--pending) |
| Last verified result | Qualification `recovery-v1-01` passed on controller `c528736`. Promotion `run-oyq4N4SylT` accepted v1 `ea54cab4` on disk `counter-ddba7275915e`. Seed `run-Ux1fSzOVfi` stopped the worker and acknowledged job 2. A separate pinned SSH, HTTP and SQLite read observed job 1 complete and job 2 pending at (2,1). See `reports/counter-recovery-816d5294/`. |
| Work in progress | The controller now routes a third target, `counter-recovery`. Its target isolation tests passed. Before provisioning it, live read-only checks confirmed both existing persistent targets reported `ready` at (2, 2) with no pending operation or hold. The original `counter` retains both releases. Its schema-1 snapshot contains job 1 at (1, 1). The v2 disk also contains completed job 2 and remains authoritative. The two [v1 recovery options](PLAN.homelab.md#returning-the-original-counter-to-v1) are untested. `counter-partial` retains its independent v2 boot and disk. The rollback journal is verified and its lock is free. The workstation demo has separate state on loopback port 8080 under user units `homelab-counter-demo-web` and `homelab-counter-demo-worker`. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | Restore scheduled snapshot `0d333e4ff8b9d4b7172d7dd601a4fcf628f328045832be6c59d07c16b400717e` to a verified blank disk, then inspect the two rows before releasing either writer. On `b98a7b1`, timer run `run-oWsJsENA0P` captured (2,1) and independent readback verified the service invocation, manifest, checksum and both jobs. The first disable attempt (`run-huVL4yJUKQ`) unlinked the running timer before stopping it. After reconciliation and the stop-order fix, run `run-j0OsyxlMMv` verified a fresh enable/disable cycle left the timer and service inactive. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

The local lab has passed acceptance. When starting further work, reconcile the requested target and scope with this checkpoint, Git, the operation journal and the live lab.

For the counters, open `nix develop` and run `just release-status counter` and `just release-status counter-partial`. On a settled target it reports the boot, both services and current counts. During a pending promotion, compare the live disk and boot with the recorded phase and hold. Check the workstation journal with `bash scripts/homelab-operation.sh status`. The [counter runbook](PLAN.homelab.md#promote-a-persistent-counter-release) covers qualification, promotion, and interrupted operations.

The retained records below are relative to `${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab/`.

| Record | Location |
|---|---|
| Original `counter` disk enrollment and ownership marker | `operations/run-lAaOjxBlAE/counter-enrollment.json` |
| Scenario 1 verification of both processes, disk, migrated job and snapshot | `reports/counter-promotion-YVs0NdJh/verification.json` |
| Original `counter` v2 acceptance and schema-1 database | `operations/run-zp8R129vQO/counter-acceptance.json` and `operations/run-zp8R129vQO/pre-migration.sqlite3` |
| Original `counter` readback for starting scenario 3, including boot, packages, retained release and job 1 | `reports/counter-partial-fuFtaMf1/original-after.json` |
| Scenario 3 verified refusal, independent before/after readbacks and repeated smoke | `operations/run-XostPUBOyY/counter-rollback.json` and `reports/counter-rollback-oezWKNIX/verification.json` |
| Independent readbacks before, during and after recovery of the pending counter job | `reports/counter-partial-fuFtaMf1/verification.json` |
| Held v2 promotion, schema-1 snapshot, and v2 acceptance after recovery | `operations/run-z0ghFsM6b7/counter-partial-activation.json`, `operations/run-z0ghFsM6b7/pre-migration.sqlite3` and `operations/run-e5z0ZwNLCT/counter-acceptance.json` |
| Lab M1–M6 and all seven local acceptance cases | `reports/local-acceptance-ayyWPukA/INDEX.md` |
| Counter app browser and disposable VM acceptance | `reports/counter-app-y7ApI2h8/` |

`counter-v1-01` passed. The controller’s reconciliation checks then changed, so the operator repeated qualification. Promotion used `counter-v1-02`, which records the tested controller hashes. The final controller regression logs in `reports/counter-promotion-YVs0NdJh/` record 306 Python tests run with 17 skipped and 39 Node tests passed.

Scenario 2 used `partial-v1-01` and `partial-v2-01`. The workstation suite at `5409ad1` ran 318 Python tests with 17 skipped and passed all 39 Node tests. Each disposable fresh install ran 318 Python tests with 18 skipped. The qualification reports include the browser suite, scanner results and teardown evidence.

The scenario 3 controller suite ran 321 Python tests with 17 skipped. All 39 Node tests passed. Workstation test logs are in `reports/counter-rollback-oezWKNIX/`.

For the next eligible GitLab HTTP change, qualify the new tip against accepted baseline `9917d03c71fa314af8edfa1ddb1d1777e14c51af`. The last persistent promotion is recorded in `~/.local/state/gitlab-runner-lab/qualification-controller/persistent-acceptance-w6nz5oNJ/verification.json`. For GitLab work, use this checkout for the controller and the sibling `../gitlab-runner-lab/` directory for the runner VM. The [deployment runbook](PLAN.homelab.md#persistent-gitlab-http-deployment) identifies the GitLab target's separate journal and release state.
