# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Scenario 3 in progress on the original counter VM.** On 2026-12-04, checkout `989d995` had a clean worktree and the journal reported scenario 2 verified with the lock free. Fresh readbacks matched the recorded v2 boot, disk, release and completed job 1. Both targets were ready with no hold. Evidence is under `reports/counter-rollback-oezWKNIX/`. |
| Last verified result | On disk `counter-e3ab6078e06f`, promotion `run-z0ghFsM6b7` kept v1 `69d7d4e4` accepted while qualified v2 `390e57c1` served (2, 1) and the worker was inactive. Reconciliation `run-e5z0ZwNLCT` resumed that boot, completed job 2 once and accepted v2. Independent readbacks confirmed both v2 processes, schema 2, the original job IDs complete at (2, 2), and a single schema change. `reports/counter-partial-fuFtaMf1/verification.json` indexes the private evidence. |
| Work in progress | At handoff both persistent counter targets reported `ready`, with `pending` and `hold` null. `counter-partial` served v2 at (2, 2). The original `counter` served `0773865c` at (1, 1) on its pre-rehearsal boot and disk `counter-cc10c539433e`. Its retained v1 is `5bacbe53`. Preserve that release history and pre-migration snapshot for scenario 3. The workstation demo has separate state on loopback port 8080 under user units `homelab-counter-demo-web` and `homelab-counter-demo-worker`. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | Prepare [scenario 3](docs/homelab-scenarios.md#3-refuse-an-incompatible-rollback--pending) on the original `counter` target. Compare its live status with the saved original-target readback below. Implement the counter rollback entry point and live schema check. Complete a second click under v2 and record the boot, both service packages and job IDs. Request rollback to v1 and verify refusal on the same v2 boot with both services, schema 2 and both completed jobs intact. |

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
| Independent readbacks before, during and after recovery of the pending counter job | `reports/counter-partial-fuFtaMf1/verification.json` |
| Held v2 promotion, schema-1 snapshot, and v2 acceptance after recovery | `operations/run-z0ghFsM6b7/counter-partial-activation.json`, `operations/run-z0ghFsM6b7/pre-migration.sqlite3` and `operations/run-e5z0ZwNLCT/counter-acceptance.json` |
| Lab M1–M6 and all seven local acceptance cases | `reports/local-acceptance-ayyWPukA/INDEX.md` |
| Counter app browser and disposable VM acceptance | `reports/counter-app-y7ApI2h8/` |

`counter-v1-01` passed. The controller’s reconciliation checks then changed, so the operator repeated qualification. Promotion used `counter-v1-02`, which records the tested controller hashes. The final controller regression logs in `reports/counter-promotion-YVs0NdJh/` record 306 Python tests run with 17 skipped and 39 Node tests passed.

Scenario 2 used `partial-v1-01` and `partial-v2-01`. The workstation suite at `5409ad1` ran 318 Python tests with 17 skipped and passed all 39 Node tests. Each disposable fresh install ran 318 Python tests with 18 skipped. The qualification reports include the browser suite, scanner results and teardown evidence.

For the next eligible GitLab HTTP change, qualify the new tip against accepted baseline `9917d03c71fa314af8edfa1ddb1d1777e14c51af`. The last persistent promotion is recorded in `~/.local/state/gitlab-runner-lab/qualification-controller/persistent-acceptance-w6nz5oNJ/verification.json`. For GitLab work, use this checkout for the controller and the sibling `../gitlab-runner-lab/` directory for the runner VM. The [deployment runbook](PLAN.homelab.md#persistent-gitlab-http-deployment) identifies the GitLab target's separate journal and release state.
