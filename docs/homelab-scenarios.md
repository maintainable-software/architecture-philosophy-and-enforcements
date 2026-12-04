---
type: Reference
title: Homelab Infrastructure Scenario Catalog
description: Preparation, pass conditions, and evidence for homelab infrastructure tests and persistent counter rehearsals.
tags:
  - homelab
  - infrastructure
  - acceptance
  - recovery
---

# Homelab Infrastructure Scenario Catalog

**All four persistent counter rehearsals passed.** The original VM promoted v2 and refused rollback to v1 after a second write. A separate VM recovered from partial activation. A third VM recovered SQLite from a scheduled backup after its source disk was detached. As of 2026-12-04, the [homelab](DICTIONARY.md#homelab) has also passed milestones M1–M6, all seven local acceptance cases, and a separate GitLab HTTP deployment. [Implementation checkpoint](../PROGRESS.homelab.md) · [Local acceptance criteria](../PLAN.homelab.md#full-local-acceptance-run)

**Proven** means the stated observation was recorded in the environment identified in the row or section. **Pending** means the stated pass condition still needs to be observed. When a pending scenario passes, update its status with the tested revision, run ID, and evidence location. Keep private reports in operator state.

## Persistent counter rehearsals

The [counter target](DICTIONARY.md#counter-target) supports [qualification](DICTIONARY.md#qualification), [promotion](DICTIONARY.md#promotion), read-only smoke, status, [reconciliation](DICTIONARY.md#reconciliation) and refusal of an incompatible rollback. Scenario 3 starts from the accepted v2 disk retained by scenario 1. Scenarios 2 and 4 need independently initialized counter disks. The enrolled [application server](DICTIONARY.md#application-server) and [GitLab test target](DICTIONARY.md#gitlab-test-target) each retain their own fixture. [Persistent counter runbook](../PLAN.homelab.md#promote-a-persistent-counter-release)

Use the packaged `counter-v1` and `counter-v2` and the `nixosModules.counter` module. Both services use `/var/lib/homelab-counter/counter.sqlite3`. V2 renames the job column `done` to `completed`. Counts below are **(Accepted, Completed)**. Accepted counts clicks saved with a durable job. Completed counts jobs the worker has finished. Seed data through the app and record expected counts and job IDs independently. Take live smoke observations read-only. The supplied HTTP smoke reads the web package and both counts. Verify the running worker package separately. [Counter setup and smoke command](../PLAN.homelab.md#run-the-counter)

### 1. Promote a qualified stateful release — Proven

- **What it proves.** The controller deploys the exact rehearsed package to both services and preserves the existing database through a real schema migration.
- **Prepare the app.** Install v1 on the dedicated VM. Click once and wait for `(1,1)`. Record the job ID, schema version, and v1 package. Seed the same known state independently in the disposable rehearsal.
- **Prepare the infrastructure.** Establish v1 as the [accepted baseline](DICTIONARY.md#accepted-baseline). Record the persistent disk identity. Qualify the exact v2 candidate against v1 on a disposable disk, verify cleanup, and promote the recorded build. At cutover, quiesce the web and worker writers and verify a readable pre-migration SQLite snapshot before allowing the schema change.
- **Pass when** the original disk serves v2, both running services use the qualified package, and the original completed job survives. Repeated read-only smoke reports v2 and `(1,1)`. The release record advances to v2 after these observations.

**Observed on 2026-12-04 with controller `d6baaff`.** The persistent VM kept disk `counter-cc10c539433e` throughout the rehearsal.

| Release | Disposable qualification | Persistent result |
|---|---|---|
| V1 `5bacbe5386ec24f7e80bf22448fab12d7571ab94` | `counter-v1-02` passed the fresh installation and required checks. | `run-yuoJR6fq43` established the accepted baseline with job 1 complete and counts `(1,1)`. |
| V2 `0773865c1562a002741a488a3e632942e9c519a6` | `counter-v2-01` passed a fresh installation and an upgrade from independently seeded v1. The controller removed both disposable VMs and disks. | `run-zp8R129vQO` applied the [writer fence](DICTIONARY.md#writer-fence) to v1, verified the external SQLite snapshot and booted the qualified system. Independent pinned SSH identified the v2 package in both running processes. SQLite returned job 1 complete under schema 2 and two HTTP reads returned `(1,1)`. |

Under the operator's `nixos-homelab/` state directory, `counter/qualifications/<run-id>/report.json` holds each qualification and `operations/<run-id>/counter-acceptance.json` holds each promotion. The saved `operations/run-zp8R129vQO/pre-migration.sqlite3` passed a separate integrity check and contained the same counts and job under schema 1. The independent evidence index is `reports/counter-promotion-YVs0NdJh/verification.json`. [State directory and operator commands](../PLAN.homelab.md#operator-commands)

### 2. Recover a partially activated release — Proven

- **What it proves.** A healthy web endpoint cannot cause the controller to accept an incomplete two-service deployment. After interruption the controller can determine which parts actually switched and finish safely.
- **Prepare the app.** Qualify and promote v1 on the independently initialized `counter-partial` disk. V1 promotion submits the first click and waits for completion. Leave both services running with that single completed job at `(1,1)`. The v2 promotion checks this baseline before it sets the [worker hold](DICTIONARY.md#worker-hold), submits the second click and records the pending job ID at `(2,1)`. Manually stopping the worker or submitting the second click early fails the baseline check.
- **Qualify and promote v2.** Qualification exercises the interrupted upgrade on a disposable disk. On the persistent disk, promotion takes the fenced v1 snapshot, boots v2 and records the [promotion hold](DICTIONARY.md#promotion-hold) when v2 web answers with its worker inactive. The promotion command exits successfully after recording this planned interruption. Its journal record is `verified` while the release status is `held` and v1 remains accepted.
- **Inspect and reconcile.** Run `just release-status counter-partial` at the hold. Check the accepted revision, candidate boot, web package, worker PID and job rows against the saved partial-activation evidence. Then run `just release-reconcile counter-partial` to start the worker on that same boot. [Counter release runbook](../PLAN.homelab.md#promote-a-persistent-counter-release)
- **Pass when** the controller holds the release with v1 still recorded as last accepted, despite a successful v2 HTTP response. Reconcile and resume the same candidate. Both services end on v2, the migration is applied once, the known pending job completes once, and the final counts are `(2,2)`.

**Observed on 2026-12-04 with controller `5409ad1` on disk `counter-e3ab6078e06f`.** V1 `69d7d4e4` passed `partial-v1-01` and was accepted in `run-2rKAMex6Ni`. V2 `390e57c1` passed `partial-v2-01`, including a fresh install and recovery of a second, pending job on a disposable v1 disk. The controller removed both disposable VMs and disks before promotion.

| Persistent observation | Accepted release | HTTP counts | SQLite and services |
|---|---|---|---|
| Before migration, promotion `run-z0ghFsM6b7` | v1 | (2, 1) | V1 web accepted job 2 while the worker was stopped. The verified schema-1 snapshot held job 1 complete and job 2 pending. |
| Partial activation, same promotion | v1 | (2, 1) | V2 web ran on the qualified package. The v2 worker was inactive with PID 0. SQLite had schema 2 and the same two job IDs and flags. |
| After reconciliation `run-e5z0ZwNLCT` | v2 | (2, 2) | Both processes ran the qualified package on the same v2 boot. Job 2 became complete. SQLite’s count of schema changes (`PRAGMA schema_version`) advanced from 2 to 3 during migration and stayed at 3 through recovery. |

Independent pinned SSH, HTTP, SQLite and libvirt readbacks are indexed in `reports/counter-partial-fuFtaMf1/verification.json` under the operator state directory. A second read after recovery found the same rows, counts and release history. The held promotion keeps `counter-partial-activation.json` and `pre-migration.sqlite3` in its journal directory. The reconciliation run keeps `counter-acceptance.json`. The original scenario 1 VM retained its v2 boot, disk, accepted release and (1, 1) throughout the before/after checks.

### 3. Refuse an incompatible rollback — Proven

- **What it proves.** The rollback command protects acknowledged writes when the retained binary cannot open the current schema.
- **Prepare the app.** Continue from scenario 1. Under v2, accept a second click and wait for `(2,2)`. Record both job IDs and the schema version.
- **Prepare the infrastructure.** Retain v1 as the previous release. Record the current boot and both service packages. Request rollback through the controller while the migrated v2 database is authoritative.
- **Request rollback.** Run `just rollback-previous counter "Rehearse v2 to v1 rollback"`. Under the target lock, the controller verifies the retained package and its schema selector, then reads both services and the live SQLite database. When the live schema is newer, the command exits nonzero and the operation journal records the verified refusal in `counter-rollback.json`.
- **Pass when** the controller refuses before switching either service. The same v2 boot and packages continue serving, schema version 2 and both completed jobs remain, and read-only smoke still returns `(2,2)`. A v1 process merely failing at startup would miss the controller guarantee.

**Observed on 2026-12-04 with controller `c57536a` on disk `counter-cc10c539433e`.** Under v2 `0773865c`, run `run-6n0vrI7hSx` submitted one increment, received HTTP 202 at `(2,1)`, and observed job 2 complete. Run `run-XostPUBOyY` then requested rollback to retained v1 `5bacbe53`. The command exited 1 and the journal recorded the verified refusal because the live database had schema 2 and v1 supported schema 1.

Independent reads before and after the request matched on the boot ID, system profile, running packages, PIDs and systemd invocation IDs for both services. SQLite passed its integrity check and reported jobs 1 and 2 complete. Read-only HTTP smoke returned `(2,2)`. The release history and pre-migration snapshot checksums also matched. The private evidence index is `reports/counter-rollback-oezWKNIX/verification.json`, with the controller decision in `operations/run-XostPUBOyY/counter-rollback.json`. To repeat the refusal on this disk, read the two completed jobs first and use them as the baseline.

**Could the exact v1 release serve again?** Yes, with a schema-1 database. The [verified pre-migration snapshot](#1-promote-a-qualified-stateful-release--proven) contains only job 1. Restoring it on a separate disk would recover v1’s historical `(1,1)`. Keeping job 2 requires recovering the later write as well. A reverse migration of a consistent v2 copy could preserve both completed job IDs at `(2,2)`. The live rehearsal verified refusal and continued v2 service. Both routes back to v1 await an end-to-end rehearsal. [Recovery options and verification criteria](../PLAN.homelab.md#returning-the-original-counter-to-v1)

### 4. Recover SQLite after disk loss — Proven

- **What it proves.** An ordinary scheduled backup can recover a consistent database, including accepted work that the worker had yet to finish, on a different disk.
- **Prepare the app.** Start this rehearsal with an empty database on its own counter disk and an accepted release. Complete one click, pause the worker, and accept a second. Record `(2,1)`, schema, job IDs, and completion flags. Let the normal backup schedule capture this state. Retain the snapshot ID and time and independently verify the backup.
- **Prepare the infrastructure.** Record the outage time. Take the original counter disk offline and detach it. Use the independent [recovery kit](DICTIONARY.md#recovery-kit) and a verified blank replacement disk. Install the matching release and hold web, worker, and backup timer while restoring.
- **Pass when** an independent SQLite integrity check succeeds and the restored rows match the recorded snapshot before either service writes. Start the services and observe the one pending job complete, reaching `(2,2)`. Reboot and confirm it stays complete. Record snapshot age at outage and time to usable service. The plan has no numeric recovery target.

**Observed on 2026-12-04 with v1 release `ea54cab4`.** Qualification `recovery-v1-01` passed and promotion `run-oyq4N4SylT` accepted v1 on source disk `counter-ddba7275915e`. Seed `run-Ux1fSzOVfi` left job 1 complete and job 2 pending. The workstation calendar timer triggered backup operation `run-oWsJsENA0P`, which captured both rows at 10:28:03 UTC in snapshot `0d333e4ff8b9d4b7172d7dd601a4fcf628f328045832be6c59d07c16b400717e`. Independent readback matched the systemd invocation, manifest, payload checksum and source rows. [SQLite backup and restore runbook](../PLAN.homelab.md#recover-the-counter-from-a-scheduled-sqlite-backup)

| Stage | Observation |
|---|---|
| Before either writer started | Restore `run-rY9YP4YC57` on controller `71b8ae6` verified zero data across the blank 16 GiB disk `counter-2cd703d592f1`, installed the qualified v1 release and restored the scheduled payload. Independent pinned SSH found both service start timestamps and PIDs at zero. SQLite passed integrity checking with the same two IDs and flags at (2,1). The source was detached. |
| Service resumed | In `run-6ddxJgmKWn` on `9219274`, the worker completed job 2. At 10:31:48 UTC, HTTP and SQLite agreed on (2,2). Snapshot age at outage was **71.5 seconds**. Time from outage to verified usable service was **153.6 seconds**, including the fenced inspection. |
| After reboot | The same replacement disk booted v1 again. Both original job IDs remained complete at (2,2) and the controller accepted the replacement disk. The operator retained the detached source and left the rehearsal timer disabled. |

Private evidence is indexed in `reports/counter-recovery-816d5294/verification.json`. The final recovery record is `operations/run-6ddxJgmKWn/counter-recovery.json`.

## Preparing the proven scenarios

For a repeat, use the workstation on `nixos-project-setup` in `nix develop`. Inspect the checkout, the [operation journal](DICTIONARY.md#operation-journal), and the actual target first. Historical recipes naming `lab` refer to the enrolled [application server](DICTIONARY.md#application-server). Recreate destructive setups using an independently identified blank allocation and preserve the enrolled disks. In particular, the original disk retains a parked M6 format-2 fixture and writer fence. [Operator commands](../PLAN.homelab.md#operator-commands) · [Current handback state](../PROGRESS.homelab.md)

Private report paths below use the workstation's default state root `~/.local/state/`, or `$XDG_STATE_HOME/` when set. Paths beginning with `reports/` are under `nixos-homelab/` in that root. The private `reports/local-acceptance-ayyWPukA/INDEX.md` maps the seven local acceptance cases to the underlying observations.

### Workstation, builder, and first installation

These scenarios use an installer, OS settings, and disk markers. No application is needed. The M1–M2 integrated verdict is `verify-final-m1-m2-1SDXfxNA/integrated-verdict.json` under the state root. [Builder setup](../PLAN.homelab.md#1-boot-the-builder-and-prove-the-workstation-can-run-the-lab) · [OS-only operator commands](../PLAN.homelab.md#os-only-app-commands-for-milestone-2)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Enter the development environment before enrollment | Proven | Start with the pinned checkout and an empty operator home. Enter `nix develop` before generating lab credentials. | The locked environment supplies the virtualization, transfer, installer, and journal tools needed to bootstrap the lab. |
| Workstation and storage preflight | Proven | Enter the pinned shell on the KVM/libvirt workstation. Check network and capacity with `just doctor`. Put a disposable sparse image on the proposed volume, write a guest marker, and cold-start it. Exercise locking and access from an unrelated UID. | The actual QEMU process can use the chosen storage. The marker survives, conflicting access is refused, and measured space allows the planned allocations. |
| Allocate persistent disks within workstation capacity | Proven | Allocate separate sparse builder, app, and backup disks of 80, 32, and 32 GiB. Record identities, actual allocated bytes, access modes, and headroom for a second release and a replacement disk. | The workstation can identify each allocation and protect it. The measured storage headroom accommodates the planned rehearsal. |
| Repeatable enrollment and recovery custody | Proven | Use a fresh lab [enrollment](DICTIONARY.md#enrollment) and an independent private kit. Initialize once, revalidate, recover matching identities from the kit, and compare public identities, permitted secret recipients, and file access modes. | Revalidation preserves identities. Private working copies and recovery material have restricted access. The checkout receives public identities and encrypted credentials. The verifier recorded the comparisons in `reports/step-1.4-c50b22b-verifier-5ollqdpd/verification.json`. |
| Bootstrap, lab lifecycle, and nested KVM | Proven | Allocate separate [lab-owned disks](DICTIONARY.md#lab-owned-disk), bootstrap the [builder](DICTIONARY.md#builder) with the key-only installer, and leave the app disk blank. Boot a test VM inside the builder’s Nix sandbox. Cycle the builder and installer together. | A real nested guest executes its assertion. The installed builder and its marker survive the cycle, and the designated app disk remains blank. |
| Wrong host pin and guarded blank-disk installation | Proven | Prepare a positively identified blank disk. Obtain the installer’s [host pin](DICTIONARY.md#host-pin) from the trusted console. Run the wrong-pin check and then verify the correct pin and disk through `just provision lab "$A" --check-trust` before first [provisioning](DICTIONARY.md#provisioning). | The observed wrong pin stops the attempt before private identities or formatting. Successful installation targets the verified disk once and verifies the separately enrolled permanent host key after boot. |
| Separate build and deployment authority | Proven | Build as the ordinary builder account. From the installed builder, transfer the exact closure using its enrolled deploy credential and activate through the root-owned helper. Inspect the target's SSH and Nix trust settings. | Native deployment operates without a workstation checkout or hypervisor access. Only the designated deploy account has the scoped import and activation authority. Normal signature checks and key-only administrative SSH remain enabled. |
| OS update, pre-switch failure, and retry | Proven | On OS-only A set `vm.swappiness=10` and save a marker. Deliver B with value 20 to the installed builder. Inspect the failed pre-switch run, reconcile it, deploy B using corrected command tooling, then request the same B again. | A and its marker survived the failed attempt. After [deployment](DICTIONARY.md#deployment) and reboot, B's running, booted and profile paths agree and the marker remains. The already-current repeat performs no copy, activation, or reboot. |
| Recover an interrupted operator command | Proven in isolated workstation state | Run `bash scripts/test-homelab-operation.sh` with its temporary state. Exercise a failed command, a successful exit with missing evidence, and a killed supervisor with a surviving child. Inspect and reconcile from a fresh process. | Intent is durable before execution. An incomplete result stays open, the child retains the operation lock, and the next process can reconcile without replaying the change. The final acceptance index includes the journal suite. |

### Persistent HTTP baseline and access

Use a static response containing the full [release revision](DICTIONARY.md#release-revision), a loopback upstream, an HTTPS proxy, separate service accounts, and a synthetic secret. The accepted HTTP baseline A was `72b3b890`. Private evidence for local acceptance case 1 is in `reports/m3-fixture-a-ZTa9CDbx/INDEX.md`. [Persistent fixture milestone](../PLAN.homelab.md#3-deploy-and-observe-a-fixture-on-the-persistent-target)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Reach the trusted service and enforce access boundaries | Proven | Retrieve the public CA over pinned administrative SSH. From the builder, request the expected SHA, then use an incorrect CA, name, or expected SHA and try the private upstream. Check secret access as the intended and unrelated service users. Exercise allowed and denied SSH sources, users, host pin, and forwarding. | The intended HTTPS route serves the exact revision. The negative checks reject the wrong peer or revision, hide the upstream, restrict SSH, and limit secret access to the intended identity. |
| Activate a retained release and identify it after reboot | Proven | Build and retain A on the builder, deploy to the enrolled disk, and record disk, marker, boot ID, and [OS generation](DICTIONARY.md#os-generation). Read pinned HTTPS before and after reboot. Inspect the journal and running system after the SSH disconnect. | A new boot serves the recorded release from the same disk and marker. Running, booted, and profile paths agree. [Reconciliation](DICTIONARY.md#reconciliation) confirms the already-current system without a second switch. |

### Disposable qualification and review

Keep A serving on the persistent target. Use an isolated bare Git repository, source and base refs, the observed A baseline, and a new run ID per attempt. Give each [disposable guest](DICTIONARY.md#disposable-guest) its own disk and test credentials. Private evidence for local case 2 is in `reports/m4-acceptance-Sbz0q46o/INDEX.md`. [Qualification runbook](../PLAN.homelab.md#disposable-qualification)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Isolated upgrade rehearsal and required checks | Proven | Integrate the review refs. Install A, seed a marker, and reboot the candidate on the same disposable disk. Run the required repository and fixture suite, Gitleaks and Trivy. Probe guest access to persistent SSH, libvirt and shared filesystems. | The final run `m4-b-pass-04` records 18 passing checks, scanner scope, exact inputs and outputs, a new boot with the same disk and marker, and independent teardown. Candidate code has only its test environment. |
| Reject a failing candidate before cutover | Proven | Make one candidate's required hook exit 41. Give another the wrong declared Nix input hash. Record A's serving revision, disk, marker and tags before running either. | Both qualifications fail and their guests and disks disappear. Failed evidence cannot authorize merge. A and its tag history remain intact. |
| Merge only the tested source/base pair | Proven | Start with matching passing evidence. Move the source or base separately, try failed evidence, then merge the current passing pair and try to replay it. | Only the current passing pair advances the real Git base. The gate rejects stale, failed, and already-consumed evidence. |
| Supersede or close a review without deleting another run | Proven | Hold the original review at a wait hook. Push a successor, retry cleanup for the old run, then close the successor. Compare actual domain UUIDs and disk identities. | Supersession removes the predecessor. Its late cleanup preserves the successor. Closing the review removes the successor’s resources. |
| Recover after runner loss | Proven | Stop the runner while its disposable guest is waiting. Observe its guest and disk, let its lease expire, and run independent cleanup. | The abandoned attempt is cancelled and both resources disappear even though the runner that allocated them is gone. |

### Release policy, cutover, and rollback

Register the isolated fixture repository with an accepted baseline, the trusted fixture definitions and CA, and the commit where governed history starts. Keep old and candidate outputs available. The private `reports/m5-acceptance-j7vSNgLX/INDEX.md` identifies the live and simulated checks for local cases 3, 4 and 7. [Release policy](../PLAN.homelab.md#release-policy) · [Local fixture commands](../PLAN.homelab.md#local-fixture-releases)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Select and tag an eligible tip | Proven | Push a nonsemantic commit, a tag alone, a docs-only range, a skipped tip, an eligible lockfile-only change, and an eligible change followed by a docs tip. Inspect real refs, events, and the serving release. | Invalid history is refused, tag-only events create no release, docs-only changes qualify without tagging, and the skipped tip leaves the baseline intact. An eligible range tags and promotes its tested tip exactly once. |
| Stale or conflicting promotions | Proven with real Git and a simulated target | Use on-disk reports and actual refs. Finish two green runs out of order, introduce a newer skipped tip, change the baseline, retry after tagging, and supply conflicting tags or incomplete teardown evidence. | Only current evidence can authorize a switch. Retries converge on one tag and activation. These ordering tests used a simulated activation target. |
| Protect trusted release inputs and refs | Proven with controller tests and real Git refs | Try the legacy merge route against registered main and the release-tag namespace. Present runtime definitions that differ from the trusted fixture. | Alternate Git paths cannot update protected refs. The controller checks that the runtime it would promote matches the one covered by qualification. |
| Retry before activation and reconcile after reboot | Proven | Stop a tagged HTTP cutover before the switch. Observe A's pinned boot and the builder record, then retry with the original report. Interrupt contact during reboot and observe B independently. | A proven unstarted switch can be retried under the existing tag. Once B is booted and passes smoke, the controller accepts it without another activation. |
| Recover an unbootable candidate | Proven on a disposable VM | Request a boot-recovery rehearsal using a one-time GRUB entry that panics. Observe the serial console and loss of SSH, then reset the rehearsal guest. | The previous accepted generation boots from the same disk with its marker and HTTPS revision intact. |
| Failed live smoke or interrupted switch | Proven | In one run inject a wrong expected revision after actual cutover. In another interrupt after activation and before reboot. Compare attempted, running, booted, and accepted revisions, replay promotion, then invoke manual rollback. | A failed smoke or ambiguous boot holds promotion. Reconciliation preserves the hold while evidence is incomplete. Rollback restores the retained generation and pinned smoke verifies it. |
| Bug reported after acceptance and corrected release | Proven | Report a bug in an accepted fixture, roll back, and try a queued uncorrected revision. Supply a fix or revert and rehearse it against the recovered baseline. | Recovery preserves the known-good release. Promotion resumes only after a corrected revision qualifies against what is actually serving. |
| Deploy and roll back a headless workload | Proven | Change the fixture selection from HTTP to a systemd oneshot that records its revision and boot ID. Qualify, promote, smoke, and roll back two headless releases using the same controller commands. | The same release path works without an HTTP listener. Read-only SSH verifies the selected revision on the current boot after promotion and rollback. |

### Backup, disk loss, and state compatibility

Use the append-only file fixture, two format-1 releases A and B, and a format-2 release C. Store known records and compare independently read bytes and checksums. Private evidence for local cases 5 and 6 is in `reports/m6-acceptance-xoVcKaRy/INDEX.md`. Use the historical fixture commands in their documented recovery context. [Stateful fixture runbook](../PLAN.homelab.md#stateful-fixture-recovery)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Backup destination and credential isolation | Proven | Mount the separate backup volume on the builder, initialize the encrypted Restic repository, and pin the host and repository identity in the independent kit. Test SFTP with the enrolled key, a shell request, and an unrelated key. | The intended client reaches the repository through restricted SFTP. Shell and unrelated-key access are denied. |
| On-demand, scheduled, and missed-schedule backup | Proven | Seed 38 known record bytes plus the format file. Back up manually, let a normal timer fire, and keep the app off across the next scheduled time before rebooting it. Read back each accepted snapshot independently. | Manual, ordinary calendar, and catch-up backups all reproduce the expected bytes and format. The daily persistent schedule is reinstated. |
| Reject an unusable backup | Proven | Record the accepted snapshot list. Separately omit a required file despite a successful export exit, fail the export hook, make the repository unreachable, and remove the backup volume. | None adds an accepted snapshot. With the volume absent, the listener stays inactive and no backup data lands on the builder’s root disk. |
| Blank-disk restore, interrupted retry, and handback | Proven | Use an ordinary scheduled snapshot. Add a newer marker to the original, power it off and detach it. Restore to a positively identified blank disk, interrupt staging with workload and timer held, then retry. Append on the replacement, reboot it, stop it, and return the original disk. | The replacement matches snapshot bytes and trust identity. The new append survives reboot and the original retains its newer marker at handback. Observed snapshot age was 292.6 s and time to usable service was 101.4 s. |
| Compatible generation rollback preserves later writes | Proven | Append a record under B, switch back to compatible A on the same disk, and append another record under A. | A reads the write acknowledged by B and can add a new record. Independent comparison verifies both. |
| Fence writers and retry a failed format migration | Proven with a controlled file-format hook | Seed format 1, fence writers, and verify a pre-change snapshot. Fail the hook, then delay the retry while attempting a new append. | Failure leaves the original bytes intact. The fence rejects the concurrent append. The exact retry reuses the verified snapshot and completes the transition. |
| Refuse rollback across incompatible formats | Proven with the file fixture | After the format-2 switch, append a new record, record the boot and checksum, and request rollback to format-1 A. | The controller refuses the rollback. The same boot, format, and all 128 acknowledged record bytes remain. |
| Restart the whole enrolled lab after handback | Proven | Park the M6 writer, verify its final backup, hand back the original disk, and promote the corrected local fixture. Record both guests’ generations, disks, boot IDs, and marker checksums. Stop them together, verify both are off, then start them and observe before any repair. | Both guests get new boot IDs while retaining enrolled disks, filesystem identities, expected generations and state. The accepted headless revision serves on the new boot. The comparisons are in `reports/local-acceptance-ayyWPukA/INDEX.md`. |

### GitLab runner and persistent HTTP target

Use the separate GitLab fixture project, its runner VM from `../gitlab-runner-lab/`, and the workstation controller's private state under `gitlab-runner-lab/qualification-controller/`. The runner requests qualification and the operator issues deployment separately. [Disposable GitLab qualification](../PLAN.homelab.md#disposable-qualification) · [Persistent GitLab deployment](../PLAN.homelab.md#persistent-gitlab-http-deployment)

| Scenario | Status | Prepare the workload and infrastructure | What the observation proves |
|---|---|---|---|
| Runner executes the intended project revision | Proven | Seed the fixture project on main, start its registered runner VM, and run the smoke job. Compare the observed runner hostname and full checkout SHA with the pipeline. | Job `516804` ran on the expected project runner at the selected revision. |
| Qualify and install the first GitLab release | Proven | Start the runner with `--qualify`, use a main web pipeline with `HOMELAB_QUALIFY=1`, and play `qualify-http` after runner smoke. Begin with an empty GitLab baseline. Give the operator the passing job ID and full SHA for first deployment on the GitLab target. | Job `516826` served `bd2e8fd0` over pinned HTTPS and removed its disposable guest and disk before success. The separate operator deployment established that revision as the persistent baseline. |
| Promote an eligible GitLab update on the same disk | Proven | Start with the accepted GitLab baseline. Qualify an eligible main change against it, then use `just gitlab-deploy "$JOB_ID" "$SHA"`. Independently request the running revision with the pinned certificate. | Job `516838` rehearsed the upgrade. The persistent VM booted the exact candidate `9917d03c` on its prior disk and returned HTTP 200 with the full SHA. The enrolled local fixture kept its own release. The GitLab controller recorded `persistent-acceptance-w6nz5oNJ/verification.json`. |

### Existing counter checks used to prepare the rehearsals

These checks establish what the counter can show about infrastructure. Their passing results apply to the stated sandbox, disposable VM, or workstation. Private evidence for counter tree `b09edbd6` is in `reports/counter-app-y7ApI2h8/`. The packaged browser suite runs with `nix build --no-link -L .#checks.x86_64-linux.counter`. [Counter acceptance procedure](../PLAN.homelab.md#acceptance-tests)

| Scenario | Status | Prepare the example app and environment | What was observed |
|---|---|---|---|
| A click distinguishes accepted from completed work | Proven in Chromium | Use an empty disposable v1 database with web and worker running. Click once, observe the delayed completion, then reload. | The response shows `(1,0)` and the page later shows `(1,1)` across reload. This supplies a known completed job. |
| Pending work while the worker is down | Proven in Chromium | Use fresh v2 state and two browsers. Stop the worker, click concurrently in both sessions, then start it. | Both acknowledgments survive. The counts progress from `(2,0)` to `(2,2)`. This supplies a way to seed pending jobs. |
| Migrate populated SQLite and identify the serving package | Proven in Chromium and a disposable NixOS VM | Complete one click on v1, switch to both v2 services on the same database, and click again. Exercise read-only smoke with the correct and stale expected web packages in the browser suite. | V2 retains `(1,1)` and reaches `(2,2)` after the next click. Smoke rejects the wrong revision. The VM independently verified the systemd service upgrade. |
| Resume interrupted work after migration | Proven with disposable app processes | With two jobs pending on v1, interrupt the worker during its delay. Upgrade the same database and let the v2 worker run. | The migrated database has the v2 job column and reaches `(2,2)`. This supplies a known pending-job case for the controller interruption rehearsal. |
| Read-only workstation demo smoke | Proven on loopback | Run the packaged v2 web and worker as user services against fresh local state. Read the counts through the packaged smoke command. | The demo reported the exact v2 web package and `(0,0)`. The dedicated VM’s stateful promotion has separate evidence in scenario 1. |
