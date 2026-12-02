# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **Step 1.5 remains in progress; bounded installer media/evaluation increment passed** at `097a9c10579c75c625b22f6c0f1bdfbbb4552a6c`. Steps 1.1–1.4 remain passed. Goal remains milestones 1–2, OS-only; application code and milestones 3–6 are excluded. Neither OS milestone has passed. |
| Last verified result | Independent verification accepted the frozen revision: 30/30 criteria, 15 isolated helper scenarios, 9 ISO-embedded files compared, and 2 built-helper guard checks. The realized ISO is 1,508,474,880 bytes, SHA-256 `359fd84b1c7841e47ce2ec06de6711b7220d5949fa5cc8c521b8026712155c40`; build took 118.61 seconds. The check covered the two exact enrolled public bootstrap keys, key-only SSH, generated temporary host-key configuration, IPv4 MAC-bound DHCP, unattended serial UEFI boot, no default `copytoram` or disk formatting, and pinned 4 MiB split firmware. Minimum sampled free space was 34.91 GiB on `/`, 97.72 GiB on `/nix`, and 327.57 GiB on `/mnt/ssd`. Evidence: `reports/step-1.5-097a9c1-media-verifier-6Q0TI8Td/verification.json` and `reports/step-1.5-097a9c1-media-preparation-hJPq29Kd/proof.json` in native operator state. |
| Work in progress | The media/evaluation outputs are realized and independently checked. No guest was created or booted; no project network, disk formatting, or live authentication test occurred. The previously verified public enrollment and operator custody remain unchanged; the last enrollment journal remains verified and unlocked. |
| Decisions and blockers | Keep the goal OS-only through milestones 1–2; preserve earlier step 1.1–1.4 proofs and the descriptor-bound fdgroup requirement for every cold start because the accepted `/mnt/ssd/nixos-homelab/images` path is on shared `0777` `ntfs3`. Do not add a path fallback or alter host permissions. No domains or project network exist yet. Keep credentials and raw machine output in operator custody. |
| Next action | Journal the native libvirt lifecycle for both installer guests, define/use the project NAT network, and verify the trusted serial-console identity challenge plus enrolled-key SSH and authentication rejection. Then install the actual builder and prove nested KVM testing. Keep firmware/media handoff descriptor-bound on the same association/start connection. Real boots, builder installation, and nested testing remain pending; keep reports in private operator state. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
