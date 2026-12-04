# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Persistent v2 partial activation observed.** The controller holds v1 as accepted on `counter-partial`. Reconciliation and its final checks remain pending. |
| Last verified result | Controller `5409ad1` qualified v2 in `partial-v2-01`, including a disposable upgrade from (2, 1) to (2, 2) and verified VM/disk teardown. Persistent promotion `run-z0ghFsM6b7` recorded v2 web serving (2, 1) on boot `9e27fd5d-f497-43e2-991d-c04a1aae3367`, worker inactive, and v1 still accepted. Independent libvirt, pinned SSH, HTTP and SQLite checks confirm job 2 is pending on schema 2. See `reports/counter-partial-fuFtaMf1/held.json` and the run's verified schema-1 snapshot. |
| Work in progress | Starting from clean controller checkout `357f4a5`. The workstation journal shows verified promotion `run-zp8R129vQO` and a free lock. Live status confirms the original counter is ready on v2 with disk `counter-cc10c539433e` and no hold or pending operation. Session libvirt lists the original counter and GitLab HTTP VMs. Reserve the original counter for scenario 3. The separate workstation demo uses loopback port 8080 and the user units `homelab-counter-demo-web` and `homelab-counter-demo-worker`. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | Reconcile `counter-partial` on this recorded v2 boot. Verify job 2 completes once and the accepted release advances to the qualified v2 candidate `390e57c161ac126492734dc87cf3461fd7d6cf40`. |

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
