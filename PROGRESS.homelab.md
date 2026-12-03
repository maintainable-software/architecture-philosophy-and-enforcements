# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 live acceptance in progress.** Trusted tooling `4ebb7bc` fixes the first builder activation attempt and supports a retry after proving the switch never started. M4 passed at `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. |
| Last verified result | The controller adopted enrolled HTTP A `72b3b890272b77b13faa99db4e797cf00281c646` in `run-2FJwWmuWem`. The lockfile-only push `a8a6411e04e5a3408eefbd276a5e07e322a4d369` passed 18 checks and confirmed guest and disk teardown in `event-9efbffbc685240619807b48af9ebdf29`. The trusted builder matched the tested fixture, and Git tagged that exact tip. Activation stopped at copy in `run-WjPlelLxvp` because the supervised process could not locate `nix`. Pinned observations confirmed the original A boot, paths, disk and marker. |
| Work in progress | The operator is retrying the original tagged candidate using the same evidence after verifying that no switch ran. The tag-push event was ignored, a nonsemantic main push was rejected, and 19 release-policy tests passed with real Git and a simulated target. Private evidence is in `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. |
| Decisions and blockers | Use one disposable guest at a time and drive Git pushes from an isolated fixture repository. |
| Next action | Verify the first push-driven deployment, run the recovery and headless drills, then request independent review. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
