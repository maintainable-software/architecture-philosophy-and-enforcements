# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Persistent counter promotion passed on 2026-12-04. One of four counter rehearsals is proven.** Controller `d6baaff` deployed counter app tree `b09edbd6ced881fdaa76700b3cbf8b2eca15b87b`. The [scenario catalog](docs/homelab-scenarios.md#persistent-counter-rehearsals) records the remaining pass conditions. |
| Last verified result | V1 `5bacbe5386ec24f7e80bf22448fab12d7571ab94` (`counter-v1-02`, promotion `run-yuoJR6fq43`) accepted one click and completed job 1. V2 `0773865c1562a002741a488a3e632942e9c519a6` passed fresh installation and the disposable upgrade from v1 in `counter-v2-01`. Both disposable VMs and disks were removed. Promotion `run-zp8R129vQO` verified the schema-1 snapshot before rebooting the original disk into v2. Both running processes used the qualified v2 package. Job 1 was complete in schema 2 and two read-only HTTP requests returned (1, 1). |
| Work in progress | At handoff, the dedicated session VM `nixos-homelab-counter` was serving v2 on disk `counter-cc10c539433e`. Release status was `ready`, with `pending` and `hold` both null. Keep this disk and its accepted history for scenario 3. The separate workstation demo uses loopback port 8080 and the user units `homelab-counter-demo-web` and `homelab-counter-demo-worker`. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | Prepare [scenario 2](docs/homelab-scenarios.md#2-recover-a-partially-activated-release--pending) on its own v1 disk. The current controller owns one named persistent counter VM and checks for one completed job before promotion. The next rehearsal needs an independently addressable target and a cutover with a second job pending at (2, 1). Its pass condition is to hold v1 as accepted during partial activation, then finish the same candidate and complete that job exactly once at (2, 2). |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

The local lab has passed acceptance. When starting further work, reconcile the requested target and scope with this checkpoint, Git, the operation journal and the live lab.

For the counter, open `nix develop` and run `just release-status counter`. On a settled target it reports the boot, both services and current counts. During a pending promotion, compare the live disk and boot with the recorded phase and hold. Check the workstation journal with `bash scripts/homelab-operation.sh status`. The [counter runbook](PLAN.homelab.md#promote-a-persistent-counter-release) covers qualification, promotion, and interrupted operations.

The retained records below are relative to `${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab/`.

| Record | Location |
|---|---|
| Enrollment of the persistent disk and its ownership marker | `operations/run-lAaOjxBlAE/counter-enrollment.json` |
| Independent readback of both processes, the original disk, migrated job, and pre-migration snapshot | `reports/counter-promotion-YVs0NdJh/verification.json` |
| V2 acceptance and the verified schema-1 database | `operations/run-zp8R129vQO/counter-acceptance.json` and `operations/run-zp8R129vQO/pre-migration.sqlite3` |
| Lab M1–M6 and all seven local acceptance cases | `reports/local-acceptance-ayyWPukA/INDEX.md` |
| Counter app browser and disposable VM acceptance | `reports/counter-app-y7ApI2h8/` |

`counter-v1-01` passed. The controller’s reconciliation checks then changed, so the operator repeated qualification. Promotion used `counter-v1-02`, which records the tested controller hashes. The final controller regression logs in `reports/counter-promotion-YVs0NdJh/` record 306 Python tests run with 17 skipped and 39 Node tests passed.

For the next eligible GitLab HTTP change, qualify the new tip against accepted baseline `9917d03c71fa314af8edfa1ddb1d1777e14c51af`. The last persistent promotion is recorded in `~/.local/state/gitlab-runner-lab/qualification-controller/persistent-acceptance-w6nz5oNJ/verification.json`. For GitLab work, use this checkout for the controller and the sibling `../gitlab-runner-lab/` directory for the runner VM. The [deployment runbook](PLAN.homelab.md#persistent-gitlab-http-deployment) identifies the GitLab target's separate journal and release state.
