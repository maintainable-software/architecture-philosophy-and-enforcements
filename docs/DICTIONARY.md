---
type: Glossary
title: Dictionary
description: Canonical definitions for the repository terminology used by this repository's own `docs/` tree.
tags:
  - docs
  - dictionary
  - terminology
  - glossary
  - repository-language
---

# Dictionary

This file is the canonical dictionary for the repository terminology used by
this repository's own `docs/` tree.

It has two sections on purpose:

- `Repository Concepts` is for actual things, parts, artifacts, states,
  workflows, properties, and relations that belong to the repository's
  documented domain model itself.
- `Meta And Internal Terms` is for terms the repository uses to scope, design,
  implement, operate, or document those concepts.

Use it to keep terminology understandable, consistent, and linkable from
anywhere in `docs/`.

## Maintenance Rules

- Keep entries sorted alphabetically within their section.
- Put a term in `Repository Concepts` when it names an actual thing, artifact,
  part, state, workflow, property, or relation intrinsic to the repository's
  documented domain model.
- Put a term in `Meta And Internal Terms` when it names how the repository
  classifies, scopes, designs, implements, operates, or documents repository
  concepts.
- Do not add vague principle language, taste labels, or one-off grouping labels
  to the dictionary unless they are stable reference terms used repeatedly
  across docs and need canonical meaning.
- If a term only labels a category of concepts rather than a concept the
  repository actually has, prefer documenting the actual concepts instead of
  adding the category label as a dictionary entry.
- Add or update entries when the project's terminology changes, when a term
  gains a new meaning, or when a newly introduced term becomes important to
  understanding the repository.
- After substantively changing docs in an area, do a dictionary coverage pass
  over the affected docs. Scan for stable terms the updated docs now rely on,
  add missing entries for terms that meet the criteria, link important uses,
  and remove stale links to removed entries.
- Remove entries when the term is removed from the product or repository model
  entirely.
- Write entries for readers with little domain knowledge. An entry should
  explain what the term is, why it exists in this model, and how it relates to
  surrounding terms.
- If a term is easy to misunderstand, easy to misuse, or can mean more than one
  thing in everyday language, include a short usage example that shows how a
  tool consumer would actually use it in a managed project. If using the term
  depends on a command, prefer a concrete example command and explain what that
  enables.
- If an entry describes a planned concept rather than a live implemented one,
  say that explicitly so the dictionary does not blur target behavior with
  current behavior.
- In `docs/` prose, link repository terms to the matching entry in this
  dictionary unless the term is being used as code, CLI syntax, or a file path
  in backticks.

## Repository Concepts

### Accepted Baseline

