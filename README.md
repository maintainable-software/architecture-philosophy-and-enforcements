# Architecture Philosophy And Enforcements Template

- [What This Template Is For](#what-this-template-is-for)
- [NixOS homelab](#nixos-homelab)
- [Dependency](#dependency)
- [Decide The Target Shape](#decide-the-target-shape)
- [Adopt The Template](#adopt-the-template)
- [Validate Docs And Skills](#validate-docs-and-skills)
- [Maintain The Architecture](#maintain-the-architecture)
- [Technical Documentation](#technical-documentation)

Template version: 2.0.0

## What This Template Is For

This template gives a JavaScript or TypeScript repository a reusable
architecture philosophy and explicit dependency enforcement designed for both
humans and coding agents.

It provides:

- conceptual-first rules for packages, application shells, and first-level
  source modules
- separate support for monorepos and single-package repositories
- one canonical `boundaries.config.mjs` registry for source coverage and
  dependency permissions
- strict `eslint-plugin-boundaries` enforcement generated from that registry
- exact workspace, module, composition, external, core, and test dependency
  policies
- local ESLint rules for small working sets, explicit interfaces, named
  exports, JSDoc, and class exceptions
- tested examples for both supported repository topologies
- repository-local skills for adoption and ongoing boundary maintenance

The template is product-agnostic. It does not invent the destination's product
concepts, deployment units, runtime stack, package names, or allowed edges.

It ships no standalone architecture-fitness checker. ESLint handles the static
source and import relationships this template currently enforces. A destination
may add a narrow mechanism for a concrete, documented blind spot, but should not
maintain a parallel generic boundary graph.

## NixOS homelab

The `nixos-project-setup` branch hosts a local NixOS delivery lab. Its three
persistent counter VMs passed all four release and recovery rehearsals. The
original `counter` migrated to v2 and refused an incompatible rollback. `counter-partial`
recovered from an interrupted upgrade. `counter-recovery` restored a scheduled
SQLite backup onto a blank disk and completed a pending job that stayed
complete after reboot. [Scenario catalog](docs/homelab-scenarios.md)

After the rollback refusal, a separate VM booted the retained v1 release.
Its web service and worker served both completed jobs from a copy of the
v2 database converted to schema 1. The operator parked that copy, then
handed the enrolled endpoint back to v1 using a final export from v2.
The replacement preserved a third job acknowledged by v2, accepted a
fourth job on v1, and served all four after reboot. A separate restore
of the historical snapshot served just the first job while the enrolled
counter served all four. The operator later removed the retired drill
disks and kept the enrolled machines and their recovery kits.
[Live handover](docs/homelab-scenarios.md#hand-the-live-counter-back-to-v1--proven) · [Historical restore](docs/homelab-scenarios.md#restore-the-historical-one-job-snapshot-on-v1--proven)

Start with the [checkpoint](PROGRESS.homelab.md) for accepted releases,
serving disks and retained recovery material. The plan contains the
[operator commands](PLAN.homelab.md#operator-commands), the
[SQLite disk-loss runbook](PLAN.homelab.md#recover-the-counter-from-a-scheduled-sqlite-backup)
and the [runbook for recovering both jobs on v1](PLAN.homelab.md#returning-the-original-counter-to-v1).

## Dependency

This repository uses the [docs-driven development template](https://github.com/maintainable-software/docs-driven-development-template)
to maintain its architecture guidance. Start at the [documentation index](docs/index.md)
to find the architecture rules or the documentation workflow.

Install or update that workflow in a destination repository before adopting the
architecture layer. It supplies the OKF v0.2 indexes, documentation skills,
validator, and Bash skill synchronizer. For an existing installation with
`_index.md` files, follow the [migration guide](docs/process/transitional-docs.md#migrating-existing-template-repositories).

Include `CLAUDE.md`, `scripts/sync-skills.sh`, and `scripts/test-sync-skills.sh`
when installing the shared skills workflow. Older validator tests copy only
`docs/` into a temporary directory, which breaks links to files elsewhere in
the repository. The [updated tests](scripts/test_validate_docs.py) validate
the real bundle in place and use a temporary fixture for regression cases.

## Decide The Target Shape

Use “single-package repository” for the non-monorepo case. Both shapes still
have one source-control repository; the distinction is whether that repository
contains multiple package or application workspaces.

Before changing a destination repository, inspect:

- package-manager workspace declarations
- package manifests and package roots
- build, publish, and task graphs
- independently executable or deployable units
- existing source roots and import aliases

If those facts clearly show multiple workspaces, use the monorepo model. If they
clearly show one package boundary, use the single-package model. Folder names
such as `apps/`, `packages/`, or `src/` are supporting evidence, not proof by
themselves.

If the evidence is ambiguous, the adopting agent must ask the user which
topology is intended before modifying the repository.

Then decide separately:

- repository role: application, library, tooling, or mixed
- deployment units
- production source roots
- conceptual workspaces and first-level modules
- justified technical exceptions
- greenfield adoption or migration of existing code

## Adopt The Template

Use `$adopt-architecture-template` for the complete workflow.

At a high level:

1. Install the docs-driven development template.
2. Read the destination's instructions, manifests, build configuration, product
   docs, and current imports.
3. Confirm topology if the evidence is ambiguous.
4. Merge `docs/architecture/` and the architecture rules from `AGENTS.md`.
   Copy `eslint-boundaries/`, `eslint-local-rules/`, both test suites and
   their example registries, and the two architecture skills under `.agents/skills/`.
5. Start `boundaries.config.mjs` from the
   [single-package example](examples/single-package/boundaries.config.mjs) or
   [monorepo example](examples/monorepo/boundaries.config.mjs), then replace all
   illustrative facts.
6. Merge `eslint.config.mjs`, package scripts, and development dependencies into
   the destination's existing configuration rather than overwriting unrelated
   rules.
7. Copy the Architecture entry from [the root index](docs/index.md#areas) into
   the destination's `docs/index.md`. Merge the dictionary entries linked from
   the architecture docs into the destination dictionary, adapting links to any
   existing definitions.
8. Run `bash scripts/sync-skills.sh` to generate Claude copies of the shared
   skills. Validate the docs, check skill synchronization, and run the
   destination's architecture checks, including source coverage and dependency
   permissions.

Greenfield repositories should start strict. Existing repositories should first
inventory current structure and mark unavoidable technical workspaces or
modules as documented migration exceptions. Do not reduce production coverage
or disable unknown-file rules to make a migration appear complete.

Default commands in this template are:

```sh
npm run lint
npm run test
npm run check
```

## Validate Docs And Skills

From the repository root, set up the documentation validator with Python 3.12
or newer. The dependencies are only needed for validation.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-docs.txt
python3 scripts/validate-docs.py
python3 -m unittest discover -s scripts -p 'test_*.py'
```

After editing a shared skill under `.agents/skills/`, run the synchronizer and
commit the generated copies and manifest alongside the source.

```sh
bash scripts/sync-skills.sh
bash scripts/sync-skills.sh --check
bash scripts/test-sync-skills.sh
```

The [documentation workflow](.github/workflows/docs.yml) runs the docs and skill
checks on pushes and pull requests. The [shared skills guide](docs/process/skills.md)
covers Bash requirements and recovery from conflicting edits.

## Maintain The Architecture

Use `$maintain-architecture-boundaries` whenever a change adds, removes,
renames, or reconnects a workspace, first-level module, composition file, or
provider dependency.

`boundaries.config.mjs` is the canonical edge registry. Architecture docs
explain concepts, rationale, and exceptions; they do not copy the edge lists.

Add only the narrow permission required by a current import. Use exact package
roots and provider specifiers. When the final use of a permission disappears,
remove it in the same change.

Changes to the registry schema or translation require aligned updates to the
validator, adapter, both examples, tests, and the boundary and ESLint docs.

## Technical Documentation

This section describes the architecture layer. The [process overview](docs/process/README.md)
explains the documentation workflow it uses.

### Architecture layers

The repository has four linked layers:

1. `docs/architecture/` defines vocabulary, principles, organization, and
   enforcement semantics.
2. `AGENTS.md` and `.agents/skills/` activate the correct agent workflows.
3. `boundaries.config.mjs`, `eslint.config.mjs`, `eslint-boundaries/`, and
   `eslint-local-rules/` provide mechanical enforcement.
4. `eslint-boundaries.test.js` and `eslint-local-rules.test.js` prove reusable
   behavior for both topology models and local rules.

### Root files

`AGENTS.md`

- Additive repository rules for architecture-sensitive tasks.
- Routes adoption and maintenance to the repository-local skills and makes the
  central registry and conceptual boundary rules explicit.

`boundaries.config.mjs`

- Canonical executable registry for this template repository.
- Demonstrates the single-package tooling shape with no current source modules.

`eslint.config.mjs`

- Flat ESLint composition for JavaScript and TypeScript.
- Derives source roots and boundary rules from the canonical registry, enables
  local rules, configures resolvers, disables inline config, and treats warnings
  as failures through the package script.

`eslint-boundaries.test.js`

- Tests registry validation and translated `eslint-plugin-boundaries` behavior.
- Exercises both example topologies and common bypass or drift failures.

`eslint-local-rules.test.js`

- Tests pure interfaces, directory interfaces, executable entrypoints, export
  naming, predicate names, JSDoc, class markers, and both source-root shapes.

`package.json`

- Template scripts and compatible ESLint development dependencies.
- `check` consists only of lint and the two test suites.

### Architecture docs

`docs/architecture/index.md`

- Routes agents and readers to the smallest relevant architecture document.

`docs/architecture/README.md`

- Provides the mental model for docs, registry, ESLint, and tests.

`docs/architecture/_status.md`

- Records the currently enforced baseline and destination adaptation points.

`docs/architecture/_decisions.md`

- Preserves the rationale for topology handling, conceptual structure, the
  single registry, strict permissions, and removal of the fitness checker.

`docs/architecture/principles.md`

- Defines conceptual simplicity, explicit composition, late extraction,
  real-constraint-first optimization, machine-legibility, and enforcement.

`docs/architecture/module-organization.md`

- Defines monorepo and single-package placement, workspace and module roles,
  slices, interfaces, composition, sharing, dependency direction, tests, and
  brownfield migration.

`docs/architecture/boundaries.md`

- Defines every canonical registry field and its generated import semantics.

`docs/architecture/javascript-conventions.md`

- Defines data-over-classes, filename/export alignment, instruction-shaped
  functions, predicate naming, JSDoc, and named exports.

`docs/architecture/test-conventions.md`

- Defines how to write and review tests so a failure can be understood from
  the name and the case itself.

`docs/architecture/eslint.md`

- Explains strict boundary generation, local rules, test behavior, resolution,
  framework exceptions, observable limits, and maintenance alignment.

### Boundary implementation

`eslint-boundaries/validateBoundaryConfig.mjs`

- Validates the compact registry schema, identities, exact provider forms,
  exception reasons, references, and acyclic workspace/module graphs.

`eslint-boundaries/createArchitectureBoundaryConfig.mjs`

- Translates the registry into plugin-native element descriptors, file
  descriptors, and dependency policies without implementing an import parser or
  resolver.

`examples/single-package/boundaries.config.mjs`

- Complete illustrative registry for one application package and `src/` root.

`examples/monorepo/boundaries.config.mjs`

- Complete illustrative registry with a deployable app shell, conceptual
  package, and justified generated-code exception.

### Local ESLint implementation

`eslint-local-rules/index.mjs`

- Exposes the repository-local ESLint plugin.

`eslint-local-rules/repo-js-rules.mjs`

- Implements the local source-shape rules used by the template.

`eslint-local-rules/shared.mjs`

- Holds shared filesystem, source-root, naming, and JSDoc helpers for those
  rules.

### Agent skills

`.agents/skills/adopt-architecture-template/SKILL.md`

- Guides evidence-based topology selection and greenfield or brownfield
  installation in a destination repository.

`.agents/skills/adopt-architecture-template/agents/openai.yaml`

- Provides the skill's user-facing metadata and invocation prompt.

`.agents/skills/maintain-architecture-boundaries/SKILL.md`

- Guides safe changes to structural identities, explicit permissions, docs,
  and tests after adoption.

`.agents/skills/maintain-architecture-boundaries/agents/openai.yaml`

- Provides the maintenance skill's user-facing metadata and invocation prompt.
