# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **1.1, pinned development shell. Implementation in progress.** Current goal is milestones 1–2, OS-only; application code and milestones 3–6 are excluded. All milestone pass conditions remain pending. |
| Last verified result | Implementation began from clean `3eebf0f367ae92ec754924dba7da5c9a74ace127` on `nixos-project-setup`. The workstation journal reported `unrecorded` with a free local lock. Prior journal-test evidence remains `reports/handoff-40d1069-g_n39joj.json` in the [workstation state directory](PLAN.homelab.md#machines-network-and-state); no new shell checks have passed yet. |
| Work in progress | `flake.nix` and the generated `flake.lock` now provide the enrollment-independent `x86_64-linux` workstation/builder shell: journal utilities, Git/SSH, libvirt/QEMU clients, Nix, nixos-rebuild and nixos-anywhere. The lock resolved successfully from upstream GitHub inputs. Shell realization, tool provenance and journal tests await independent verification; step 1.1 is not passed. |
| Decisions and blockers | The shell uses NixOS 26.11 Nixpkgs `3fa8acbc070dd90e4fca0ddf94ed5d7a891c889b`; disko, sops-nix and nixos-anywhere follow it. Installer test-only transitive inputs retain upstream pins. No enrollment or secrets are required to enter the shell. Keep private material in operator custody. Root has about 35 GiB free; the separate Nix filesystem has about 106 GiB. Keep heavy writes off root and do not silently select alternate VM storage. Storage and nested-KVM proofs belong to later milestone-1 steps. |
| Next action | Resolve the shell lockfile, then independently verify tool versions and Nix-store provenance through `nix develop`, including `just`, `virsh`, `qemu-img` and bootstrap tools. Run the existing operation-journal tests with temporary isolated state; record the tested revision and evidence before marking step 1.1 passed. Step 1.2 (`just doctor`) follows that proof. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