The [release revision](#release-revision) the controller last accepted on a
persistent target after its live checks passed. The next qualification
installs that revision in a [disposable guest](#disposable-guest) and
rehearses the upgrade to the candidate. A first installation has an empty baseline. A target can boot a
candidate while the previous revision is still accepted. For a
[counter target](#counter-target), acceptance requires both services to run
the qualified package and the expected jobs and counts to agree with the
live database.

### Application Role

A first-level module that owns one application responsibility, such as
navigation or runtime orchestration. The registry calls this module role
`application-role`. An application can have several such modules.

### Application Server

The persistent virtual machine that receives an operating system from the
[builder](#builder). Its hostname is `app.lab.test`. It boots from its own
disk and keeps its identity and data across OS updates. The [homelab](#homelab)
uses this server to test releases with HTTP and headless fixtures. Each
[counter target](#counter-target) runs on its own persistent VM.

### Application Shell

A deployable application workspace in a monorepo. It starts the application
and wires its modules and package dependencies together. A customer portal
can be an application shell while its ordering rules live in a separate package.

### Area Entry

A discovery entry in a parent `index.md` that links to a child area's
`index.md`. Its description, reading conditions, and tags are maintained in
the parent index; there is no concept frontmatter to project from a nested
index. It directs the reader to local routing before individual concepts.

### Boundary Registry

The `boundaries.config.mjs` file that declares which source locations a
repository covers, the workspaces and modules it recognizes, and which imports
it permits. ESLint derives its architecture checks from these declarations.

### Builder

The virtual machine that builds a specified [release revision](#release-revision),
runs infrastructure tests, and installs or updates the [application server](#application-server)
over SSH. It keeps its own source checkout and build outputs. Its ordinary
build account can compile and test code. A separate deployment account holds
the credentials needed to change the server.

### Co-Located Docs

Optional Markdown files named `*.docs.md` that live next to one concrete
source or configuration file and capture local guidance that would be hard to
recover quickly from code alone.

They are discovered by adjacency rather than through the global docs index.
Files outside `docs/` are outside the [OKF bundle](DICTIONARY.md#okf-bundle) and do not
require OKF frontmatter.

### Composition File

A file declared individually in the boundary registry to wire modules or
providers together. For example, a workspace can grant `src/main.ts` access
to two modules while keeping those modules independent of each other.

### Concept Document

A Markdown unit of knowledge within the [OKF bundle](DICTIONARY.md#okf-bundle), excluding
the reserved `index.md` and `log.md` filenames. This includes overviews,
status docs, decision records, the Dictionary, and focused topic documents.
Its YAML frontmatter owns type, title, description, and tags; its body retains
its existing documentation responsibility.

### Conceptual Module

A first-level source folder that owns one product or application concept and
exposes its public interface through an index file. For example, an ordering
module can contain order validation, persistence, and tests.

### Conceptual Package

A monorepo workspace that owns a product or application concept and exposes
it through a package root. Other workspaces can import that root when the
boundary registry grants access. The registry gives this workspace the role
`conceptual-package`.

### Counter Target

A persistent, workstation-owned VM running the counter web service and worker against
one SQLite database. Release commands select `counter` for the original
migration and rollback rehearsal, `counter-partial` for the interrupted
upgrade, and `counter-recovery` for scheduled backup and disk replacement.
Each target has its own persistent disk, SSH identity, private release
repository and history across [promotions](#promotion).
`just release-status counter` reads the accepted release and observes the
running target. An isolated restore has its own disk and SSH identity. During a live
handover the replacement takes over the enrolled endpoint, and the release history
records its disk and [accepted baseline](#accepted-baseline). [Persistent counter runbook](../PLAN.homelab.md#promote-a-persistent-counter-release)

### Data Model

The authoritative definition of the facts a product concept represents,
including their types, relationships, and constraints. For example, an
ordering module might define the allowed order statuses in a SQL schema.
A TypeScript union generated from those values is a derived artifact.

### Deployment

Updating an installed [lab target](#lab-target) to the requested
[OS generation](#os-generation). For example, with `B` set to the full Git
commit ID, `just deploy lab "$B"` delivers the built system and activates it
on the server. After reboot, the builder checks which system actually booted.
Repeating the command on an already-current server verifies it without
another copy, activation, or reboot.

### Disposable Guest

A temporary virtual machine used for a particular check. For example, the
[builder](#builder) boots a guest inside its isolated build environment and
runs an assertion there. This nested test demonstrates that the builder can
run a real VM using the workstation's hardware virtualization.

### Documented Technical Exception

A workspace or first-level module whose technical boundary is required by a
specific lifecycle, deployment, security, versioning, generation, or ownership
constraint. The registry records the reason. For example, a generator may
replace a complete package whenever its version changes.

### Enrollment

Establishing the identities and credentials by which the operator, builder,
and application server recognize and access one another. `just enroll lab`
creates them on first use and validates them on repeat runs. The repository
holds public identities and encrypted credentials. The operator keeps the
private material and a matching [recovery kit](#recovery-kit).

### First-Level Module

A folder directly inside a workspace's source root that the boundary registry
recognizes as a unit with its own dependency permissions. Its declared role is
a conceptual module, an application role, or a documented technical exception.
For example, with `src/` as the root, `src/ordering/` is first-level and
`src/ordering/submit-order/` is inside that module.

### GitLab Test Target

The persistent workstation VM used to deploy the private GitLab project's
HTTP fixture. It has its own disk, SSH identity, HTTPS certificate and
[accepted baseline](#accepted-baseline). The [application server](#application-server)
has a separate release history. The project runner requests qualification
in a [disposable guest](#disposable-guest), and an operator promotes the
qualified commit to the GitLab test target.

### Global Docs

The canonical documentation files under `docs/` that define repository-wide
facts, workflow rules, routing metadata, and shared terminology.

They are routed through `docs/index.md` and area `index.md` files.

### Homelab

The local environment for building, installing, and updating a server on one
physical workstation. The workstation owns the private network, virtual
machines, and disks. It bootstraps the [builder](#builder) by installing its
first OS. The builder then provisions the [application server](#application-server).
The workstation also manages a [GitLab test target](#gitlab-test-target) for
the HTTP fixture and independent [counter targets](#counter-target) for
stateful releases.

### Host Pin

The SSH public key a connecting machine expects the remote endpoint to
present. During [provisioning](#provisioning), the workstation obtains the
temporary installer's key from its local VM console. A mismatch stops the
installation before secrets are sent or the disk is formatted. After the
first disk boot, the builder checks the app server's separately enrolled
permanent host key.

### Index Projection

A concept's title, description, or tags copied from its frontmatter into its
containing index's discovery entry. This deliberate duplication makes initial
selection possible without opening every concept. Description/tag changes
update their projections in the same change; `Read when` is independently
curated and is not a projection. [Area entries](DICTIONARY.md#area-entry) also own their
metadata independently.

### Indexed Docs System

The repository documentation model that separates [global docs](DICTIONARY.md#global-docs)
under `docs/` from optional [co-located docs](DICTIONARY.md#co-located-docs) and uses
linked-list `index.md` files for hierarchical discoverability. Each discovery
entry supplies a linked title, description, primary `Read when` condition,
and secondary tags.

### Lab Target

The named destination of a homelab installation or update. In
`just provision lab "$A"`, `lab` selects the enrolled
[application server](#application-server) and `"$A"` selects the
[release revision](#release-revision) to install there.

### Lab-Owned Disk

A virtual disk the workstation records in its inventory with an identity and
an assigned purpose. The [builder](#builder) and [application server](#application-server)
each have a system disk. The builder stores the encrypted Restic backup repository
on a separate disk. Ordinary lab shutdown preserves all three. For first installation,
the workstation attaches the disk it verified, and the installer checks that
the intended disk is blank before formatting it.

### OKF Bundle

The directory tree distributed as Open Knowledge Format knowledge. In this
repository it is exactly `docs/`, targeting OKF v0.2, not the repository root
or whichever folder is opened as an Obsidian vault. Repository instructions,
agent skills, and co-located docs elsewhere are outside this boundary.

The root `index.md` declares the version; nested indexes have no frontmatter.
Other Markdown files are [concept documents](DICTIONARY.md#concept-document), except for
the reserved optional `log.md`, which this template does not use.

### Operation Journal

The workstation's persistent record of changes to the [homelab](#homelab).
Each run has an ID, an intended change, and space to record what actually
happened and where the evidence is kept. The same operator can inspect the
latest run from a fresh checkout with `bash scripts/homelab-operation.sh status`.
The [counter targets](#counter-target) use this workstation journal for
qualification, promotion, cleanup and release reconciliation. A verified
journal entry records the observed effect of that command. For example, a
promotion can successfully establish a [promotion hold](#promotion-hold)
while the previous release remains accepted. For `counter-recovery`, the
journal records the timer-triggered backup and each restore command.
The [GitLab test target](#gitlab-test-target) keeps its journal under the
runner's private controller state directory.
An interrupted run goes through [reconciliation](#reconciliation).

### OS Generation

A bootable version of a machine's NixOS software and configuration. One disk
can hold several generations. In the first app server update, generation B
changed the kernel setting `vm.swappiness` from 10 to 20. Reading that value after reboot
confirmed the new configuration was in effect. Reading a marker written
under generation A showed that data on the original disk survived the update.

### Promotion

The controller's decision and actions to take a qualified
[release revision](#release-revision) live on a persistent target. It rechecks
the current tip, baseline, and evidence, records the release tag, activates the
tested output, and advances the accepted release after live smoke passes.
For example, the GitLab operator supplies the passing job ID and exact commit
to `just gitlab-deploy`.

### Promotion Hold

Release state that blocks a [lab target](#lab-target) from accepting a
successor until the controller resolves an incomplete or failed deployment.
On `counter-partial`, v2 web can serve requests while v1 remains the
[accepted baseline](#accepted-baseline). Once [reconciliation](#reconciliation)
confirms both v2 services and the expected job rows, the controller accepts
v2 and clears the hold. [Partial activation rehearsal](homelab-scenarios.md#2-recover-a-partially-activated-release--proven)

### Provisioning

Installing the first OS on the enrolled [lab target](#lab-target). Once
the installer identity and blank disk have been verified, the builder
installs the chosen system. The workstation then boots the server from that
disk and the builder verifies its permanent identity. Subsequent OS changes
on the installed disk use [deployment](#deployment).

### Qualification

Testing an exact candidate in a [disposable guest](#disposable-guest) and
recording the results against its inputs. When an [accepted baseline](#accepted-baseline)
exists, the run rehearses the upgrade on the same guest disk. A passing report
includes the required checks and confirmed cleanup. The controller checks that
the evidence still applies before [promotion](#promotion).

### Reconciliation

Comparing a recorded operation with the live target to determine what
actually happened. At the workstation, the operator records the verified
outcome of an interrupted command in the [operation journal](#operation-journal).
For a pending counter release, `just release-reconcile counter-partial`
uses the recorded candidate and phase to resume deployment. If the
qualified web service is serving and the worker is held, the controller
checks the recorded boot, disk, schema and jobs before starting the worker.

### Recovery Kit

A separately held copy of the private material needed to recover an existing
[enrollment](#enrollment). If the working copies are lost, the operator can
restore matching identities and credentials with
`just enroll lab --recover --recovery-kit /absolute/path/to/kit`.
For data recovery, the workstation also holds a backup recovery kit with access
to the encrypted Restic repository. The [homelab](#homelab) used it to restore
fixture records from a [scheduled snapshot](#scheduled-snapshot) onto a blank disk and verify their checksum.
For the [counter target](#counter-target) disk-loss rehearsal, the private
workstation kit holds timer-created SQLite snapshots, enrollment material and
a reference that retains the pristine installation image in the Nix store.

### Release Revision

The exact Git commit selected as the source for an installation or update.
The [builder](#builder) receives this commit for the enrolled app. For the
[GitLab test target](#gitlab-test-target), the workstation fetches it from
the fixture project's `main`. For the [counter target](#counter-target), the
commit in the private release repository selects the counter package. The
counter's HTTP `revision` field identifies the running package by its Nix
store path. The deployment commands can come from their
own revision. For example, command revision C fixed activation of OS
candidate B, so the app server booted B.

### Scheduled Snapshot

A recoverable copy of workload state captured when its normal backup timer
fires. On `counter-recovery`, the snapshot ID is a hash of the manifest
fields, which identify the source disk, accepted release, capture time and
timer invocation. A separate checksum identifies the SQLite file's bytes.
`just backup-snapshots counter-recovery` verifies the snapshots in the
[recovery kit](#recovery-kit) and lists their IDs and job rows.

### Skill

A reusable set of agent instructions in a directory containing `SKILL.md`.
Shared repository skills are authored in `.agents/skills/` and copied into
`.claude/skills/` with `bash scripts/sync-skills.sh` so Claude Code can discover
them. See [Shared Skills](process/skills.md) for the workflow.

### Source Root

The directory inside a workspace where production source begins, such as
`src/`. The boundary registry identifies its first-level modules and declares
composition files relative to it.

### Synchronization Manifest

The generated `.claude/skills/.sync-skills-manifest` file records which skill
copies the synchronizer owns and their last generated fingerprints. It lets
sync detect manual edits and remove stale copies while preserving unrelated
Claude skills. Commit it together with the generated skill directories.

### Worker Hold

A durable marker on a [counter target](#counter-target) that keeps the worker
stopped across reboots. The web service can still acknowledge jobs.
`counter-partial` uses the hold across an upgrade until the controller can
verify the v2 deployment and start its worker. The v1 [writer fence](#writer-fence)
continues to protect the migrated database after the worker resumes. On `counter-recovery`, the hold
keeps the second job pending while the timer takes a [scheduled snapshot](#scheduled-snapshot).

### Workspace

The package or application boundary represented by one entry in the boundary
registry. Each entry identifies a package name, path, and source root. In a
single-package repository the sole workspace is the repository root. In a
monorepo each declared package or application has its own entry.

### Writer Fence

A control that prevents an application from changing persistent data during
a cutover, migration or restore. On a [counter target](#counter-target), both
v1 services check a durable marker before starting, including after a reboot.
During disk recovery, the controller fences the source before detaching it
and puts a fence on the replacement before its first v1 boot. The replacement
can then be inspected before either service writes. [SQLite disk-loss rehearsal](homelab-scenarios.md#4-recover-sqlite-after-disk-loss--proven)

In the separate-disk v1 rehearsal, the recovered guest uses this marker
while the operator checks the restored rows. On the authoritative v2 guest,
systemd briefly freezes the running web and worker processes for the SQLite
export, then thaws both on the same boot. During the subsequent live handover,
the workstation stopped and persistently masked both v2 services before the final
export and kept the source disk detached after cutover. [V1 recovery rehearsal](homelab-scenarios.md#recover-both-completed-jobs-on-the-retained-v1-release--proven) · [Live handover](homelab-scenarios.md#hand-the-live-counter-back-to-v1--proven)

## Meta And Internal Terms

### Context Gap

A specific piece of information, rule, relationship, or decision needed by a
real task but not yet sufficiently established from relevant available context.
The agent distinguishes a genuine gap from a routing failure, an implementation
defect, or a temporary need for evidence. Gaps are assessed by documentation
state and task-relative severity.

Example: a cancellation task requires the permitted cutoff, but the relevant
documentation and code do not establish the intended business rule.

### Context Sufficiency

A task-relative judgment that the information available from relevant
documents, code, tests, and user requirements is adequate for the decisions the
task actually requires. It is not a claim that the entire repository has
complete documentation. The agent checks sufficiency after discovery and again
when new consequential uncertainty appears.

### Demand-Driven Context

Demand-Driven Context (DDC) complements
[Docs-Driven Product Development](DICTIONARY.md#docs-driven-product-development) by improving
repository documentation when real tasks reveal material missing, incomplete,
stale, contradictory, or undecided knowledge. It identifies precise
[context gaps](DICTIONARY.md#context-gap), obtains clarification when needed, validates the
resulting work, and curates reusable knowledge into the existing
[indexed docs system](DICTIONARY.md#indexed-docs-system) rather than creating a separate
knowledge base.

### Dictionary Coverage Pass

A review of the affected docs area after a substantive docs change to ensure
stable terms used by that area are present in `docs/DICTIONARY.md`, important
uses are linked where needed, and stale removed-term links are cleaned up.

### Docs-Driven Product Development

Docs-Driven Product Development (DPD) is this template's workflow for organizing,
routing, reading, and maintaining repository documentation. It uses the
[indexed docs system](DICTIONARY.md#indexed-docs-system), optional
[co-located docs](DICTIONARY.md#co-located-docs), and a shared dictionary to keep documented
knowledge discoverable and consistent as the repository changes.
[Demand-Driven Context](DICTIONARY.md#demand-driven-context) complements it when a task needs
information that the available context does not yet establish.

### Implementation Checkpoint

The committed handoff for work on the [homelab](#homelab).
`PROGRESS.homelab.md` records the tested revision, observed result, evidence
location, and next action. A milestone passes when its stated condition has
been observed on the lab. For example, the builder milestone required a
successful local boot of a [disposable guest](#disposable-guest) inside the builder.

### Provisional Assumption

An explicitly limited, unverified statement used to allow safe, reversible
progress on a task while a needed answer remains unresolved. It must be stated
clearly, used only within its approved scope, and must not be recorded as
established canonical behavior.

### System-Part Doc

A focused doc that explicitly documents one system part.

When this kind of doc is used, it should include `Responsibility`,
`Not responsible for`, `Inputs`, `Outputs`, and `Adjacent parts`.
