## Repo Rules

### Docs Workflow

* For every substantive prompt, first use the `global-docs-router` skill.
* Follow the repository documentation model and maintenance rules defined under `docs/process/`.
* When reading a concrete source or configuration file, use the `colocated-docs-reader` skill to check for an adjacent `*.docs.md` file.
* When modifying a file under `docs/`, use the `global-docs-maintainer` skill.
* When docs or repository instructions change important repository terminology, use the `business-dictionary-maintainer` skill.
* When modifying a concrete source or configuration file, or when validated reusable context affects its existing adjacent `*.docs.md` without a source edit, use the `colocated-docs-maintainer` skill to update that doc during an authorized editing task.
* Do not create new co-located `*.docs.md` files as part of normal maintenance. Those files are created manually and only when explicitly requested.
* After discovering task-relevant documentation and code context, assess whether any material knowledge or unresolved decision is needed before dependent work. Follow `docs/process/demand-driven-context.md` when a meaningful gap is found; do not interrupt for informational gaps.
* When a blocking context gap prevents a correct decision, stop and ask the user for the missing information or an explicit safe way to limit the task. Wait for their answer before making an ambiguous high-impact decision or starting dependent work. When non-blocking, continue useful work and surface material unresolved questions at the appropriate point.
* When user-supplied information resolves a context gap, automatically assess whether existing docs need a validated, reusable update as part of an authorized editing task. Do not promote provisional assumptions into canonical truth or create new `*.docs.md` files automatically.

### Resuming homelab implementation

* When the user asks to implement or continue the homelab, work on `nixos-project-setup`. After docs routing, read [the plan](PLAN.homelab.md) and [the current checkpoint](PROGRESS.homelab.md).
* Run `git status --short --branch`, inspect staged, unstaged and untracked work, and run `bash scripts/homelab-operation.sh status` on the operator workstation. Reconcile any active or interrupted operation with the actual lab before issuing another mutation. The plan's **Operator commands** section explains the recovery procedure.
* Update the checkpoint when beginning a step, after a meaningful verification or failure, and before handing off. Commit it with each coherent change. Record the tested revision, observed result and evidence location. Keep private material and raw logs in operator state. Mark a milestone passed only when its stated pass condition has been observed.

### Shared Skills

* Edit shared skills under `.agents/skills/`; `.claude/skills/` contains generated copies.
* After changing skills, run `bash scripts/sync-skills.sh`, then `bash scripts/sync-skills.sh --check`.
* See `docs/process/skills.md` for synchronization requirements and conflict recovery.

### Architecture Philosophy And Enforcements

- Before implementing behavior that depends on product data, read the
  canonical data model for the affected concept. Only the user may create or
  change that model. If it appears incomplete or incorrect, report the issue
  to the user and pause work that depends on it. See
  [Model the data first](docs/architecture/principles.md#model-the-data-first).
- When writing or reviewing tests, or when a task affects source layout,
  workspace or module boundaries, dependency direction, implementation
  conventions, or ESLint enforcement, follow the
  Architecture entry in `docs/index.md` to `docs/architecture/index.md` and
  read the smallest sufficient set of documents.
- Use `$adopt-architecture-template` when installing this architecture layer in
  another repository. Determine whether the target is a monorepo or a
  single-package repository before changing it; ask the user when the evidence
  is ambiguous.
- Use `$maintain-architecture-boundaries` when adding, removing, renaming, or
  reconnecting a workspace, first-level source module, composition file, or
  external dependency permission.
- Treat `boundaries.config.mjs` as the canonical executable registry for source
  roots and allowed dependency edges. Do not duplicate its edge lists in docs or
  maintain competing per-workspace maps.
- In a monorepo, application workspaces are thin deployable composition shells
  and package workspaces represent product or application concepts. First-level
  folders inside every `src/` root represent conceptual modules or explicit
  application roles, not generic technical layers.
- A technical workspace or first-level module is allowed only for a concrete
  lifecycle, deployment, security, versioning, generation, or ownership
  constraint. Mark it as a documented technical exception and record the reason
  in `boundaries.config.mjs` and the destination repository's architecture docs.
- Keep architecture docs and enforcement aligned. Changes to
  `boundaries.config.mjs`, `eslint.config.mjs`, `eslint-boundaries/`, or
  `eslint-local-rules/` require the relevant `docs/architecture/` update in the
  same change.
- Prefer explicit repository-local permissions over broad globs or weakened
  defaults. Remove stale permissions when their importing code disappears.
- This template ships no standalone architecture-fitness checker. Add another
  enforcement mechanism only for a concrete, documented gap that ESLint cannot
  observe; keep it narrow rather than recreating a parallel boundary system.
