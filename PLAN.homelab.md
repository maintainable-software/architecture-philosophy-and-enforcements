# NixOS homelab implementation plan

Build a reusable, locally operated delivery system for a TypeScript application on **`nixos-project-setup`**. Start on one workstation. Use a NixOS builder to install, upgrade, test, and recover a separate NixOS application server. Treat that server as a remote machine from its first installation. The entire local release workflow must run through repository-owned commands.

**The first milestone worth demonstrating** is an installation onto a blank virtual disk, followed by a second deployment over SSH and a reboot into the expected system. **The completion milestone** adds a real browser-to-worker flow, a stateful upgrade between two releases, a rejected candidate, and recovery onto an empty replacement disk.

All implementation milestones below were pending at the planning baseline. The [current checkpoint](PROGRESS.homelab.md) records the verified result, any unfinished work, and the next step. Begin a new implementation session by checking the branch, working tree, operation record and actual lab state. Resume from the first step lacking passing evidence. Keep changes to this repository on `nixos-project-setup` and preserve unrelated work. Cloud deployment, public DNS and certificates, provider firewalls, and self-hosted GitLab belong to later milestones. Local acceptance proves operation on this workstation. It leaves cloud replaceability open.

[Machine roles](#machines-network-and-state) · [Implementation milestones](#implementation-milestones) · [Operator commands](#operator-commands) · [Full acceptance run](#full-local-acceptance-run)

## Starting conditions

The following observations were made on 2026-12-02. Recheck capacity and permissions when work begins.

| Item | Observed baseline | Implementation consequence |
|---|---|---|
| Repository | The branch started at `56f889a`, the same commit as `main`. The root is a single-package tooling template with ESLint architecture checks, their Node tests, and documentation and skill validation. The monorepo example contains a registry. | Add a runnable workload, pinned dependencies, VM definitions, operational commands, and tests. Preserve the existing checks. |
| Workstation | x86-64 NixOS 26.11, AMD-V, 6 physical cores and 12 hardware threads. Nominal 32 GB RAM, about 30 GiB reported by Linux, roughly 17–19 GiB available during inspection, no swap. | Start with 4 vCPU and 8 GiB for the builder, 2 vCPU and 4 GiB for the application VM. Run heavy builds, nested VM tests, and recovery drills sequentially. |
| Virtualization | QEMU/KVM, libvirt and `virt-install` are available. The current account can access `/dev/kvm` and system libvirt. AMD nested virtualization is enabled on the host. The only defined network was an inactive `default`. System libvirt listed no storage pools. | Define a lab network and storage location. A sandboxed VM test running *inside the builder* is the outstanding KVM proof. |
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
| **Builder VM** (`builder.lab.test`) | Has its own Linux filesystem, Git checkout and Nix store. Builds and retains releases, runs short-lived NixOS VM tests and Playwright, and drives deployments over SSH. A restricted SFTP account serves an encrypted Restic repository on a dedicated persistent virtual disk. Keep that disk outside either guest’s root-disk lifecycle. |
| **Application VM** (`app.lab.test`, target `lab`) | Has its own bootloader, kernel, system generation, Nix store, host identity and persistent disk. Runs Caddy, the web/API service, the worker and PostgreSQL. The browser uses HTTPS, deployments use verified SSH, and backups leave over SFTP. Give this VM no mounted checkout, host Nix store, shared folder, or hypervisor control socket. |
| **Disposable guests** | The builder starts small NixOS VMs for fast system tests. A separate blank disk on a real libvirt guest exercises remote installation and recovery. The persistent lab retains its data between ordinary releases. |

Use a named private NAT network with outbound access for the builder. Use stable MAC reservations and local DNS. A reasonable initial choice is `192.168.100.0/24` with the builder at `.10` and app at `.20`. Inspect LAN, VPN, and libvirt routes first and choose an unused subnet. Parameterize it in the lab inventory. Verify name resolution from the builder and from the workstation browser. A lab-specific resolver or two local host entries suffice for the workstation. There is no need to open a home router port.

Keep virtualization in the workstation’s lab scripts. The release commands take a named target, a release revision, a verified SSH endpoint, and the target's trust and credential references. Hardware and disk settings, hostnames, addressing and TLS policy belong in the host or target configuration. The application and deployment scripts must work across that boundary entirely over the network.

Use `~/.local/state/nixos-homelab/` by default for the operator’s private state, honoring `XDG_STATE_HOME` when set. Record domain/disk identities and SSH fingerprints there. Keep the volume path configurable. Suggested builder locations are `/var/lib/homelab/releases/` for release records and `/srv/homelab-backups/` for the separate backup mount. Verify that the expected volume is mounted before starting the SFTP backup endpoint so a missing disk cannot redirect backups into the builder’s root filesystem.

## Repository deliverables

These are implementation destinations. The command names below define the intended operator interface. All commands are to be built on this branch.

| Destination | What to implement |
|---|---|
| `flake.nix`, `flake.lock` | Pin a compatible Nixpkgs revision, disko, sops-nix and installer tooling. Expose a development shell, the builder and lab NixOS configurations, installation artifacts, application packages, and VM checks for `x86_64-linux`. The shell and host diagnostics must work before lab secrets exist. |
| `infra/lab/`, `infra/targets/lab/` | Keep libvirt network, guest, disk and installer definitions in the first location. Keep the logical lab target, nonsecret addresses, public identities, and encrypted lab values in the second. Resolve private filesystem paths from local operator configuration. |
| `infra/hosts/`, `infra/modules/` | Compose the builder and application hosts. Separate disk/boot details from service configuration, SSH/firewall policy, secrets and backups. Give each module the configuration inputs it actually needs. The lab is the first concrete application target. |
| `apps/web/`, `apps/worker/`, `pnpm-workspace.yaml`, `pnpm-lock.yaml` | Build a minimal TypeScript reference workload. The web workspace serves the compiled browser UI and HTTP API. The worker runs independently. This gives three logical application roles and two systemd services. |
| `infra/tests/` and browser tests owned by the reference workload | Test NixOS modules in disposable guests. Exercise the installed application, upgrade and recovery through their real network interfaces. Keep scenario setup, action and expected result visible in each test. |
| `scripts/` and `justfile` | Put the operational behavior in Bash scripts and expose thin `just` recipes. Keep host VM management, first installation, routine deployment, verification, rollback, and data recovery independently callable. |
| Architecture registry and operational documentation | When the workload lands, declare the actual pnpm workspaces, source roots, composition files and dependency permissions in `boundaries.config.mjs`. Keep ESLint enforcement and the architecture docs aligned. Add a short operator runbook with the commands and facts verified during implementation. |

Keep the template tooling tests working while introducing the real workspace layout. At that point switch the registry to `monorepo` with repository role `mixed` and register `web` and `worker` as deployable application shells. Cover both production source roots and declare exact dependency permissions. Give product or application concepts explicit ownership. Add a shared package only when both applications have a concrete need for that public interface. Maintain existing adjacent documentation where affected. Update the global docs index and terminology when introducing durable operational documentation. Shared skills, if edited, are maintained in their canonical directory and synchronized with the repository script.

## Implementation milestones

### 1. Boot the builder and prove the workstation can run the lab

1. Establish the pinned development shell first. Supply `just`, Git, OpenSSH, libvirt/QEMU clients and the Nix-side tools needed for bootstrap. Include Bash, jq, GNU coreutils and util-linux for the operation journal. Add the Node/pnpm, test, secrets and backup tools as their milestones introduce them. Record the tested versions through lockfiles. The workstation should need only its existing Nix, hardware virtualization and libvirt service to enter this environment.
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
6. Perform the first end-to-end demonstration with two small OS configurations before adding the application. Write a marker to persistent storage, deploy the second generation, reboot, and verify both the new system and the marker. For a later full-stack fresh-install drill, retain this development disk offline and use a newly identified blank disk.

**Pass condition.** The workstation bootstraps the builder. The builder installs and updates the application VM through verified SSH. Routine deployment requires neither access to libvirt nor access to the workstation’s checkout. Repeating the same deployment preserves state.

### 3. Establish the application-server baseline

- **Ingress and trust.** Configure Caddy for `https://app.lab.test` with explicit lab-internal TLS. Obtain the public root certificate through the already authenticated administrative channel, record its fingerprint, and trust it in the builder’s test browser and the operator’s lab browser profile. Exercise real hostname and certificate validation. Persist Caddy’s data, including its private CA material under restricted ownership, so reboot and restore preserve client trust.
- **Network and process isolation.** Permit administrative SSH from the intended lab peers and HTTPS to Caddy. Choose and test the policy for HTTP redirects if port 80 is used. Bind the web/API upstream to loopback. Keep PostgreSQL on a local socket or loopback, and give the worker no inbound service port. Use distinct unprivileged systemd service users, explicit writable directories, suitable sandboxing, restart behavior and journal output.
- **Runtime secrets.** Use sops-nix with age to decrypt on the installed host. Supply credentials to the units that consume them using protected runtime files or systemd credentials. Check ownership and access as the intended and an unrelated service user. Use a harmless synthetic sentinel to test accidental disclosure in Git, build outputs or logs.
- **Data and service order.** Configure PostgreSQL declaratively, including its database, roles and persistent data directory. Scope application access to its database. Pin its major version. Database availability and any required schema initialization precede the web and worker units. Run migrations once under a suitable role. The app’s startup and readiness behavior must distinguish a responding HTTP server from a usable database-backed service.
- **Release-controlled updates.** Pin the system inputs and application dependencies. Keep `system.stateVersion` tied to the original installation assumptions. Change a lockfile or service configuration deliberately, then use the same release and verification workflow as for application changes. Keep the previous compatible generation available through upgrade and recovery testing.

**Pass condition.** A peer can reach the expected endpoints over the intended protocols. The HTTPS client trusts the lab CA. PostgreSQL and the internal web port are unreachable from the peer. Required services start after reboot and only their intended users can read their credentials.

### 4. Ship one observable TypeScript job

Use synthetic data and a deterministic result so the same observation works after restart, upgrade and restore. The fixture is a browser form with one short text input. A submission of `lab-one` must eventually display `LAB-ONE` at a reloadable job URL.

1. Set up strict TypeScript and pin Node, pnpm and workspace dependencies. Package a small React/Vite frontend with a Fastify API in `apps/web`. Serve the built assets through the web service. Put the independently running Node worker in `apps/worker`.
2. Have the API validate input, submit a job to a PostgreSQL-backed pg-boss queue, and return the job ID and status URL. The worker processes one job at a time and stores its result with the job. Fetch the state and stored output through the pinned queue library’s supported API. Configure completed-job retention long enough for the upgrade and restore drills. Expose a clear UI state for queued, completed, failed and unknown jobs.
3. Use pg-boss’s own durable job ID, state, payload and output for this fixture. For example, the single-job handler can return an object containing the uppercase text. The status route looks up the queue entry by its ID and reads that stored output. A later real product supplies its own canonical data model, which only the user may create or change. If a future feature requires a product schema, identify the exact missing data definition before implementing that feature.
4. Build web assets and Node runtime closures on the builder with frozen dependency resolution. The app VM starts packaged systemd services without fetching source or installing npm packages. Pin the Playwright browser and driver together in the builder environment. Run Vitest unit tests, an integration test against real PostgreSQL, and a Playwright round trip against the installed HTTPS target. Reload the job URL in a fresh browser context to verify persistence.

**Pass condition.** An operator can submit a job from a browser and read its known result after reloading the page and rebooting the VM. The same browser test runs unattended from the builder and can report which job failed.

### 5. Make builds, updates and failures reproducible

1. Transfer a Git bundle of the implementation branch to the builder over verified SSH. Resolve the requested revision to a full commit ID and check out that commit on the builder’s Linux filesystem. Build using its committed lockfiles. Local uncommitted changes may be used for development, but release commands consume the explicit commit. A clean checkout plus the enrolled lab credentials must suffice to reproduce the workflow.
2. Record a small release manifest with the target, full revision, lockfile identities, application output, target system toplevel, disko output where needed, and results of pre-deployment checks. Keep release outputs alive through Nix garbage collection until their verification and rollback windows have passed. Keep the last accepted manifest and the candidate manifest. Store reports on the builder or in operator state outside Git.
3. Run ESLint with zero warnings, the existing Node architecture tests, documentation and skill validation, TypeScript checks, unit and PostgreSQL integration tests, and disposable NixOS tests. Preserve the existing `npm run check` behavior. Supply Python and the documentation validator dependencies in the check environment. Include `python3 scripts/validate-docs.py`, `python3 -m unittest discover -s scripts -p 'test_*.py'`, `bash scripts/sync-skills.sh --check`, `bash scripts/test-sync-skills.sh` and `bash scripts/test-homelab-operation.sh`.
   Use Gitleaks for repository secrets and Trivy for supported runtime dependency/advisory checks. A starting lab policy is to fail on a detected secret or a fixable high/critical runtime finding. Record coverage, advisory database date, and other findings. Exercise a failing case with a harmless fixture. An unavailable or skipped required check must be visible in the command result.
4. Test NixOS service ordering, readiness, permissions, network exposure and reboot persistence in disposable guests. Once a prior accepted release exists, also rehearse the upgrade **before** updating the persistent lab. Boot a disposable disk-backed guest with the prior release’s modules and test identities, seed a job, apply the candidate on the same guest disk, then reboot and read its result. Accept the first release on fresh-install evidence. Keep the disk/bootloader installation proof and the persistent target’s HTTPS test as separate checks.
5. Bind passed pre-deployment checks to the candidate revision, inputs and target system path. Serialize mutating operations per target. `deploy` verifies that evidence before it touches the target. Reuse the built closure. Record the previous generation before activation and the actual running generation afterwards. Mark a release accepted only after the external smoke and browser checks pass.
6. Make failures diagnosable and recoverable. A failing pre-deployment check exits nonzero and leaves the target on its previous release. An interrupted or failed activation records the actual target state and retains both releases. On retry, inspect the current profile, running system, migration state and service health before continuing. Use bounded readiness retries. Report the failed stage, target, revision and relevant unit logs with secrets redacted.

**Pass condition.** The operator can trace a deployed system back to its exact build and see which checks passed. A deliberately broken candidate exercises the actual rejection path. The current target generation and a previously completed job survive that rejection.

### 6. Back up, restore and roll back

1. Attach the dedicated backup disk to the builder and serve its repository over a lab-restricted SFTP account. Only the builder mounts that disk. Initialize Restic once on a known-empty lab path and verify the repository ID when reopening it. The app VM stores encrypted backups over the network. The disk survives replacement of either guest’s root disk. Keep the repository password, endpoint access and recovery identities available independently of the application VM. This topology exercises guest loss on one physical workstation.
2. Implement a systemd backup service and daily timer with catch-up, plus an on-demand backup before migration. Take a consistent PostgreSQL logical dump including the job queue and results. Cover necessary roles, ownership and extensions through declarative recreation or a compatible globals dump. Include essential persistent service state, especially Caddy’s PKI. Give the restricted staging area a cleanup path. Back up only complete dumps and report success only after Restic returns a snapshot ID. Record the snapshot’s release, system path, database major and schema version. Exercise the timer, repository integrity check and retry after an unavailable SFTP endpoint. Size retention from actual usage and protect the last verified snapshot and pre-migration recovery points through acceptance.
3. Exercise restore on an empty replacement disk. Stop the original guest, retain its disk detached, and keep only one machine using the lab address and identity. Provision the replacement at the release compatible with the snapshot. Pass a root-owned restore-pending marker to the new disk during installation. While it exists, systemd holds application migrations, web, worker, backup timer and Caddy inactive. Bring up PostgreSQL, recreate roles, restore into an empty database with error checking, then restore service state and permissions. Clear the marker only on successful restore, start the units and verify the recorded normal system path. This permits restoring the same built system used in regular operation.
4. Use the independent recovery kit for SSH/age identities, Restic access and the client trust fingerprint. Verify a known **pre-backup job ID and result** through HTTPS on the replacement, then submit a new job. Reboot and repeat the read. Keep the original root disk inaccessible for this entire proof. At handback, stop the replacement, reattach the recorded original disk, boot it and verify its identity and health. On a drill failure retain the spare for diagnosis, perform that same handback, and report both the drill result and the handback result.
5. Test system rollback separately. Choose a previous release known to read the current database schema. Activate its recorded system generation, reboot, and check the existing job data and a new submission. For an incompatible migration, restore the compatible database snapshot and system together on a fresh target and verify them before resuming service. A NixOS generation switch changes system software and configuration. Database contents have their own recovery procedure.

**Pass condition.** A named snapshot restores a functioning application after loss of its root disk, with the original client trust and known job result. A compatible generation rollback also works against the existing database. Both procedures have independent evidence.

## Operator commands

Run these recipes from the workstation inside `nix develop`. Host operations use local libvirt. Build and deployment recipes dispatch to the builder. Individual scripts must also be callable noninteractively, return meaningful exit status, and accept their inputs explicitly. GitLab can later invoke the same scripts for scheduling, approvals and artifact handling.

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
`FROM` upgrade tests and application release qualification remain unimplemented.
These entrypoints do not provision or deploy the application guest.

The [workstation operation journal](scripts/homelab-operation.sh) is available before the recipes. Run `bash scripts/homelab-operation.sh status` to read the latest record. The journal lives in `nixos-homelab/operations/` under the operator's state directory. Each run keeps its own `RUN_ID/record.json`. All checkouts on this workstation use the same journal when run under the same operator account and state directory. An `unrecorded` result describes this directory alone. Check existing domains, disks and services before acting on a lab with missing records.

When implementing a command that changes persistent lab state, have its workstation entry point call `bash scripts/homelab-operation.sh run OPERATION INTENT COMMAND [ARG ...]` before the first change. Include the target and relevant release, disk or snapshot identity in the nonsecret intent. A composed command acquires the journal once around its stages, or invokes separately journaled stages in sequence. Pass the supplied `HOMELAB_OPERATION_ID` through to builder reports. After its live checks pass, the command writes the observed identities and evidence location to `$HOMELAB_OBSERVATION_FILE` and exits successfully. Its normal stdout remains available for values such as a backup snapshot ID. A verified operation covers the checks it actually performed. Full release acceptance still requires the live smoke and browser checks.

After an interruption, inspect the run ID, intent and local lock. A held lock indicates local work may still be running. Check for remote jobs even after the local lock is free. Inspect the enrolled disk, the target's system profile and `/run/current-system`, or the Restic snapshot, as the operation requires. If the requested effect is already present, finish the outstanding checks and record `bash scripts/homelab-operation.sh reconcile RUN_ID verified OBSERVATION`. If work stopped partway, first establish a known stable state and record it with `incomplete` in place of `verified`. The next operation can then perform the remaining work. While the outcome is uncertain, keep the run open. Rehearse supervisor loss and recovery with `bash scripts/test-homelab-operation.sh`, which uses isolated temporary state.

| Command contract | Behavior |
|---|---|
| `just doctor` · `just enroll lab` | Inspect prerequisites and probe disposable lab storage. Initialize or validate operator-held lab identities and sealed target configuration. |
| `just lab-up` · `just lab-down` | Create or resume the two guests, or stop them cleanly. Retain all persistent disks on ordinary shutdown. |
| `just build lab REV` · `just check REV` · `just test-infra REV [FROM]` | Produce the pinned target release, run repository/application/security checks, and run disposable system tests. With FROM, rehearse the upgrade from that revision as well. Bind upgrade evidence to both revisions and the candidate build. |
| `just prepare-blank lab` · `just provision lab REV` | For a clean-install or recovery drill, explicitly stop the lab, retain its root disk offline, record its identity and attach a newly identified blank disk. Provision installs a release that passed its pre-deployment checks onto the enrolled blank disk. The first `lab-up` can supply that blank disk for an entirely new lab. |
| `just deploy lab REV` · `just test-e2e lab REV` | Activate the exact candidate after its pre-deployment checks. Verify the live generation and run trusted-HTTPS browser tests. |
| `just verify lab REV` | Compose build, pre-deployment checks, deployment and live verification for an installed lab. For an update, use the actual accepted revision as FROM. A repeated invocation verifies an already-current release and its live behavior. Ordinary verification preserves the disk and existing jobs. |
| `just test-upgrade lab FROM TO` | Confirm the target is on FROM. Exercise candidate rejection, qualify TO, then seed pending work and perform an in-place update and reboot. Verify both releases’ data, run the worker interruption drill and leave TO accepted on success. |
| `just backup lab` · `just restore lab REV SNAPSHOT` · `just test-recovery lab REV SNAPSHOT` | Backup returns a snapshot ID. Restore installs the named compatible release and restores the snapshot onto a prepared blank replacement. The recovery drill composes blank-disk preparation, restore, verification and handback to the original guest. |
| `just rollback lab REV` | Select a retained compatible release, perform a system rollback, and verify the result. Report when data recovery is required. |

### OS-only app commands for milestone 2

The M2 candidate adds the following normal paths. Its presence does not imply
runtime acceptance; use the checkpoint's tested revision and evidence.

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
Generation A sets app `vm.swappiness` to 10. After A has independent live
acceptance, create B as a separate commit with a small actual OS setting change
(for example 20) and observe its effective value. No B change, application
service, backup service or full release-qualification pipeline is included in A.

## Full local acceptance run

Use two distinct, retrievable commits on `nixos-project-setup`. Record **A** once the full reference application, public enrollment, lockfiles, release scripts and recovery support are in place. Record **B** in a subsequent commit with an observable infrastructure change. A simple, reversible first pair sets the worker’s systemd `RestartSec` to 2 seconds in A and 5 seconds in B. Check the effective `RestartUSec` on both systems. Record both full commit IDs for replay. Keep the PostgreSQL major and job data format compatible for this first rollback drill. When an actual update introduces a migration, run the same exercise with that migration and its explicit recovery path.

Use a clean checkout, the enrolled credentials, and a fresh lab-owned application disk for the fresh-install proof. If keeping an earlier development installation, run `just prepare-blank lab` after `lab-up` to set its disk aside. Export `A` and `B` in the calling shell as the recorded full commit IDs. The following run stops on the first failure. The backup command emits the snapshot ID on standard output and diagnostics on standard error.

```sh
nix develop --command bash -euo pipefail <<'ACCEPT'
test -n "$A"
test -n "$B"
test "$A" != "$B"
just doctor
just enroll lab
just lab-up
just build lab "$A"
just check "$A"
just test-infra "$A"
just provision lab "$A"
just verify lab "$A"
just test-upgrade lab "$A" "$B"
snapshot=$(just backup lab)
test -n "$snapshot"
just test-recovery lab "$B" "$snapshot"
just rollback lab "$A"
just verify lab "$B"
just lab-down
just lab-up
just verify lab "$B"
ACCEPT
```

Collect the following evidence during that sequence. Give each independently failing guarantee a named test and report its observed result.

| Demonstration | Evidence required to mark it passed |
|---|---|
| Fresh installation | A new guest disk was partitioned and installed via the real SSH installer. The guest boots from that disk with installation media removed. The active system path matches A. Playwright submits a job over trusted HTTPS and reads its known result. |
| Stateful upgrade | On A, submit `lab-one` and retain its completed ID. Exercise candidate rejection, then build and pass B’s pre-deployment checks while A is serving. Stop A’s worker, submit `lab-two` through the normal API, and observe its ID queued. Upgrade in place, run any required migrations, start B’s worker and reboot. Verify a changed boot ID, B’s exact active path and changed service setting. The first job still shows `LAB-ONE`, the second completes as `LAB-TWO` under B, and a new submission succeeds. If the drill exits before deployment, return A’s worker to service. |
| Candidate rejection | Run the same promotion code with an intentionally failing pre-deployment check in a test fixture. It exits nonzero before activation. Record the target’s system path and known job before and after. Keep the intentionally failing fixture outside the normal release check set. |
| Worker interruption | Arm a lab-only file barrier for one synthetic job over administrative SSH. After claiming the job, the fixture worker records its ID and waits at the barrier. Once the claim is observed, terminate the worker, disarm the barrier, and let systemd restart it and the queue retry it. Use bounded lease/retry timing. Verify the expected result for the original ID. A missing claim fails the test. |
| Isolation and trust | From the builder, verify the expected SSH and HTTPS behavior, certificate and hostname validation, and rejection of connections to PostgreSQL and the private web upstream. Verify installed SSH policy and service-user access to secrets. Record outcomes without printing secrets. |
| Backup and loss of disk | Record the snapshot ID and a completed job ID before the drill. On the independently provisioned replacement, read that same result through the original trusted HTTPS name, process a new job and read it after reboot. Record the replacement disk identity and the final handback to the original guest. |
| Rollback and repeatability | Reboot on the compatible A generation and verify existing data. Reapply B, restart both guests and repeat verification from the clean checkout. Existing data, host trust, backup repository and disk identities survive ordinary operations. |
| Local resource budget | Capture peak practical RAM and disk use during a build, nested test and restore. Record the working allocation and serialize stages that would exceed it. Capture a real local test run for each required kind of VM evidence. |

If a drill fails, keep the last accepted release, original disk and applicable backup. Inspect the failed stage’s exit status, selected disk serial, pinned SSH identity, current system path, boot ID, systemd journal, database state or snapshot manifest as relevant. Correct the responsible layer, rerun the failing test, and finish the full sequence. Record any observation that still requires operator input, such as an alternate storage path or a missing recovery key. Only checks run successfully on the specified system count as local acceptance.

Finish by documenting the measured host prerequisites, selected network and storage, clean bootstrap commands, update procedure, recovery procedure, and locations of nonsecret verification reports. Include revision IDs, active store paths, snapshot IDs and test results. Keep private material in operator custody. The completed deliverable is a working local homelab with repeatable evidence of installation, deployment, upgrade and recovery.
