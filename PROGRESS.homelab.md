# Homelab implementation checkpoint

Use this checkpoint on `nixos-project-setup` with the [implementation plan](PLAN.homelab.md). Update the five entries in place. Git history retains earlier checkpoints.

| Field | Current checkpoint |
|---|---|
| Current step | **M4 started.** Qualify revisions in disposable environments. Enrolled target `lab` serves fixture A `72b3b890272b77b13faa99db4e797cf00281c646` at `https://app.lab.test/`. |
| Last verified result | The enrolled builder retained system `/nix/store/3snrz39aczhyysmzr2g02cdkbn9yijii-nixos-system-app-26.11.20261201.3fa8acb` and fixture `/nix/store/7jylsd06v6mhzyswirxg6j7zxcdfi01l-homelab-http-fixture` through the deployment runner GC root. In `run-NyI6w9tCnd`, the builder fetched the full SHA over verified HTTPS before and after the reboot, using the root retrieved through pinned administrative SSH. Read-only observations on boot `b221bb01-cceb-4fac-9873-b351d314d9d8` confirmed matching booted, running and profile paths, the same enrolled host and domain, disk serial `hap-f8edf1f1d1bc4b8b`, original filesystem UUIDs and persistent marker. The wrong TLS root, hostname, SSH host pin, unauthorized SSH source and account, and direct upstream connection were rejected. Both services ran under distinct unprivileged identities with private runtime paths. The upstream identity read the exact synthetic bytes and the proxy identity received permission denied. See `~/.local/state/nixos-homelab/reports/m3-fixture-a-ZTa9CDbx/INDEX.md` for direct observations, artifact hashes, and independent review. |
| Work in progress | Probe `m4-probe-boot-03` reached pinned SSH after correcting PCI placement and enabling ACPI. Attempt `m4-b-pass-01` was canceled and cleaned up after an SSH loopback forwarding error. Attempt `m4-b-pass-02` tested integrated candidate `890d7f95af56ef30596b6ed5728f114af0fb5d8a` with implementation `c489225`. Isolation, Gitleaks, npm, ESLint, Node, docs, Python, skill sync and operation-journal checks passed. Candidate system evaluation rejected the fixture FQDN as a short NixOS hostname. Teardown succeeded. Both reports are under `qualifications/RUN_ID/report.json` in private state. |
| Decisions and blockers | M1–M2 remain accepted by `~/.local/state/verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` (GO, 83/83 checks). Observe persistent A read-only. Workstation entry capacity was about 11 GiB available memory, with 34 GiB free on the operator state filesystem and 95 GiB on the Nix store filesystem. |
| Next action | Retry qualification with separate NixOS hostname and domain. The preliminary scan of the patched proxy found no fixable HIGH or CRITICAL runtime finding. Complete the rejection, review and reclamation drills once a candidate passes. |

For each update, distinguish implementation present, checks passed, and behavior verified on the live lab. Include partial edits, failed commands and observed effects when relevant. Link to evidence by run ID or location. Resume uncommitted edits in their original worktree. Before moving to another checkout, commit the intended changes and checkpoint together, marking outstanding checks as pending. Keep credentials and raw machine output outside Git.

## Fresh session

> Continue implementing PLAN.homelab.md on nixos-project-setup from PROGRESS.homelab.md. Reconcile the checkpoint with Git and the live lab, then carry out the next step and checkpoint the result.

After step 1.1 passes, use that prompt in a new session. It should be able to locate the shell verification and resume at step 1.2 from the branch alone, with access to the workstation for live checks.
