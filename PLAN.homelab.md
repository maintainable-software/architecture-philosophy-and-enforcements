# NixOS homelab implementation plan

Build a reusable, locally operated delivery system on **`nixos-project-setup`**. A NixOS builder installs, upgrades, tests and recovers a separate target over the network. The same repository-owned commands must qualify, deploy, observe and roll back different workloads. Each workload supplies its Nix configuration and checks. It may have a web endpoint, background processes, persistent state, or none of those.

**Infrastructure comes first.** Prove the release and recovery workflow with test fixtures. Use a mock server, a file in place of a database, or a command with a controlled outcome wherever those provide the needed observation. Exercise real infrastructure operations when their behavior is the subject of the test. The [full local acceptance run](#full-local-acceptance-run) defines when the infrastructure stands.

**Local infrastructure acceptance passed on 2026-12-03.** Milestones M1–M6 and all seven acceptance cases have recorded passing evidence. After the corrected local fixture release was promoted, the builder and app cold-booted from their enrolled disks. Read-only checks verified their generations, persistent state and the serving release. The [current checkpoint](PROGRESS.homelab.md) identifies the tested revisions and evidence index. Preserve the enrolled guests and disks. Begin a future implementation session by checking the branch, working tree, operation record and actual lab state. The local lab plays the production role in rehearsals.

**Persistent GitLab deployment passed on 2026-12-03.** The workstation installed the GitLab HTTP fixture on its own test VM at `bd2e8fd0`. [GitLab job #516838](https://gitlab.interactive-pioneers.com/jgsalomon/test-project/-/jobs/516838) rehearsed the upgrade to `9917d03c` and confirmed disposable cleanup. The operator then promoted that exact commit to the same persistent disk. Independent pinned HTTPS returned 200 and the full new SHA. The [checkpoint](PROGRESS.homelab.md) records the release evidence. Use the [deployment runbook](#persistent-gitlab-http-deployment) for a subsequent release.

**All four persistent counter rehearsals passed on 2026-12-04.** The three enrolled targets demonstrated v2 migration, recovery from partial activation, refusal of an incompatible rollback and SQLite recovery after disk loss. An isolated v1 copy served both jobs from the original v2 counter and was parked. A subsequent live handover preserved a third job acknowledged on v2, then accepted and completed a fourth job on the new authoritative v1 disk. A separate historical restore served the single job present in the original snapshot while the enrolled endpoint served all four. [Scenario results](docs/homelab-scenarios.md#persistent-counter-rehearsals) · [V1 recovery and handover](#returning-the-original-counter-to-v1)

[Machine roles](#machines-network-and-state) · [Workload contract and test fixtures](#workload-contract-and-test-fixtures) · [Release policy](#release-policy) · [Implementation milestones](#implementation-milestones) · [Operator commands](#operator-commands) · [Full local acceptance run](#full-local-acceptance-run) · [Persistent counter rehearsals](#persistent-counter-rehearsals) · [Counter app](#counter-app)

## Starting conditions

The following observations were made on 2026-12-02. Recheck capacity and permissions when work begins.

| Item | Observed baseline | Implementation consequence |
|---|---|---|
| Repository | The branch started at `56f889a`, the same commit as `main`. The root is a single-package tooling template with ESLint architecture checks, their Node tests, and documentation and skill validation. The monorepo example contains a registry. | Preserve those checks and add infrastructure fixtures alongside the VM tests. |
| Workstation | x86-64 NixOS 26.11, AMD-V, 6 physical cores and 12 hardware threads. Nominal 32 GB RAM, about 30 GiB reported by Linux, roughly 17–19 GiB available during inspection, no swap. | Start with 4 vCPU and 8 GiB for the builder, 2 vCPU and 4 GiB for the application VM. Run heavy builds, nested VM tests, and recovery drills sequentially. |
| Virtualization | QEMU/KVM, libvirt and `virt-install` are available. The current account can access `/dev/kvm` and system libvirt. AMD nested virtualization is enabled on the host. The only defined network was an inactive `default`. System libvirt listed no storage pools. | Define a lab network and storage location. M1 subsequently verified a guest boot inside the builder’s Nix sandbox. |
| Storage | About 35 GiB free on the root filesystem, 106 GiB on the Nix filesystem, and 328 GiB on `/mnt/ssd`. The latter uses `ntfs3`. | Test actual guest disk access, permissions, sparse allocation and reboot persistence on the proposed volume. Keep VM images outside Git and the Nix store. Account for the builder’s store, backup disk and a temporary replacement disk. |
| External requirements | The operator has the workstation, Git, Nix and local virtualization access. Upstream packages, Nix substitutes and vulnerability advisories may need downloading. | All build execution, application state, test execution and deployment must work locally without a hosted pipeline, external application API, or rented server. |

These commands establish the starting state without changing the lab.

```sh
git branch --show-current
git status --short --branch
free -h
df -hT . /var/lib /nix/store /mnt/ssd
findmnt -T /mnt/ssd
ls -l /dev/kvm
cat /sys/module/kvm_amd/parameters/nested
virsh --readonly -c qemu:///system net-list --all
virsh --readonly -c qemu:///system pool-list --all
```

## Machines, network and state

| Owner | Responsibilities and state |
|---|---|
| **Workstation** | Owns the project-scoped libvirt network, domain definitions, virtual disks, bootstrap media, operator trust records and an independently accessible recovery kit. Starts the builder from zero. Sends an exact Git revision to the builder. |
| **Builder VM** (`builder.lab.test`) | Has its own Linux filesystem, Git checkout and Nix store. Builds and retains releases, runs disposable tests and drives deployments over verified SSH. A restricted SFTP account serves an encrypted Restic repository on a separate persistent volume for recovery drills. |
| **Application VM** (`app.lab.test`, target `lab`) | The existing hostname and target name identify the persistent deployment guest. It has its own bootloader, kernel, Nix store, identity and disk. Its selected workload configuration determines which services and ports exist. Give it no mounted checkout, host Nix store, shared folder or hypervisor control socket. |
| **GitLab test target** (`gitlab-http.test`) | The workstation controller deploys the private GitLab HTTP fixture here. The VM retains its disk across releases. The runner requests disposable qualification and the operator controls promotion. See [Persistent GitLab HTTP deployment](#persistent-gitlab-http-deployment). |
| **Counter targets** | The workstation selects `counter` for migration, rollback refusal and the authoritative v1 handover, `counter-partial` for the interrupted upgrade, and `counter-recovery` for SQLite disk replacement. Each has a separate `nixos-homelab-TARGET` domain in `qemu:///session`, disk, pinned SSH identity, private repository and release history. Each runs the counter on guest loopback port 8080 with a separate worker and SQLite database. |
| **V1 recovery rehearsal VM** | The workstation boots the original counter's retained v1 release on a fresh qcow2 overlay in a transient libvirt domain. The rehearsal ID identifies the allocation under the original counter's private state. Parking releases the VM's memory and preserves its disk and installer backing image. |
| **Disposable guests** | The builder starts small NixOS VMs for system tests. Workstation qualification uses temporary domains in the operator’s libvirt session and disks. Counter v2 qualification uses a fresh-install guest and a second guest for the upgrade. A separately identified blank disk exercises the enrolled lab’s remote installation and recovery. |

Use a named private NAT network with outbound access for the builder. Use stable MAC reservations and local DNS. A reasonable initial choice is `192.168.100.0/24` with the builder at `.10` and app at `.20`. Inspect LAN, VPN, and libvirt routes first and choose an unused subnet. Parameterize it in the lab inventory. Verify name resolution from the builder and from the workstation browser. A lab-specific resolver or two local host entries suffice for the workstation. There is no need to open a home router port.

Keep virtualization in the workstation’s lab scripts. The release commands take a named target, a release revision, a verified SSH endpoint, and the target's trust and credential references. Hardware and disk settings, hostnames, addressing and TLS policy belong in the host or target configuration. The application and deployment scripts must work across that boundary entirely over the network.

Use `~/.local/state/nixos-homelab/` by default for the operator’s private state, honoring `XDG_STATE_HOME` when set. Record domain/disk identities and SSH fingerprints there. Keep the volume path configurable. Suggested builder locations are `/var/lib/homelab/releases/` for release records and `/srv/homelab-backups/` for the separate backup mount. Verify that the expected volume is mounted before starting the SFTP backup endpoint so a missing disk cannot redirect backups into the builder’s root filesystem.

## Repository deliverables

These are implementation destinations. The command names below define the intended operator interface. All commands are to be built on this branch.

| Destination | What to implement |
|---|---|
| `flake.nix`, `flake.lock` | Pin a compatible Nixpkgs revision, disko, sops-nix and installer tooling. Expose the development shell, host configurations, installation artifacts, fixture outputs and VM checks for `x86_64-linux`. The shell and host diagnostics must work before lab secrets exist. |
| `infra/lab/`, `infra/targets/lab/` | Keep libvirt network, guest, disk and installer definitions in the first location. Keep the logical lab target, nonsecret addresses, public identities, and encrypted lab values in the second. Resolve private filesystem paths from local operator configuration. |
| `infra/hosts/`, `infra/modules/` | Compose the builder and application hosts. Separate disk/boot details from service configuration, SSH/firewall policy, secrets and backups. Give each module the configuration inputs it actually needs. The lab is the first concrete application target. |
| `infra/tests/` | Keep small fixture configurations, static responses, synthetic state files and controllable test commands alongside the NixOS tests. Reuse the fixtures across qualification, promotion, rollback and recovery. |
| `scripts/` and `justfile` | Put the operational behavior in Bash scripts and expose thin `just` recipes. Keep host VM management, first installation, routine deployment, verification, rollback, and data recovery independently callable. |
| Operational documentation | Record the tested commands, host prerequisites, trust boundaries, release history and recovery evidence. Keep nonsecret reports retrievable after temporary resources are destroyed. |

Keep the existing template tooling and package layout. Infrastructure acceptance uses fixtures under the test tree. Decisions about an application's source layout, language, packages and data model belong to a later application design.

## Workload contract and test fixtures

Use ordinary Nix outputs and executable checks. Start with two small fixture definitions and derive only the inputs they need. The trusted infrastructure owns target inventory, credentials, resource allocation, release policy and activation. A workload supplies its immutable Nix output, service configuration, a command for its complete test suite in a disposable environment, and a bounded read-only smoke check for the installed revision. It declares persistent paths, pre-activation steps and recovery requirements only when applicable. A missing required check fails qualification. A stateless configuration can declare that it has no data to migrate.

| What the test must establish | Smallest useful fixture and observation |
|---|---|
| Commit selection, test failure, cancellation and hook ordering | Use a local Git repository with real commits and tags. Substitute a script that passes, fails, waits on a signal or records its invocation. A mock migration can record the revision and fail on demand. Check the actual dispatcher's decision and operation order. |
| A revision can be served and observed | **HTTP fixture:** configure a stock server to return a static revision string. For the HTTPS test use the real proxy, certificate validation and firewall. A request from the builder must return the running revision. No custom API or browser UI is needed. |
| The same commands also deliver a headless workload | **Headless fixture:** a systemd oneshot writes its packaged revision to a runtime marker on startup. Its check reads the marker for this boot over the enrolled connection. Give it no HTTP listener or database. Only the fixture configuration and its checks change. |
| State survives activation, rollback and loss of disk | Stand in for a database with a file containing synthetic records on the guest data path. Compute its checksum independently. Exercise the real persistent disk, backup transport, encrypted repository, fresh-disk restore and reboot. Record the evidence as file recovery. The [counter rehearsals](#persistent-counter-rehearsals) cover SQLite migration, rollback compatibility and recovery. |

Reuse the M1–M2 evidence for unchanged mechanisms. Use fast fixture-driven tests for decision branches before allocating guests. Group the live observations into a small number of runs. A simulated SSH success cannot establish host identity, a successful cleanup callback cannot establish that a guest disappeared, and a saved snapshot ID alone cannot establish that the bytes can be restored.

## Release policy

The local acceptance run exercised the following policy in a fixture Git repository with its own `main`, review refs and release tags. The implementation checkout stays on `nixos-project-setup`.

| Event | Decision |
|---|---|
| A merge request opens or changes | Test its exact revision integrated with the current base in a temporary environment. Merge requires a passing result for that source/base pair. If either moves, invalidate the old result. A new MR revision cancels the old run, cleans up its environment and starts its own. Close or merge the MR and reclaim any remaining resources. |
| The latest commit on `main` contains `[skip ci]` | Skip that main run. The accepted production revision stays the baseline. Earlier commits remain in the interval evaluated on the next unskipped push. |
| An unskipped push reaches `main` | Run the complete repository and fixture suite for the tip regardless of changed paths or commit types. Keep results outside the guest. Destroy the temporary environment on success, failure and cancellation. A failing check or unconfirmed cleanup blocks promotion. |
| Main passes and cleanup is confirmed | Require semantic commit messages for new authored commits. Evaluate the full range from the currently accepted release to the tested tip. Any `feat`, `fix` or `refactor` header, including scoped forms, qualifies the batch. Create a single immutable release tag on the tested tip immediately before deployment. An ineligible batch finishes with its test result only. |
| The release activates | Run only the workload's production-safe smoke check against the live target. Record the observed serving revision and advance the accepted revision after smoke succeeds. A failed smoke retains the previous accepted release, alerts the operator and holds automatic promotion. |
| A production bug is reported | Under the target lock, the operator can manually activate the retained previous accepted release if compatible with current state. Verify recovery with the same smoke check. Reconcile the fix or revert on main before resuming automation so a queued run cannot reintroduce the defect. |

Validate the messages that enter main history, including the final subject when squashing. For a first install, record the start of governed history. For an existing target, establish its actual accepted revision. Fetch enough history to prove the range. Recheck the current tip, accepted baseline, build and qualification under the target lock before tagging. A changed baseline requires a fresh upgrade rehearsal. Use the same tag on a retry of the same candidate, refuse conflicting tags and keep tag events out of the promotion path. If activation has started, reconcile the observed target outcome before retrying or admitting a successor.

## Implementation milestones

### 1. Boot the builder and prove the workstation can run the lab

1. Establish the pinned development shell first. Supply `just`, Git, OpenSSH, libvirt/QEMU clients and the Nix-side tools needed for bootstrap. Include Bash, jq, GNU coreutils and util-linux for the operation journal. Add fixture, secrets and backup tools as their milestones introduce them. Record the tested versions through lockfiles. The workstation should need only its existing Nix, hardware virtualization and libvirt service to enter this environment.
2. Implement `just doctor`. Report the branch, Nix flake support, libvirt connection, network conflicts, KVM permissions, current memory and space on each relevant filesystem. Test the chosen image directory with a small disposable sparse qcow2 disk. Let libvirt’s actual QEMU process boot a guest there, write a marker, shut down and read it after reboot. Verify file locking, sparse growth and access restrictions for disks that will hold private keys. Report which checks were read-only and which used a disposable guest.
3. Allocate grow-on-demand disks. Start with about 80 GiB logical capacity for the builder and 32 GiB for the app. Give backups their own volume sized for the measured lab data. Track **actual** space consumed and leave room for a second release and a recovery disk. Use `/mnt/ssd` only if its filesystem and permissions pass the probe. If it fails, run the same probe in an adequately sized operator-selected Linux-native directory. Repartitioning the workstation is outside this work.
4. Implement `just enroll lab`. Generate lab-only operator and deployment SSH credentials, distinct builder and app SSH host keys, target age identities and a recovery recipient, plus a Restic password and restricted SFTP credentials. Use an operator-owned directory on a filesystem that enforces access modes. Keep private directories at `0700` and private files at `0600`. Store only public keys, recipients and SOPS ciphertext in the target configuration. Keep a recoverable copy of the necessary private material outside the guests and outside the backup it unlocks. On rerun, match existing public identities and preserve their keys. If public enrollment already exists and private material is missing, recover the matching kit before installing under that identity.
5. Implement `just lab-up` and `just lab-down`. Create or reuse only lab-owned network, disks and domains. Record their UUIDs and disk serials outside the checkout. Use virtio devices, consistent firmware and matching bootloader configuration. Expose AMD virtualization to the builder with host CPU passthrough. Bootstrap the builder from the workstation using an SSH-capable, key-only NixOS installer. Boot the app installer only for an explicitly prepared blank disk. On subsequent starts boot installed guests from their persistent disks.
6. On the builder, expose `/dev/kvm` to the Nix build sandbox with the appropriate Nix system feature and permissions. Run a small `testers.runNixOSTest` that boots a guest and executes an assertion. Demonstrate at least one actual local run, capturing the guest boot and test result. A reused Nix test result is useful on later runs. Diagnose CPU exposure, guest kernel modules, device permissions and sandbox configuration if the first run fails.

**Pass condition.** The installed builder and the app installer boot with the planned memory budget. The builder can boot a nested test VM. Bringing the lab down and up preserves a marker on the builder disk and leaves the designated app disk blank for installation. Keep the resource measurements and selected pool path for the runbook.

### 2. Install a blank application server and switch its NixOS generation

1. Define a disko layout for the lab **guest disk**, addressed by its stable virtual disk serial. Give the backup volume a different serial. The installer must check target hostname or enrolled identity, disk serial, expected size and blank state. Limit formatting to a positively identified new lab disk. An existing installation goes through `deploy`. An unexpected disk or existing ambiguous state stops installation before partitioning.
2. Build the installer with an authorized bootstrap **public** key. Enroll the installer’s SSH host fingerprint through the trusted local console. Pin the installed host’s public key separately. Pass its private host/age material through a restricted temporary installation channel, such as `nixos-anywhere --extra-files`, and clean it up. Private keys and plaintext secrets must stay out of derivations, the Nix store, command output and Git. Verify the installed host key on first reconnect.
3. Build the lab system and its disko installation script on the builder. Use `nixos-anywhere` from the builder against the installer over SSH. The `--store-paths <disko-script> <nixos-system>` interface installs prebuilt outputs. Test that a deliberately incorrect host key causes rejection **before** formatting or uploading secrets. If the pinned installer forces permissive SSH defaults, carry the disk/install phases over a loopback-only SSH port forward through the verified installer session, then reboot separately. Verify that file and Nix store transfers use that same authenticated path. Boot from the installed disk and verify the mount, default route, SSH identity and active system. Initial builder installation uses the equivalent operation from the workstation.
4. Implement an ordinary remote switch. Build the target system once, record the Nix toplevel store path, copy its closure to the target over SSH, register it as the bootable system generation, then activate it. A closure is the exact store output and its full dependency set. Use the pinned remote rebuild tooling or a small wrapper around Nix store transfer, system profile update and `switch-to-configuration switch`. Verify that `readlink -f /run/current-system` equals the recorded path after activation **and after reboot**.
5. Use a lab-specific deployment account with the authority needed for Nix import and system activation. The local default is to authorize that account as a trusted Nix user on the app VM and give it a root-owned activation command via sudo. Treat its key as an administrative credential and keep it separate from the ordinary build/test account. Retain the normal Nix signature policy for other accounts. Installed administrative SSH uses authorized keys and disables password and direct root login.
6. Perform the first end-to-end demonstration with two small OS configurations. Write a marker to persistent storage, deploy the second generation, reboot, and verify both the new system and the marker. For a later fixture fresh-install drill, retain this development disk offline and use a newly identified blank disk.

**Pass condition.** The workstation bootstraps the builder. The builder installs and updates the application VM through verified SSH. Routine deployment requires neither access to libvirt nor access to the workstation’s checkout. Repeating the same deployment preserves state.

### 3. Deploy and observe a fixture on the persistent target

1. Compose the enrolled host with the HTTP fixture. Build from a pinned, clean Git revision. Pass target-specific addresses, certificate policy and credential references from trusted inventory. Keep private keys and plaintext secrets outside derivations, logs and Git. Give fixture services distinct unprivileged identities and explicit writable paths.
2. Start the server behind lab-internal HTTPS, bind its private upstream to loopback and limit administrative SSH to the intended peers. Pin the TLS root through the already authenticated administrative channel. Use a harmless synthetic secret to test runtime access from an intended and an unrelated service user.
3. Deploy fixture release A using the real builder, SSH transfer, NixOS system profile and systemd activation. Record the system path and artifact on the builder. From a separate peer, query the advertised revision through verified TLS and check that the private upstream is unreachable. After a reboot, read the booted, running and profile paths and rerun the smoke check before any repair-capable command.

**Pass condition.** A named release serves its packaged revision over the intended route after reboot. The builder retains its exact artifact and the target retains its identity and disk. Route, certificate, service permissions and running revision have direct observations.

### 4. Qualify revisions in disposable environments

1. The dispatcher takes a project, revision, target and unique run ID. Allocate an isolated guest with its own disk, address, test identities and synthetic state. Record ownership before allocating resources. Give candidate code only its test environment and inputs. Keep the hypervisor, tag writer, deployment keys and backup store under trusted control. Queue runs to fit the measured memory and disk budget.
2. Run the existing repository checks and the fixture's entire suite against the candidate. Keep ESLint and the existing Node architecture tests, documentation validation, Python script tests, skill sync checks and operation-journal tests. Use Gitleaks for repository secrets and Trivy for supported dependencies. Retain the lab policy for detected secrets and fixable high/critical runtime findings, and record scanner coverage, advisory age and outcome. When a valid starting release exists, seed a disposable guest at that release, apply the candidate on the same disk, and observe the revision and a persistent marker after reboot. Use fresh-install evidence for the initial release.
3. Persist the report outside the allocation. Bind it to the candidate, review base when applicable, prior accepted release, target inputs, exact output paths and check definitions. Preserve the result of each attempt. A failed, unavailable, canceled or superseded check cannot produce passing evidence.
4. Use scripted pass/fail/wait results to exercise rejection and cancellation deterministically. On completion, interruption or review closure, remove resources by owner and run ID. Verify actual guest and disk removal. An expiry and independent reconciliation pass must reclaim resources after runner loss. A late retry of cleanup must preserve the successor's resources.

**Pass condition.** With A serving, make a candidate fail a required check in a real disposable guest. Confirm teardown and independently observe that A still serves on its original generation and disk. Interrupt a waiting run with a newer revision, recover cleanup after runner loss, and prove that only a current passing result can authorize the test merge.

### 5. Promote a qualified release and prove workload independence

1. Implement [the release policy](#release-policy) once for locally driven review and main events. Drive an actual push to the fixture repository through qualification and automatic promotion. Give release tags a separate event path so creating a tag cannot trigger another deployment. With a trusted local merge command or receive-side gate, attempt an update with stale or failed evidence and observe rejection. Keep the required checks and target selection outside the candidate's control.
2. Use a release manifest with the target, full revision, lockfile identities, tested workload output, production system closure, baseline and evidence location. Reuse the immutable tested workload output even when host-specific test and production closures differ. Keep the current, candidate and fallback artifacts rooted through the rollback window. Serialize promotion and rollback per target.
3. Exercise an older qualifying commit followed by a documentation-only tip. Only the tip gets tagged and deployed. Also run a batch containing only ineligible types, a skipped tip arriving during an older run, two green runs finishing out of order and a retry after tagging. The target must never receive a stale candidate. Retries converge on one tag and one activation.
4. On the persistent target, activate the recorded closure, then run a bounded, read-only smoke check. Distinguish the attempted, serving and last accepted revisions. If contact is lost or smoke fails after activation, retain both releases, observe actual state and hold promotion. Rehearse manual rollback for a failed smoke and for a bug reported after acceptance. Exercise a failed boot on a disposable rehearsal guest using its independent console or bootloader to recover the previous generation.
5. Onboard the headless fixture through the same qualify, deploy, smoke and rollback commands. Change only the workload definition and checks. The headless run has no web listener, browser test, database or worker dependency. The HTTP run requires only its own declared services. Both go through identical production policy and evidence checks.

**Pass condition.** Demonstrate rejection before cutover, promotion of an exact qualified tip, rollback to the previous compatible generation, and read-only recovery verification. Show a successful qualification, deployment and rollback for each fixture. The release controller and command interfaces are identical for both.

### 6. Prove backup, restore and state-safe rollback

1. Use the actual dedicated backup volume, restricted SFTP endpoint and encrypted Restic repository. Verify the mount and repository identities. Preserve private recovery material independently of either guest and the repository it unlocks. On a disposable target, use an append-only fixture file with known records in a declared persistent directory. Include required host state such as the fixture's TLS material when applicable.
2. Exercise an on-demand backup and a scheduled backup with catch-up. Check successful producer and backup exit statuses, manifest completeness, release, snapshot ID and independent fixture checksum. A partial backup, failed state-export hook, unreachable repository or missing volume must be visible and ineligible for recovery acceptance. Measure data age and time to resume service from an ordinary scheduled snapshot against the lab's stated recovery objectives.
3. Turn off the original guest, keep its disk detached and install a compatible release onto a verified blank replacement disk. Hold workload services, state-changing hooks and backup timers until restore succeeds. Fetch the snapshot through the recovery kit. Verify the fixture checksum, trust identity, smoke result and survival of a new synthetic marker after reboot. Rehearse an interrupted restore and safe retry. During this drill both the original and the replacement admit only synthetic writes, and only one uses the enrolled identity at a time. Stop the replacement before handing back to the original.
4. For compatible releases, write a marker while B is serving, return to A, and verify both that B's marker survives and that A can append a new record. For a mock incompatible change, use a script that records, delays or fails a state-format transition. Exercise gating, quiescing writers, pre-change backup, safe retry and refusal of an incompatible rollback. If newer writes exist, keep them authoritative until a compatible forward fix or verified reconciliation is available. Never silently restore a stale snapshot over acknowledged writes.

**Pass condition.** Prove real recovery onto an empty disk from a named snapshot and manual generation rollback against current state. Report which mock transitions were exercised, which bytes survived, the actual release and disk identities, and measured recovery times. Store the report outside the restored guest. The [counter scenarios](docs/homelab-scenarios.md#persistent-counter-rehearsals) track separate SQLite-specific evidence.

## Operator commands

Run these recipes from the workstation inside `nix develop`. Host operations use local libvirt. The enrolled app's OS build and deployment recipes dispatch to the builder. The GitLab project runner requests [disposable HTTP qualification](#disposable-qualification). A workstation operator can [deploy the qualified commit to the GitLab test target](#persistent-gitlab-http-deployment). The workstation also qualifies, promotes and observes releases on the [persistent counter targets](#promote-a-persistent-counter-release).

The current OS-only builder entrypoints are `just builder-release lab REV` and
`just test-infra REV`. Both use the enrolled operator credential and existing
permanent builder host pin; the receiver and check run as the ordinary `build`
account. `test-infra` transfers the public full Git commit automatically into
`/var/lib/homelab/releases/REV/repository`, verifies its lockfile and enrollment,
and runs the exact nested KVM check through the local Nix daemon. It prepares all
direct input outputs and source paths from that exact test derivation with normal
substitutes, including its stdenv, before disabling substitutions for the actual
test. The test output is excluded from preparation. An intact same-revision local
proof may be reused and is labelled as reuse; an existing output without that
proof uses `--rebuild`. Fresh evidence
includes the driver namespaces, QMP accelerator, guest assertion/boot ID and
current-run default `-L` logs, under `runs/RUN_ID` on the builder and the workstation
operation record. Preparation records the exact derivation JSON and retains its
input outputs through GC roots; it rechecks available memory and disk before the
test.
The M2 `test-infra REV` command checks one revision per run. The
[disposable qualification](#disposable-qualification) workflow rehearses
fixture upgrades from an accepted baseline.
These entrypoints do not provision or deploy the application guest.

The [workstation operation journal](scripts/homelab-operation.sh) is available before the recipes. Run `bash scripts/homelab-operation.sh status` to read the latest record. The journal lives in `nixos-homelab/operations/` under the operator's state directory. Each run keeps its own `RUN_ID/record.json`. All checkouts on this workstation use the same journal when run under the same operator account and state directory. An `unrecorded` result describes this directory alone. Check existing domains, disks and services before acting on a lab with missing records.

When implementing a command that changes persistent lab state, have its workstation entry point call `bash scripts/homelab-operation.sh run OPERATION INTENT COMMAND [ARG ...]` before the first change. Include the target and relevant release, disk or snapshot identity in the nonsecret intent. A composed command acquires the journal once around its stages, or invokes separately journaled stages in sequence. Pass the supplied `HOMELAB_OPERATION_ID` through to builder reports. After its live checks pass, the command writes the observed identities and evidence location to `$HOMELAB_OBSERVATION_FILE` and exits successfully. Its normal stdout remains available for values such as a backup snapshot ID. An accepted release needs a passing qualification for that candidate and baseline, confirmed cleanup and a successful workload-defined live smoke check.

After an interruption, inspect the run ID, intent and local lock. A held lock indicates local work may still be running. Check for remote jobs even after the local lock is free. Inspect the enrolled disk, the target's system profile and `/run/current-system`, or the Restic snapshot, as the operation requires. If the requested effect is already present, finish the outstanding checks and record `bash scripts/homelab-operation.sh reconcile RUN_ID verified OBSERVATION`. If work stopped partway, first establish a known stable state and record it with `incomplete` in place of `verified`. The next operation can then perform the remaining work. While the outcome is uncertain, keep the run open. Rehearse supervisor loss and recovery with `bash scripts/test-homelab-operation.sh`, which uses isolated temporary state.

The table describes the enrolled lab. The [counter runbook](#promote-a-persistent-counter-release) lists the commands implemented for `counter`, `counter-partial` and `counter-recovery`.

| Command contract | Behavior |
|---|---|
| `just doctor` · `just enroll lab` · `just lab-up` · `just lab-down` | Inspect prerequisites, enroll target identities, start or stop owned infrastructure and preserve persistent disks. |
| `just build TARGET REV` · `just check REV` · `just test-infra REV [FROM]` | Build pinned outputs, run repository checks and exercise disposable system tests. With FROM, rehearse an upgrade on the same guest disk. |
| `just prepare-blank lab` · `just provision lab REV` | Retain the original disk offline and explicitly identify a blank owned disk for a fresh-install or recovery drill. Install through the enrolled target identity. |
| `just qualify TARGET REV RUN_ID` · `just cleanup RUN_ID` | Allocate, run the full suite including the selected workload's checks, keep evidence outside the allocation and verify destruction. Retried cleanup acts only on that run. |
| `just deploy TARGET REV` · `just promote TARGET REV RUN_ID` | Deploy activates an exact system generation. Promote is the release-policy entry point that rechecks main, baseline and evidence, tags, deploys, runs smoke and records the outcome. CI-facing callers receive only the authority for their role. |
| `just release-status TARGET` · `just smoke TARGET EXPECTED_REV` | Read-only observations of recorded, serving and booted revisions and workload-specific readiness. Mismatch exits nonzero. Neither action can activate, restart or repair a target. |
| `just backup lab` · `just restore lab REV SNAPSHOT` · `just test-recovery lab REV SNAPSHOT` | Back up the enrolled file fixture to Restic. Restore its snapshot to a prepared blank disk. The full M6 drill also verifies handback. |
| `just counter-backup-timer enable` · `just backup-snapshots counter-recovery` · `just restore counter-recovery REV SNAPSHOT [--hold]` | Schedule and list verified SQLite backups on the workstation. Counter restore allocates its own blank disk and keeps the accepted replacement serving. [Disk-loss runbook](#recover-the-counter-from-a-scheduled-sqlite-backup) |
| `just rollback-previous TARGET [REASON]` | Check the retained release against the serving state under the target lock. A compatible lab rollback activates the retained generation and verifies smoke. Scenario 3 verified refusal when the original counter served schema 2 and its retained v1 required schema 1. |
| `just counter-v1-rehearse ID [--park]` | Starting from the two-job v2 baseline, recover both jobs on a separate v1 disk. Inspect the running copy, then use `--park` with the same ID to shut it down and retain the disk. [Required starting state and current enrollment](#returning-the-original-counter-to-v1) |

### Disposable qualification

The operator supplies `qualifications/baseline.json` in the private homelab
state directory with mode `0600`. Set `target` to `lab`, `revision` to the
accepted full Git SHA. Set `fixture` to the accepted output path and set
`evidence` and `evidence_sha256` to the observation file and its SHA-256.
Use a null revision for an initial release. When a baseline exists,
qualification first installs that fixture on the new disk, then boots the
candidate from the same disk. The dispatcher compares their disk serial,
root filesystem UUID and persistent marker. The pinned HTTPS endpoint must
serve the expected revision on each boot.

Run `just qualify lab REV RUN_ID` with a fresh run ID. Set
`HOMELAB_QUALIFICATION_REPOSITORY` to select an isolated local fixture
repository. The default is the implementation repository. The workstation
keeps `owner.json`, `report.json`, logs and teardown observations beneath
`qualifications/RUN_ID/`. Each run uses a transient `qemu:///session` domain,
a separate writable disk over an immutable runner image, and restricted QEMU
user-mode networking. The guest receives
test-only SSH, TLS and state. Short SSH reverse forwards provide access to
specific public package caches during the relevant commands. Scanners and
the evidence writer run on the workstation.

For a GitLab run, start the project runner from `../gitlab-runner-lab/` with
`nix run .#runner-vm -- --qualify`. Start a web pipeline on `main` with
`HOMELAB_QUALIFY=1` and play `qualify-http` after `runner-smoke` passes.
The GitLab project holds the fixture and CI configuration. The runner flake
and its VM helpers live in a separate workstation directory outside Git.
The [controller](scripts/homelab-gitlab-qualify.py) runs from the trusted
`project-setup` checkout. It fetches `main` from `jgsalomon/test-project`
over SSH and checks its tip against the requested SHA before and after
qualification.
The disposable guest uses 2 vCPUs and 3.5 GiB RAM. With the runner VM
already up, the controller requires 5.5 GiB of available host memory and
20 GiB free on the filesystem holding its state.

Before the GitLab test target has an accepted baseline, the job exercises
a fresh install of the candidate. Once the target has an accepted release,
the job installs that baseline, upgrades the same disposable disk to the
candidate and verifies the SHA over pinned HTTPS after each boot.
The private report and HTTPS responses are
under `${XDG_STATE_HOME:-$HOME/.local/state}/gitlab-runner-lab/qualification-controller/nixos-homelab/qualifications/gitlab-JOB_ID/`.
Success requires the HTTPS response body to equal the SHA plus a newline and
both `guest_absent` and `disk_absent` to be true in `teardown.json`. A GitLab
retry gets a new job ID. A duplicate request for the same ID rechecks the
saved evidence against the current inputs. If `main` advances, start a
pipeline for the new tip. After the run, use
`nix run .#runner-vm -- --stop` from the runner flake directory.

For a local review, use full ref names with
`just qualification-integrate SOURCE_REF BASE_REF`. Pass the returned
integration SHA to `just qualify lab REV RUN_ID --source-ref SOURCE_REF
--base-ref BASE_REF`. A changed review pair cancels its predecessor.
`just qualification-merge lab RUN_ID SOURCE_REF BASE_REF` verifies the current
pair and evidence, then updates the base through a Git ref transaction. The
test base branch must be outside any checkout. Use `release-merge` for the
registered fixture repository's main.

On review closure, run `just cleanup RUN_ID`. After runner loss,
`just qualification-reap` reclaims abandoned attempts after their lease
expires. For a GitLab job, run the reaper with `XDG_STATE_HOME` set to the
runner's `qualification-controller/` directory, as shown in the runner README.
The default lease is 120 seconds after the last heartbeat. Cleanup
checks the owned domain UUID, project, run ID and disk before removal. A
passing report requires observed absence of both the domain and the disk.

#### Workstation regression tests

To reproduce the workstation Python regression suite, enter `nix develop`
from this checkout and run the following commands. The pinned Python
environment includes the libvirt bindings and the documentation validator's
dependencies used in the qualification guest.

```sh
suite_python=$(nix build --no-link --print-out-paths --impure --expr '
  let pkgs = (builtins.getFlake (toString ./.)).inputs.nixpkgs.legacyPackages.x86_64-linux;
  in pkgs.python3.withPackages (p: [ p.libvirt-python p.markdown-it-py p.pyyaml ])')
PATH="$suite_python/bin:$PATH" python3 -m unittest discover -s scripts -p 'test_*.py'
```

### Persistent GitLab HTTP deployment

The workstation owns the `nixos-gitlab-http` domain on `qemu:///session`.
It boots from its own disk and exposes SSH and HTTPS through loopback port
forwards. Its SSH host key, pinned test certificate, disk identity and release
history live under the GitLab controller's private state directory. The
enrolled `app.lab.test` VM continues to use the ordinary homelab controller.

Run the following from the trusted `project-setup` checkout inside
`nix develop`. Supply the numeric ID of the passing `qualify-http` job and
the full SHA of its `main` pipeline. The CI job can request qualification.
The operator issues deployment separately.

```sh
controller_state="${XDG_STATE_HOME:-$HOME/.local/state}/gitlab-runner-lab/qualification-controller"
XDG_STATE_HOME="$controller_state" bash scripts/homelab-operation.sh status
just gitlab-deploy "$JOB_ID" "$SHA"
```

The first deployment verifies its fresh-install report and confirmed
disposable teardown. The controller builds the same immutable fixture for
the persistent VM, boots it, and checks its revision over pinned HTTPS.
The commit accepted on this first boot establishes the start of governed history.
The HTTP runtime definitions must match the controller's trusted copies.
The persistent smoke check requires HTTP 200 and the full SHA followed by
a newline. To read both independently, use the loopback port and the
one-year fixture certificate issued at enrollment.

```sh
target_dir="$controller_state/persistent-target"
port=$(jq -er .https_port "$target_dir/owner.json")
curl -q --noproxy '*' --proto '=https' --cacert "$target_dir/assets/fixture.crt" \
  --connect-to "gitlab-http.test:443:127.0.0.1:$port" --max-time 10 --silent --show-error \
  --write-out 'HTTP %{response_code}\n' https://gitlab-http.test/
```

For an update, the job must have rehearsed the upgrade from the target's
current accepted baseline. The controller rechecks `main`, the qualifying commit range,
the report and the retained build before activation. It records the
immutable `release/gitlab-http/<sha>` tag in its workstation mirror
(`source.git`). After the new boot passes smoke, the controller retains the
previous release and publishes the new accepted baseline.

The returned acceptance record links the release manifest, observed boot,
and HTTPS response. Read `nixos-homelab/releases/lab/state.json` and
`nixos-homelab/qualifications/gitlab-JOB_ID/report.json` under
`$controller_state` to compare accepted and tested revisions. For an
interrupted deployment, inspect the isolated journal, target domain, boot
and release record before reconciling the recorded operation. Keep its VM
disk, identity files, image root and release history together.

### Local fixture releases

Initialize a private bare fixture repository with a `main` ref that contains
the enrolled revision. Set the governed start to the commit immediately
before the first update subject to the commit message policy. In the
implementation checkout, register the current committed tooling and the CA
already verified for the enrolled HTTP baseline. Configure the fixture
checkout's local remote from the registration response.

```sh
just release-init lab "$BARE" "$START" "$LAB_CA" >"$REGISTRATION"
git -C "$FIXTURE" config remote.origin.receivepack "$(jq -er .receivepack "$REGISTRATION")"
git -C "$FIXTURE" push origin main
git -C "$FIXTURE" push origin HEAD:refs/heads/review/example
```

The receive hooks record the event ID in the push response. Find private event
and worker records under `releases/lab/events/EVENT_ID/` and qualification
reports under `qualifications/EVENT_ID/`. A failed or stale review is rejected
by `just release-merge lab EVENT_ID refs/heads/review/example`. Successful
review integration queues a separate main event. Push review-ref deletion to
close it. A tag push records an ignored event. Release tags are written by the
controller and retain their original revision on retries.

The controller retains acceptance, artifact and rollback records under
`releases/lab/` in operator state. The builder retains artifact and tooling
roots under `/home/operator/.homelab-release/` and activation observations
under `/var/lib/homelab/deploy/m5-activations/`. Use the live read-only
observations and the builder unit state to reconcile the workstation journal
after a loss of contact. The release controller holds an unresolved outcome.

```sh
just release-status lab
just smoke lab "$EXPECTED"
just promote lab "$REVISION" "$PASSING_RUN_ID"
just release-retry-unstarted lab "$REVISION" "$PASSING_RUN_ID"
just release-reconcile lab
just rollback-previous lab "Reason for recovery"
just release-resume lab "$CORRECTED_RUN_ID"
just promote lab "$CORRECTED_REVISION" "$CORRECTED_RUN_ID"
```

Resume requires a passing rehearsal for corrected main against the recovered
baseline. A retry of a held tagged candidate requires the original passing
report, the unchanged pinned pre-activation observation and builder evidence
that it never issued the switch. Reconcile an activation whose outcome was
unknown by observing the pending release's exact new boot and passing smoke.
The retained enrolled disk and marker identify the compatible stateless
fixtures. A tracked `infra/tests/homelab-fixture` selects `http` or
`headless` on a newline-terminated line. Historical HTTP revisions omit it.
Headless smoke reads the running unit's revision and boot ID over pinned SSH.
Promotion compares the candidate fixture's runtime definitions with the
registered trusted definitions before building the production system.
Run `just qualify lab REV RUN_ID --boot-recovery` to include the disposable
GRUB failure and recovery drill with an accepted baseline.

### OS-only app commands for milestone 2

These commands document the OS-only M2 demonstration. The checkpoint lists the
accepted revisions and evidence. Keep its A and B identities separate from later fixture releases.

```sh
just provision lab "$A" --check-trust
just provision lab "$A"
just deploy lab "$B"
just deploy lab "$B"
```

`--check-trust` runs the real incorrect installer-pin refusal on the builder
and reaches the same authenticated UNIX-forward identity/blank-disk gate as
installation. It then exits without receiving either app private identity or
starting disko. Its report records the operation, descriptor digest, exact
artifacts and unchanged live disk attachment. The public descriptor comes from
the workstation's trusted console. Installer trust and installed-host trust
remain separate.

Provision transfers exact public command/target commits and builds the app
system, guarded disko and credentialed runner on the builder as ordinary
`build`. The workstation independently evaluates the selected immutable runner
path. Only that Nix-store code runs as `deploy`; it verifies the public checkout
against its immutable source before reading the builder's SOPS deployment key.
It requests the app host/age files only after the authenticated readiness gate.
The two bounded files travel over pinned builder SSH into a supervised private
`/run` directory. Before disko, the builder waits for acknowledgement that the
workstation persisted the exact installation intent. One workstation journal
covers this first install and its owned disk-only libvirt handoff.

The fixed transient builder unit `homelab-os-app.service` serializes credentialed
operations, kills all children when the service ends, and removes its private
runtime directory even after the main process is killed. A disconnect can leave
remote work running until it finishes or reaches the bounded timeout. Inspect
that unit, `/var/lib/homelab/deploy/os/target.json` and the operation evidence
before reconciling the workstation journal. A consumed app install is never
formatted again. After the original journal is reconciled incomplete,
`just provision lab "$A" --recover-mounted` can prove the original quiescent
mounted system and consumed guard intent, then continue disk-only handoff. A
verified or already booted first installation resumes its remaining verification.

After initial provisioning, installed operator SSH can run the trusted native
command from `/var/lib/homelab/commands` with `just deploy lab "$B"`, or use
`just --justfile /var/lib/homelab/commands/justfile deploy lab "$B"` from any
directory. Deliver B first with `just builder-release lab "$B"`; the workstation
`just deploy` wrapper composes that delivery automatically. Native deployment
uses the builder's local public bundle, a fresh private Git configuration,
immutable runner, store and SOPS credential. It needs no workstation checkout,
agent, host mount or libvirt access. It scopes `--no-check-sigs` to the strict
`ssh-ng` copy to the app's Nix-trusted deploy account; global `require-sigs`
remains true. The root-owned activation helper checks the explicit system and
revision, and the runner verifies current/profile paths, rebooted generation,
fresh boot ID and the original disk/marker. An already-current repeat verifies
without recreating the marker. Incomplete deployment retains its explicit
candidate; a different candidate is refused until the outcome is reconciled.

Builder reports are under `/var/lib/homelab/deploy/os/operations/RUN_ID/` and
native operator build/source evidence is under `/home/operator/.homelab-os/`.
Workstation dispatch copies only bounded nonsecret results into its journal.
In the recorded OS-only run, generation A set `vm.swappiness` to 10 and B
changed it to 20. Both observations are preserved in the checkpoint. They establish
OS activation and persistence. Fixture qualification and recovery start at M3.

### Stateful fixture recovery

The M6 acceptance drill used the enrolled workstation inside `nix develop`
and a committed `lab-recovery` configuration. Its headless fixture kept
append-only records and their format in `/var/lib/homelab/state-fixture`.
The SSH and age identities came from enrollment. The M5 release controller
held promotion during the drill.

The first command block records the initial format-1 setup. At handback, the app
disk retained the format-2 records under the writer fence. The release
controller now owns the app. The [current checkpoint](PROGRESS.homelab.md)
identifies the handback run, verified snapshot and archived M6 release record. Cleanup run `run-fOZoC6MNaP` removed the offline M6 replacement disk after handback. The enrolled app disk still holds the fenced format-2 records.

```sh
just m6-builder lab "$REVISION"
just m6-volume lab attach
just m6-repository lab init
just m6-release lab "$FORMAT_1_REVISION"
just backup lab
just backup-snapshots lab
```

Use `m6-repository lab start` to validate an initialized volume and repository.
`backup` prints the full accepted payload snapshot ID. `backup-snapshots` reads
acceptance records through the independent workstation kit at
`nixos-homelab/recovery/m6-backup/` under the operator state directory. Keep that
directory together with the enrollment kit at `nixos-homelab/recovery/lab/`.
Both guest access and repository access depend on pinned enrollment. The backup
timer is daily and persistent. Its service and manual backup refuse held state.
Backup acceptance requires a successful full export and verified Restic readback.

```sh
just prepare-blank lab
just restore lab "$REVISION" "$SNAPSHOT"
just recovery-handback lab "$REVISION" "$SNAPSHOT"

just test-recovery lab "$REVISION" "$SCHEDULED_SNAPSHOT"
```

`restore` leaves the verified replacement serving. `test-recovery` also
exercises a staged interruption, retries it, reboots the replacement and hands
back to the original. The revision must match the accepted snapshot and the
original fixture release. After an unexpected interruption, inspect the journal,
`just recovery-status lab`, and the retained private evidence. Reconcile the
journal against the actual disk and guest before using
`just recovery-retry lab REV SNAPSHOT` with the original inputs. The preparation
step never formats the enrolled disk.

During the M6 drill, `just rollback-previous lab` checked the state format
against the recorded previous M6 generation. The transition to format 2
fenced appenders, verified a pre-change snapshot and kept the fence through
migration and read-only smoke. After a controlled hook failure, the operator
retried the same exact release with `just m6-release lab REV`. An attempted
rollback to format 1 was refused and the enrolled disk retained the
acknowledged records.

## Full local acceptance run

Use an isolated local release repository and an enrolled lab target playing production. Create retrievable fixture commits and give each run a unique ID. Label the known-good HTTP release **A**, the deliberately failing candidate **F** and the next passing tip **B**. Record the full SHAs, output paths and starting release. These labels are local to the fixture run. Run the drills on owned disks and preserve the original M2 disk offline for any blank-disk exercise.

| Step | Evidence required to pass |
|---|---|
| 1. Establish A | A real guest boots from its installed disk. The recorded closure agrees with its running, booted and profile paths. Read A's version through the trusted HTTPS name, and verify secret access, intended network exposure and rejection of an incorrect peer identity. Record a synthetic persistent marker. |
| 2. Reject F and supersede a review | With A serving, F's required fixture check exits nonzero. Its owned temporary environment disappears. A still answers and its generation, marker and tag history are intact. In a separate review, hold the old test open, advance the source, then verify cancellation and cleanup, including recovery from a lost runner. Only evidence for the latest source and base permits merge. |
| 3. Exercise release selection | Replay ineligible, multi-commit and skipped-main batches. Include a lockfile-only qualifying change and a qualifying commit followed by a documentation change. Check actual Git tags. Only the qualifying batch receives a tag and only its tested tip is tagged. A newer skipped tip invalidates any older waiting promotion. |
| 4. Promote B and exercise failure after cutover | Capture successful qualification and teardown before the tag and activation. Verify the exact tested output, the serving revision and successful production-safe smoke. Separately inject failed smoke after activation and an interrupted deployment. Record observed and accepted revisions, the hold on further promotions, and the result of a manual recovery or reconciled retry. |
| 5. Roll back and cold-boot | Append to the fixture file under B. Manually restore the compatible A generation and verify B's acknowledged marker through A. After correcting or reconciling the fixture history, deploy an eligible release again. Cycle the guests and observe their identities, booted generation, state checksum and smoke **before** any command that can redeploy or repair. |
| 6. Restore a missing disk | Restore an ordinary scheduled snapshot onto a separately identified empty disk using the independent recovery kit. Check trust, release and file checksum. Append a new synthetic marker, reboot and verify it persists. Record snapshot age at failure, recovery time, original-disk handback and measured peak resource use. |
| 7. Repeat with a headless workload | Switch fixture definitions and repeat qualification, promotion, read-only smoke and manual rollback. Confirm the headless guest reports the revision started on this boot. Record that the same controller, release policy and command interfaces handled both fixtures. |

Set `B` to the full accepted revision for this run. For a joint cold-boot check, first record both domain UUIDs, boot IDs, root disk and filesystem identities, booted/running/profile paths, the fixture state checksum and the accepted release. On an installed app, `lab-up` verifies the administrative SSH users against the installed generation’s SSH configuration. For source-scoped access, it also verifies the enrolled workstation and builder addresses and disabled forwarding. Run these commands from a clean, committed checkout inside `nix develop`.

```sh
just lab-down
just lab-status  # Confirm both enrolled domains are inactive at the same time.
just lab-up
just lab-status
just release-status lab
just smoke lab "$B"
```

After startup, compare both guests with the pre-shutdown observations. Each must have a new boot ID and retain its enrolled disks, filesystem identities, expected generation and state checksums. Record each observation and the tested revision in the checkpoint. Report discrepancies before attempting repair. Store sensitive material and raw logs in private operator state. The runbook should identify which failures used test doubles and which claims have live Git, guest, disk, network or backup evidence.

**Infrastructure acceptance gate.** Call the infrastructure ready when M3–M6 and every local acceptance case above have recorded passing evidence alongside the existing M1–M2 checkpoint. Stop at this boundary. Until then, implementation and acceptance focus on the infrastructure and its test doubles.

## After infrastructure acceptance

### Persistent counter rehearsals

The [scenario catalog](docs/homelab-scenarios.md#persistent-counter-rehearsals) defines the pass condition and evidence for each rehearsal.

| Scenario | Status and starting state |
|---|---|
| 1. Promote a qualified stateful release | **Proven.** The dedicated counter target accepted v2 on its original v1 disk. The [live v1 handover](#authoritative-v1-handover) later replaced that disk. Both releases, their private repository and the verified pre-migration snapshot remain available. |
| 2. Recover a partially activated release | **Proven.** On an independent disk, v1 remained accepted while v2 web served (2, 1) with its worker held. Reconciliation on the same boot completed job 2 once and accepted v2 at (2, 2). |
| 3. Refuse an incompatible rollback | **Proven.** On scenario 1’s v2 disk, the controller refused retained v1 before switching either service. The same boot, profile and both processes continued serving schema 2 with jobs 1 and 2 complete. A [follow-up rehearsal](#returning-the-original-counter-to-v1) recovered those jobs on a separate v1 disk. |
| 4. Recover SQLite after disk loss | **Proven.** An ordinary scheduled backup restored job 1 complete and job 2 pending on a verified blank disk. The worker finished job 2, and both jobs stayed complete after reboot. [Recovery evidence](docs/homelab-scenarios.md#4-recover-sqlite-after-disk-loss--proven) |

**Pass condition.** Each rehearsal must meet its catalog entry’s pass condition. Mark it **Proven** only after observing that outcome, and record the tested revision, run ID, and evidence location in the catalog. Update the [implementation checkpoint](PROGRESS.homelab.md) as each result is verified. This milestone is complete when all four entries have recorded passing evidence.

### Counter app

The [one-button counter app](counter-app/) exercises a browser action through a Python HTTP server, a SQLite database and a separate Python worker. Release v2 renames the job completion column from `done` to `completed`. Both releases have the same browser behavior, so the upgrade can test the database change against values saved by v1.

The page displays two counts from the database, **Accepted** and **Completed**, both initially zero. Showing both lets the user see when a click has been saved and when its background work has finished.

1. The **Increment** button sends only the intent to add one. The backend increments Accepted in the database, so two browsers clicking from the same displayed value each contribute one.
2. In the same transaction as the Accepted increment, the backend saves one pending job for that click. It acknowledges the request as soon as the transaction commits. A successful response therefore means the work is saved even if the worker is offline.
3. A separate worker takes the job. Its script waits five seconds, then issues an intent to increment Completed. The delay makes the pending work visible with a single click. Applying that increment and marking the job complete in one transaction keeps the count and job record in agreement.

#### Acceptance tests

Run these checks during disposable qualification. Pairs below are in the order (Accepted, Completed).

| Scenario | Evidence required to pass |
|---|---|
| One click reaches the worker | Starting at (0, 0), click once. The request returns (1, 0) while the job is pending. The page then shows (1, 1) without another click. Wait for that result with a bounded timeout to allow for scheduling after the five-second delay. Reload the page and verify (1, 1) again. |
| Two clicks while the worker is offline | Stop the worker and open two browser sessions at (0, 0). Click once in each concurrently. Both requests succeed and the page shows (2, 0). Start the worker and observe (2, 2). This checks that concurrent increments accumulate and that work accepted during downtime survives. |
| Upgrade with existing data | On v1, click once and wait for (1, 1). Deploy v2 on the same database, apply its real schema migration and verify the page still reads (1, 1). Click again and observe (2, 1), then (2, 2). The old counts survive the migration and both write paths work on the new schema. |

On a settled counter target, `just smoke "$target" "$accepted"` verifies both running service packages, the booted system and the database through the enrolled SSH connection. Its two HTTP reads and independent SQLite read leave the counters untouched. See the [release runbook](#promote-a-persistent-counter-release).

#### Run the counter

From the repository root, run `nix run .#counter -- serve` in one terminal and `nix run .#counter -- worker` in another. Open <http://127.0.0.1:8080/>. Both processes use `${XDG_STATE_HOME:-$HOME/.local/state}/homelab-counter/counter.sqlite3`. To use another database, set `COUNTER_DATABASE` to the same file for both processes. The server accepts `COUNTER_HOST` and `COUNTER_PORT`.

The browser acceptance check runs both immutable packages in a disposable build sandbox. The smoke command compares the serving package with its exact Nix store path.

```sh
nix build --no-link -L .#checks.x86_64-linux.counter
counter_release=$(nix build --no-link --print-out-paths .#counter-v2)
"$counter_release/bin/counter" smoke http://127.0.0.1:8080 "$counter_release"
```

For a NixOS host, import the flake's `nixosModules.counter` and set `services.homelab-counter.enable = true`. The [module](counter-app/module.nix) runs `counter-web.service` and `counter-worker.service` against `/var/lib/homelab-counter/counter.sqlite3`. To rehearse the upgrade, select `packages.x86_64-linux.counter-v1` for `services.homelab-counter.package`, save a click, then switch to `counter-v2` on the same host. The v1 package refuses to start against an already migrated database.

#### Promote a persistent counter release

**Inspect the enrolled targets in a fresh session.** Open `nix develop` on the operator workstation. Read the [checkpoint](PROGRESS.homelab.md#fresh-session), then compare the journal and all three target records with the running VMs.

```sh
lab_state="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab"
git status --short --branch
bash scripts/homelab-operation.sh status
virsh --readonly -c qemu:///session list --all
for enrolled in counter counter-partial counter-recovery; do
  just release-status "$enrolled" | jq --arg target "$enrolled" '{
    target: $target, status, phase: .pending.phase, hold,
    accepted: .accepted.artifact.revision, live: .live.revision,
    disk: .live.disk_serial, boot: .live.boot_id,
    counts: (.serving.observed.database.counts // .partial.database.counts)
  }'
done
```

At handoff, `counter` served retained v1 on replacement disk `counter-ffc226e72ab2` with four accepted and completed jobs. The independent `counter-partial` (v2) and `counter-recovery` (v1) targets each retained two completed jobs. A `worker-held` target exposes fresh web, worker and SQLite observations under `.partial` in release status. [Verified handoff](PROGRESS.homelab.md)

For a separate smoke check on a settled target, select its name and use the accepted full SHA. Its private `main` may already point to another candidate.

```sh
target=counter
counter_state="$lab_state/$target"
accepted=$(jq -er 'select(.pending == null and .hold == null) | .accepted.artifact.revision' \
  "$counter_state/releases/$target/state.json") && just smoke "$target" "$accepted"
```

Each name selects its own libvirt domain, ownership checks, source repository, qualification records and release history. All three use the same counter packages and `infra/targets/counter/schema` selector. The controller admits an initial v1 followed by an upgrade to v2. The original and partial-activation targets have finished that sequence. The disk-loss target used v1 throughout recovery. The preparation and promotion examples below describe a fresh allocation.

On a settled counter target, `just rollback-previous "$target" "Reason for recovery"` checks the retained release against the live SQLite schema. A v2-to-v1 refusal exits nonzero and writes `counter-rollback.json` in the verified operation directory. After the request, use `just release-status "$target"` and smoke the accepted SHA to check the boot, both packages and jobs. For recovery with the exact v1 release, see [Returning the original counter to v1](#returning-the-original-counter-to-v1). The [SQLite disk-loss runbook](#recover-the-counter-from-a-scheduled-sqlite-backup) uses the separate `counter-recovery` enrollment.

**Prepare a fresh source repository.** The example below creates a new `counter-partial` history from the current committed controller checkout. An existing target keeps its repository. Inspect the journal, state directory and `virsh --readonly -c qemu:///session list --all` before starting. Each VM uses pinned SSH, 2 vCPUs and 3584 MiB RAM. Its startup preflight requires at least 5632 MiB available RAM and 20 GiB free under the allocation directory. Qualification also needs Nix build inputs, npm packages and the Trivy advisory database.

The controller opens `$counter_state/source.git`, a private bare repository with full history and a direct `refs/heads/main`. Each release commit selects a packaged version with a newline-terminated `1` or `2` in `infra/targets/counter/schema`. Its Git objects for `counter-app/`, `flake.nix` and `flake.lock` must match the controller checkout’s committed `HEAD`. The first v1 commit needs a parent. The controller uses that parent as the start of the governed range for the [release policy](#release-policy). Scenario 1 used `6dfee62` as that parent. New release commits will have their own SHAs.

The following example prepares v1 and its v2 successor in a private working copy. Set the operator’s Git author identity first. Run it from a clean controller checkout. The exclusive directory creation stops the example if previous counter state exists.

```sh
target=counter-partial
counter_state="$lab_state/$target"
bash scripts/homelab-operation.sh run "$target-repository" \
  "Prepare fresh $target release history and publish private v1 main" \
  bash -euo pipefail -c '
    umask 077
    dir=$1
    mkdir -m 700 -- "$dir"
    work="$dir/rehearsal-work"
    git init --bare --initial-branch=main "$dir/source.git"
    git clone --no-local "$2" "$work"
    git -C "$work" remote remove origin
    git -C "$work" switch --detach "$(git -C "$2" rev-parse HEAD)"
    for path in counter-app flake.nix flake.lock; do
      test "$(git -C "$work" rev-parse "HEAD:$path")" = "$(git -C "$2" rev-parse "HEAD:$path")"
    done
    mkdir -p "$work/infra/targets/counter"
    for version in 1 2; do
      echo "$version" > "$work/infra/targets/counter/schema"
      git -C "$work" add infra/targets/counter/schema
      git -C "$work" commit -m "feat: select counter v$version for persistent rehearsal"
    done
    git -C "$work" push "$dir/source.git" HEAD^:refs/heads/main
    v1=$(git -C "$dir/source.git" rev-parse refs/heads/main)
    v2=$(git -C "$work" rev-parse HEAD)
    test "$v1" = "$(git -C "$work" rev-parse HEAD^)"
    echo "Private main is v1 $v1. The working copy retains v2 $v2." > "$HOMELAB_OBSERVATION_FILE"
  ' -- "$counter_state" "$(git rev-parse --show-toplevel)"
```

**Qualify and promote v1.** Each qualification ID identifies its own report. The workstation journal separately assigns a `run-…` ID to each mutating command. First promotion enrolls the persistent VM if needed, boots v1, seeds one job through HTTP and waits for completion before recording acceptance.

```sh
v1=$(git -C "$counter_state/source.git" rev-parse refs/heads/main)
v1_run="counter-v1-$(date -u +%Y%m%dT%H%M%SZ)"
just qualify "$target" "$v1" "$v1_run"
just promote "$target" "$v1" "$v1_run"
just smoke "$target" "$v1"
```

**Upgrade a single-job v1 fixture.** Set `target` to the fresh rehearsal's enrolled name and `counter_state` to `$lab_state/$target`. The current promotion procedure expects exactly one completed job. The authoritative four-job counter requires an upgrade rehearsal covering its populated database before any future promotion. In the example above, `rehearsal-work` retains v2 as its tip. Advance only the private repository from the accepted v1 SHA to its v2 child. Keep the workstation checkout on `nixos-project-setup`.

```sh
just release-status "$target" | jq -e '.status == "ready" and .accepted.artifact.schema == 1 and .serving.observed.database.jobs == [[1,1]]' || exit 1
v1=$(jq -er '.accepted.artifact | select(.schema == 1) | .revision' "$counter_state/releases/$target/state.json")
v2=$(git -C "$counter_state/rehearsal-work" rev-parse HEAD)
bash scripts/homelab-operation.sh run "$target-repository" "Advance $target main from $v1 to $v2" \
  bash -euo pipefail -c '
    exec 8<"$1/releases/$4/lock"
    flock -x 8
    test "$(git -C "$1/rehearsal-work" rev-parse "$3^")" = "$2"
    git -C "$1/rehearsal-work" push --force-with-lease="refs/heads/main:$2" "$1/source.git" "$3:refs/heads/main"
    test "$(git -C "$1/source.git" rev-parse refs/heads/main)" = "$3"
    echo "Verified counter main moved from $2 to $3" > "$HOMELAB_OBSERVATION_FILE"
  ' -- "$counter_state" "$v1" "$v2" "$target"
v2_run="counter-v2-$(date -u +%Y%m%dT%H%M%SZ)"
just qualify "$target" "$v2" "$v2_run"
just promote "$target" "$v2" "$v2_run"
# On counter-partial, inspect and reconcile the hold below. On counter, smoke v2 now.
```

**Observe and finish scenario 2.** On `counter-partial`, v2 promotion returns `held` after the web service has migrated SQLite and answered two read-only requests. The workstation journal records that observed hold as `verified`. V1 remains the accepted release. In Bash inside `nix develop`, inspect the live worker state, boot, job IDs and schema cookie, then compare them with the retained observations.

```sh
status=$(just release-status counter-partial)
jq '{status, phase: .pending.phase, accepted: .accepted.artifact.revision, live: .live.revision,
     disk: .live.disk_serial, boot: .live.boot_id, web: .partial.web, worker: .partial.worker,
     database: .partial.database, cookie: .partial.schema_cookie}' <<<"$status"
proof=$(jq -er 'select(.pending.phase == "worker-held") | .pending.partial.evidence' <<<"$status")
jq '{accepted, candidate: .candidate.revision, before: .seeded_v1.database,
     migrated: .observed.database, snapshot: .snapshot}' "$proof"
```

In the recorded hold, the v2 web package served (2, 1), the worker had PID 0, and the same two job IDs survived the migration. Once those checks agree, reconcile that candidate and smoke its full SHA.

```sh
v2=$(jq -er 'select(.pending.phase == "worker-held") | .pending.artifact.revision' <<<"$status") &&
  just release-reconcile counter-partial && just smoke counter-partial "$v2"
```

Qualification runs the repository suite in a disposable guest, executes the packaged Chromium suite in the Nix sandbox and records the scanner results. Both versions need a fresh install. V2 additionally upgrades a separate disk independently seeded with v1 and one completed job. For `counter-partial`, that disposable upgrade queues a second job while the worker is held, verifies the web-only v2 boot, then resumes the worker and checks both original job IDs. The report at `$counter_state/qualifications/QUALIFICATION_ID/report.json` must identify the exact tested outputs and confirm removal of each guest and disk. A changed baseline or changed controller inputs require a fresh qualification ID.

Promotion verifies the retained system and package NAR hashes and creates the immutable `release/TARGET/FULL_SHA` tag. Before the v2 migration, the controller sets the [writer fence](docs/DICTIONARY.md#writer-fence), stops both v1 services, and verifies that the external SQLite backup contains the original completed job. It verifies the original disk, the booted system and the package used by both running processes. It advances acceptance only after two HTTP reads agree with the SQLite counts and a separate query confirms the expected schema and job IDs. The original promotion’s journal directory holds `pre-migration.sqlite3`. The release history in `$counter_state/releases/$target/state.json` links to `operations/run-…/counter-acceptance.json`. Each acceptance records the qualification ID and report hash. The controller binds the bare repository to its path, device and inode. Preserve that repository, the retained outputs in `$counter_state/artifacts/`, the enrolled disk and SSH credentials in `$counter_state/persistent/`, and the private qualification, release and journal records.

**Recover an interrupted promotion.** Set `target` to the affected counter enrollment. Inspect the workstation journal and `just release-status "$target"`. If the journal shows `started` or `needs-reconciliation`, establish the live outcome and follow the [journal reconciliation procedure](#operator-commands) first. Journal reconciliation records what happened. Release reconciliation continues the recorded promotion. An interrupted disk replacement uses the [restore procedure](#recover-the-counter-from-a-scheduled-sqlite-backup).

For a disposable qualification, `just counter-cleanup "$qualification_id" "$target"` verifies teardown of that target’s recorded disposable allocations. Omitting the target selects `counter`. A successful qualification ID can be reused with matching inputs. After an incomplete or failed qualification, use a fresh ID. For a persistent promotion, read `.pending.phase` and `.hold.reason`. The state file is `$lab_state/$target/releases/$target/state.json`.

| Recorded promotion phase | What the next controller operation verifies or completes |
|---|---|
| `prepared` | Check the qualification, current tip and immutable tag, identify the persistent disk and transfer the qualified outputs. |
| `preparing-pending-job` | On `counter-partial`, hold the v1 worker and record the original completed ID and the second pending ID. A retry reads the saved jobs before deciding whether another HTTP request is needed. |
| `ready-for-snapshot` | Fence both v1 writers and verify the external schema-1 SQLite file against the expected rows. Retain the snapshot in the original promotion directory. |
| `ready-to-activate` · `activation-requested` | Check the original boot before issuing the switch. If the request was recorded but the guest is still on its original boot, only explicit release reconciliation can reissue it. It checks the disk, boot, profile, idle boot manager, main tip, tag and, for v2, the fenced data against the snapshot. If the candidate already booted, the controller checks it on the original disk. |
| `worker-held` | The first observation of web-only v2 persists the partial evidence and returns `held`, even if that observation occurred during reconciliation. Inspect it, then use `just release-reconcile counter-partial` to recheck the candidate, tag, snapshot, observed boot, job IDs and schema before releasing the worker. |
| `resuming-worker` | The controller recorded its intent to start the worker. After an interruption it can resume on the recorded boot whether job 2 is still pending or already complete. Final acceptance requires both qualified services, the same two IDs complete at (2, 2) and the original v2 schema cookie. |

During a pending promotion, replaying `just promote "$target" "$revision" "$qualification_id"` requires the recorded SHA and qualification ID. During `worker-held`, that replay returns `held` and leaves the worker stopped. If the guest reboots after `worker-held` is recorded, reconciliation refuses the changed boot ID. Compare the live identity and database with the retained evidence before deciding how to recover. After acceptance, replaying the same promotion at the current main tip runs read-only smoke and returns `already-accepted`. The acceptance file in the reconciliation run links to the hashed partial observation in the original promotion run. [Observed release, jobs and evidence](docs/homelab-scenarios.md#2-recover-a-partially-activated-release--proven)

#### Recover the counter from a scheduled SQLite backup

The [completed rehearsal](docs/homelab-scenarios.md#4-recover-sqlite-after-disk-loss--proven) left `counter-recovery` serving v1 with two completed jobs. To inspect that enrollment, run `just recovery-status counter-recovery` and `just release-status counter-recovery`.

The steps below start on a fresh enrollment. Use `target=counter-recovery` in the [private repository preparation and v1 promotion](#promote-a-persistent-counter-release), stopping after v1 smoke. First promotion seeds one completed job. The rehearsal requires the original VM to be reachable for its pre-outage checks and the workstation to retain its private state and qualified Nix outputs throughout.

```sh
lab_state="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab"
counter_state="$lab_state/counter-recovery"
kit="$lab_state/recovery/counter-recovery"
revision=$(jq -er '.accepted.artifact | select(.schema == 1) | .revision' \
  "$counter_state/releases/counter-recovery/state.json")
just counter-recovery-seed
just counter-backup-timer enable
systemctl --user list-timers homelab-counter-recovery-backup.timer
just backup-snapshots counter-recovery
```

The seed command holds the worker, submits the second click and records both IDs at (2,1). The minutely workstation timer takes an online SQLite backup over pinned SSH. Once a scheduled capture appears, select the latest snapshot matching the seed. Compare its disk serial and boot ID with the seed record before disabling the timer.

```sh
seed="$counter_state/drill-seed.json"
snapshot=$(just backup-snapshots counter-recovery | jq -er --slurpfile seed "$seed" '
  map(select(.revision == $seed[0].revision and .database == $seed[0].database)) | last.snapshot_id')
python3 scripts/homelab_counter_backup.py verify "$snapshot" | jq -e --slurpfile seed "$seed" '
  select(.disk.disk_serial == $seed[0].identity.disk_serial and .boot_id == $seed[0].boot_id)
  | {snapshot_id, captured_at, invocation, operation, database}'
```

Proceed when verification prints the expected snapshot. The manifest binds its ID to the payload checksum, accepted release, source identity and timer invocation. Restore also checks the backup's verified journal receipt. Disabling the schedule waits for an active capture, then stops the timer before unlinking it. Both timer and service must be inactive at restore.

```sh
just counter-backup-timer disable
just restore counter-recovery "$revision" "$snapshot" --hold
just recovery-status counter-recovery
```

Restore rechecks the accepted release, original disk and boot, then fences the source writers and verifies that the acknowledged rows still match the scheduled snapshot. It detaches the source, verifies zero data across the blank replacement and installs the qualified release. At `restored-fenced`, `recovery-status` shows the recorded phase alongside current libvirt mappings. Check that the original domain is absent and the replacement serial is attached. Inspect the replacement's pre-write readback before resuming.

```sh
drill="$counter_state/recoveries/$snapshot"
jq '{phase, replacement: .restored_identity.disk_serial, restored: .restored.database}' "$drill/progress.json"
cmp -- "$(jq -er '.restored.path' "$drill/progress.json")" "$kit/snapshots/$snapshot/counter.sqlite3"
```

The byte comparison uses the database read back from the replacement. For an independent live check at the hold, use its pinned SSH enrollment to verify both counter services are inactive with zero PIDs and zero start timestamps. Check SQLite integrity and the two job IDs and flags against the verified manifest. The [scenario evidence](docs/homelab-scenarios.md#4-recover-sqlite-after-disk-loss--proven) identifies the retained readbacks.

```sh
just restore counter-recovery "$revision" "$snapshot"
just release-status counter-recovery
just smoke counter-recovery "$revision"
```

The second restore starts both services, verifies that the pending job finishes and checks the same two IDs after reboot. It records snapshot age and time to usable service, then updates the accepted disk identity. During verification, keep the replacement enrolled and the source offline under `$drill/original/`. They share the root filesystem UUID, trusted SSH identity and forwarded ports. Cleanup later removed the completed drill’s offline source disk. Preserve `original-domain.xml` and `progress.json` in the drill directory, the snapshot payload and manifest, and `$kit/enrollment-<original-domain-UUID>/` with its private credentials, seed media and Nix GC root for the installer. The rehearsal leaves the timer disabled.

After an interruption, inspect the [operation journal](#operator-commands) and `just recovery-status counter-recovery`. Reconcile any unresolved journal entry against the live domain and disk. Retry with the same release and snapshot. Use `--hold` to stop at the fenced inspection. From `starting-services` or `reboot-requested`, resume without it. After acceptance, replaying the same restore verifies the saved report and runs read-only smoke. To repeat the entire rehearsal while preserving this enrollment, use an independent lab with a free `counter-recovery` domain name and a fresh private target directory.

#### Returning the original counter to v1

The retained v1 release (`5bacbe53`) requires schema 1. During scenario 3, the original disk held SQLite schema 2. Selecting an older NixOS generation alone cannot convert that database. The counter controller observed the incompatible formats and refused the switch. [Scenario 3 evidence](docs/homelab-scenarios.md#3-refuse-an-incompatible-rollback--proven)

**Separate-disk recovery passed on 2026-12-04.** V1 served both completed jobs at (2,2) while the original v2 disk remained authoritative. The operator parked the two-job rehearsal disk after verification and later deleted its overlay. The later [live handover](#authoritative-v1-handover) made a separate replacement disk authoritative. [Observed releases, disks and evidence](docs/homelab-scenarios.md#recover-both-completed-jobs-on-the-retained-v1-release--proven)

| Desired result | Procedure and status |
|---|---|
| **Inspect v1 with its historical data** | The [historical snapshot restore](#restore-the-historical-one-job-snapshot) reproduced the original pre-migration SQLite file on a separate disk. V1 served job 1 complete at (1,1). The enrolled v1 continued to serve all four completed jobs. |
| **Inspect an isolated v1 copy of the two acknowledged jobs** | The rehearsal below recovered both completed IDs on its own disk while v2 continued serving. |
| **Hand the enrolled endpoint back to v1 with current data** | The [live handover](#authoritative-v1-handover) transferred all three jobs present at the final v2 fence. V1 then accepted job 4, which survived reboot. |

**Repeat the two-job rehearsal in a separately prepared lab.** The commands below require an independently enrolled `counter` at accepted v2 with exactly jobs 1 and 2 complete, a retained v1 acceptance, its Nix outputs and a verified pre-migration snapshot. The current enrolled counter serves four jobs on v1. Its retired v2 disk held three completed jobs at cutover. Use a separate libvirt session or workstation and private operator state to recreate the two-job starting condition. Startup requires 5632 MiB available RAM and 20 GiB free under the allocation directory. The workstation journals the rehearsal and parking as separate operations.

```sh
bash scripts/homelab-operation.sh status
just release-status counter | jq '{status, revision: .live.revision, database: .serving.observed.database}'
id="lossless-$(date -u +%Y%m%dT%H%M%SZ)"
lab_state="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab"
drill="$lab_state/counter/v1-rehearsals/$id"
just counter-v1-rehearse "$id"
```

The controller verifies both release artifacts and briefly freezes the two v2 services while SQLite exports a consistent database. A guest systemd service thaws both at exit, including on timeout. The command verifies that the same processes resumed. On a private copy, it renames `jobs.completed` to `jobs.done` and sets `user_version` to 1 in one transaction. The schema must match the retained v1 snapshot and the rows and counts must match the v2 export.

The recovery VM boots retained v1 with both services fenced. The controller reads the restored file back over pinned SSH, checks its checksum, SQLite integrity and both job rows, then starts the v1 services. Inspect the resulting evidence while the copy is running. Look for the retained package in both services, IDs 1 and 2 complete under schema 1, and two HTTP reads at (2,2). The final source read must still show schema 2 and the same original boot and processes.

```sh
evidence=$(jq -er .evidence "$drill/verified.json")
jq '{v1: (.recovery.observed | {web, worker, database, smoke}), v2: .source_after.observed.database}' "$evidence"
```

For a fresh read of the running copy, query its guest-local HTTP endpoint through its own pinned SSH connection. The `revision` field should match the retained v1 package in the evidence above. Then park that rehearsal ID and inspect the shutdown receipt.

```sh
guest="$drill/v1-guest"
port=$(jq -er .ssh_port "$guest/owner.json")
ssh -F /dev/null -p "$port" -i "$guest/assets/operator" -o BatchMode=yes -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o "UserKnownHostsFile=$guest/assets/known_hosts" \
  root@127.0.0.1 'curl --noproxy "*" --fail --silent --show-error --max-time 5 http://127.0.0.1:8080/api/counts'
just counter-v1-rehearse "$id" --park
jq '{domain_absent, disk_retained, disk: .disk.disk_serial}' "$(jq -er .evidence "$drill/parked.json")"
```

While verifying a new run, keep its rehearsal directory and referenced journal files together. `source.json` identifies the v2 export and v1 schema reference, `payload.json` identifies the converted database, and `v1-fenced.json` points to the copy read back before the services started. Parking checks that the transient domain has disappeared and verifies the retained overlay at `v1-guest/assets/system.qcow2` and its `v1-guest/runner-image` backing image. Use a fresh ID for a new rehearsal after parking.

**After interruption**, inspect the journal for a running operation. Once the lock is free, run `just release-status counter` and compare the original boot, services and rows with the saved source observations. Check the rehearsal receipts and the live domain named in `v1-guest/owner.json` if allocated. [Reconcile an unresolved journal entry](#operator-commands) against those observations. For an incomplete operation, retry the same command with the same ID. The controller revalidates the original source and captured files before reusing a recovery allocation.

##### Authoritative v1 handover

Workstation operation `run-2iX5wodhqH` handed the enrolled `counter` endpoint from v2 to v1 on 2026-12-04. The operator submitted a third click to v2 after the isolated two-job rehearsal. Once it completed, the procedure masked and stopped both v2 services, confirmed zero running processes and a closed HTTP endpoint, and exported SQLite. It compared the export with the source rows again before detaching the disk. The schema conversion preserved all three completed IDs.

The replacement retained the enrolled SSH endpoint and key. Before starting either v1 service, the procedure read back the installed SQLite file and verified its checksum, schema and rows. The controller accepted v1 on disk `counter-ffc226e72ab2` once the two running packages, HTTP and SQLite agreed. A fourth click completed on v1. Both the endpoint and SQLite reported all four completed jobs after a new boot.

The following read-only checks compare the private handover receipt with the enrolled counter from the checkout inside `nix develop`.

```sh
lab_state="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab"
handover="$lab_state/reports/counter-authoritative-v1-01"
jq '{phase, started, finished, archived, acceptance, source: .source_fenced.database, restored: .v1_restored.database}' "$handover/progress.json"
just release-status counter | jq '{status, hold, accepted: .accepted.artifact.revision, disk: .live.disk_serial, jobs: .serving.observed.database.jobs}'
just smoke counter 5bacbe5386ec24f7e80bf22448fab12d7571ab94
```

The private `handover.py`, its `progress.json` and the referenced journal records document the cutover. The saved `original-domain.xml` names the former enrollment path, now occupied by the live v1 disk. The source disk under `$handover/original/` was deleted after verification. The enrolled v1 disk, its release records and the independent kit under `recovery/counter/` remain available.

##### Restore the historical one-job snapshot

On controller `8d68567`, workstation run `run-ucXtbFfXRm` restored `operations/run-zp8R129vQO/pre-migration.sqlite3` on isolated disk `counter-e04efa0b70fd`. The two v1 writers were fenced while the file read back from the guest matched the historical snapshot byte for byte. After startup, SQLite showed schema 1 with only job 1 complete. Two direct HTTP reads returned (1,1). The enrolled v1 endpoint served (4,4) on the same boot throughout. Independent results are in `reports/counter-handovers-independent-6O2hlAOk/historical.json` under operator state.

To repeat, use a fresh rehearsal ID inside `nix develop` on the workstation. The procedure requires the original v1 and v2 acceptance records in the counter's history, their verified journal receipts, the retained v1 Nix outputs and the original snapshot. The enrolled counter must be settled on that v1 release with its first two jobs complete. The before/after comparison expects a quiet endpoint while the separate guest runs. The guest preflight requires 5632 MiB available RAM and 20 GiB free under the allocation directory.

```sh
lab_state="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab"
driver="$lab_state/reports/counter-historical-20261204/restore.py"
id="history-$(date -u +%Y%m%dT%H%M%SZ)"
bash scripts/homelab-operation.sh status
just release-status counter | jq '{status, hold, revision: .accepted.artifact.revision, database: .serving.observed.database}'
bash scripts/homelab-operation.sh run counter-historical-restore \
  "Restore the one-job v1 snapshot on an isolated disk for $id" python3 -B "$driver" restore "$id"
drill="$lab_state/counter/v1-historical-rehearsals/$id"
jq '{disk, database, evidence}' "$drill/verified.json"
bash scripts/homelab-operation.sh run counter-historical-park \
  "Park the verified historical disk for $id" python3 -B "$driver" park "$id"
jq '{domain_absent: .park.domain_absent, disk_retained: .park.disk_retained, disk: .park.disk.disk_serial}' \
  "$(jq -er .evidence "$drill/parked.json")"
```

Run `run-fr6YV37beF` verified that parking `history-01` removed its transient domain and retained its overlay. Cleanup subsequently removed the overlay. To reproduce the historical state, use the retained private restore driver, original snapshot and a fresh rehearsal ID as shown above. The original receipts and cleanup inventory are indexed in the [checkpoint](PROGRESS.homelab.md).
