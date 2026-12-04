# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Counter app implementation and acceptance passed on 2026-12-04.** The [counter runbook](PLAN.homelab.md#run-the-counter) covers the Python/SQLite workload, its separate worker and both Nix packages. The tested `counter-app/` Git tree is `b09edbd6ced881fdaa76700b3cbf8b2eca15b87b`. |
| Last verified result | Chromium passed the three planned scenarios with v1 `mnp2fg9wj5lsy11ir1phghqkc1n0rajx-homelab-counter-v1` and v2 `24pvk9hippa01i7yvrrbpipmzj1cy83f-homelab-counter-v2`. A separate disposable NixOS VM switched both systemd services to v2, retained (1, 1) and reached (2, 2) after another click. A worker interrupted during the delay resumed pending work on a migrated database. The private evidence directory is `~/.local/state/nixos-homelab/reports/counter-app-y7ApI2h8/`. |
| Work in progress | The v2 workstation demo started on loopback port 8080 as transient user units `homelab-counter-demo-web` and `homelab-counter-demo-worker`. Its initial read-only smoke observed the exact v2 package and (0, 0). Stop it with `systemctl --user stop homelab-counter-demo-web homelab-counter-demo-worker`. The enrolled homelab app and the dedicated GitLab VM continue to own their respective fixture releases. |
| Decisions and blockers | **M6 is parked on the original app disk.** Handback `run-Momp3QZejq` independently read back format-2 snapshot `1efc08e07f6c78d723f8ceaeb097235ffb42d44a20ecbfb643e31fd90dc621fb` before returning the app to the retained M5 release. Its format-2 writer fence belongs to that run. The matching M6 release record is archived as `parked-m6-release.json` beside `handback.json`. After the GitLab upgrade, the enrolled app still ran its accepted local release `2d2d05046439660c024c21a6d8f70758939ff7a5` on its prior boot. Its release controller has no pending operation or promotion hold. The M6 recovery evidence remains in `~/.local/state/nixos-homelab/reports/m6-acceptance-xoVcKaRy/INDEX.md`. |
| Next action | The counter demo is ready to use. For a subsequent eligible GitLab HTTP fixture change, qualify the new tip against accepted baseline `9917d03c71fa314af8edfa1ddb1d1777e14c51af` and follow [Persistent GitLab HTTP deployment](PLAN.homelab.md#persistent-gitlab-http-deployment). Promotion evidence is in `~/.local/state/gitlab-runner-lab/qualification-controller/persistent-acceptance-w6nz5oNJ/verification.json`. Local M1–M6 and all seven local acceptance cases are indexed in `~/.local/state/nixos-homelab/reports/local-acceptance-ayyWPukA/INDEX.md`. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

The local lab has passed acceptance. When starting further work, reconcile the requested target and scope with this checkpoint, Git, the operation journal and the live lab.

For GitLab work, use this checkout for the controller and the sibling `../gitlab-runner-lab/` directory for the runner VM. The [deployment runbook](PLAN.homelab.md#persistent-gitlab-http-deployment) identifies the GitLab target's separate journal and release state.
