# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **1.1, pinned development shell. Help-dependency correction awaiting independent verification.** Current goal is milestones 1–2, OS-only; application code and milestones 3–6 are excluded. Step 1.1 and all milestone pass conditions remain pending. |
| Last verified result | Independent verification of `af51742aebd392cf4464f0ed955785cf91f382a5` passed locked shell entry with a cleared environment, required tool versions and Nix-store provenance, lock stability, operation-journal tests, flake checks without builds, and existing npm checks. Evidence: `reports/step-1.1-af51742-ywGf6E5O/report.json` in the [workstation state directory](PLAN.homelab.md#machines-network-and-state). Cleared-environment `nixos-rebuild --help` failed because `man` was absent; normal help used host-profile `man`, while read-only `list-generations` passed in the cleared environment. At correction start, the checkout was clean at that revision and journal status was `unrecorded` with a free local lock. |
| Work in progress | `flake.nix` and the generated `flake.lock` provide the enrollment-independent `x86_64-linux` workstation/builder shell. This correction overrides `nixos-rebuild-ng` with `withShellFiles = false`, selecting built-in argument help without a host manual-tool dependency and omitting generated completion/manual files. The lock is unchanged. The correction in this commit has not been built or tested; its shell behavior awaits fresh independent verification. |
| Decisions and blockers | The shell uses NixOS 26.11 Nixpkgs `3fa8acbc070dd90e4fca0ddf94ed5d7a891c889b`; disko, sops-nix and nixos-anywhere follow it. Installer test-only transitive inputs retain upstream pins. No enrollment or secrets are required to enter the shell. Documentation validator/tests could not start during prior verification because Python test dependencies were absent; test tooling is deferred beyond step 1.1. Keep private material in operator custody. Root has about 35 GiB free; the separate Nix filesystem has about 103 GiB after shell realization. Keep heavy writes off root and do not silently select alternate VM storage. Storage and nested-KVM proofs belong to later milestone-1 steps. |
| Next action | Independently verify the committed correction through locked `nix develop` with a cleared environment, including `nixos-rebuild --help`, bootstrap-tool availability and Nix-store provenance. Record the tested candidate revision and fresh evidence before marking step 1.1 passed. Step 1.2 (`just doctor`) follows that proof. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
