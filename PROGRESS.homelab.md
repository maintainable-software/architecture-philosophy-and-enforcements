# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 implementation integrated.** Live acceptance is in progress with trusted tooling `18eb485`. M4 passed at `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. |
| Last verified result | Pinned SSH, builder HTTPS and libvirt observations match the M4 handoff. The controller adopted HTTP A `72b3b890272b77b13faa99db4e797cf00281c646` in verified journal run `run-2FJwWmuWem`. The two probes of the app trust path and the historical lock provenance checks preceded successful adoption. Independent read-only checks after each failed attempt showed the original boot, disk, profiles and marker. |
| Work in progress | Real fixture push `a8a6411e04e5a3408eefbd276a5e07e322a4d369` changes only `package-lock.json`. Its worker began qualification as `event-9efbffbc685240619807b48af9ebdf29`. Entry and adoption evidence are in `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/`. The 19 release-policy tests passed with temporary Git repositories and a simulated target. |
| Decisions and blockers | Use one disposable guest at a time and drive Git pushes from an isolated fixture repository. |
| Next action | Verify the first push-driven deployment, run the recovery and headless drills, then request independent review. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
