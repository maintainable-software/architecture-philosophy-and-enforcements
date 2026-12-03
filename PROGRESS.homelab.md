# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M5 live acceptance in progress.** Trusted tooling `3644fc9` preserves the journal context through a tooling refresh. M4 passed at `d9e5192835f51a2f9e24ddb14bb384f333d460c2`. |
| Last verified result | A real push automatically qualified, tagged, activated, smoke-tested and accepted HTTP docs tip `a179ffbbbb4bef96ef2f7375d6f69530f4803804` in `event-531d9579e92b429f8bbc9b21463d72d9`. Its qualifying ancestor received no tag. The same qualification recorded a serial kernel panic and independent GRUB recovery to B on the disposable disk before confirmed teardown. A controlled post-acceptance bug report exercised manual rollback to HTTP B `a8a6411e04e5a3408eefbd276a5e07e322a4d369`, verified over pinned read-only HTTPS on a new boot. |
| Work in progress | HTTP revision `1f531e23fad6e3316baeafd714d9f7c33cd111d9` passed qualification in `event-f449b4c754204fcd98b33fb10aeb7c75` and activated. An injected smoke comparison failed after cutover and held promotion. The candidate served while B stayed accepted. A replay stayed held, and manual rollback restored B with verified HTTPS. The interrupted-cutover drill is qualifying before headless onboarding. Evidence is in `~/.local/state/nixos-homelab/reports/m5-acceptance-j7vSNgLX/INDEX.md`. |
| Decisions and blockers | Use one disposable guest at a time and drive Git pushes from an isolated fixture repository. |
| Next action | Verify the first push-driven deployment, run the recovery and headless drills, then request independent review. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
