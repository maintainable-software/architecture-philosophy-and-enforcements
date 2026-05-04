# Architecture Philosophy And Enforcements Template

Template version: 1.0.0

- [What This Template Is For](#what-this-template-is-for)
- [Dependency](#dependency)
- [How To Set Up](#how-to-set-up)
- [How To Use This Workflow](#how-to-use-this-workflow)
- [Technical Documentation](#technical-documentation)

## What This Template Is For

This template gives a repository a reusable architecture philosophy plus
mechanical checks that keep source code small, explicit, and easy for humans and
agents to change.

It is intentionally product-agnostic. It does not define a product model,
business workflow, user-facing surface, runtime stack, or deployment shape.

It provides:

- reusable architecture principles
- default module-organization rules
- JavaScript and TypeScript implementation conventions
- ESLint rules for small files, pure interfaces, named exports, JSDoc, and
  class exceptions
- an empty `eslint-plugin-boundaries` map that destination repositories can fill
  with their own boundary elements
- architecture fitness functions for filesystem and import-boundary checks

## Dependency

This template depends on the
`docs-driven-development-template`.

Install that template first. This template assumes the destination repository
already has the indexed `docs/` system, `AGENTS.md` docs workflow rules, and the
Codex skills that route and maintain global documentation.

This repository is an additive layer. It contributes architecture docs and
enforcement files that should be merged into a repository that already follows
the docs-driven documentation workflow.

## How To Set Up

Recommended target layout after both templates are installed:

```text
<repo>/
  AGENTS.md
  architecture-fitness.config.mjs
  eslint.config.mjs
  eslint-local-rules/
  scripts/check-architecture-fitness.mjs
  docs/
    architecture/
```

Setup steps:

1. Install `docs-driven-development-template` in the destination repository.
2. Copy `docs/architecture/` into the destination repository.
3. Add an `Architecture` area entry to the destination repository's
   `docs/_index.md`.
4. Merge the architecture rules from this template's `AGENTS.md` into the
   destination repository's `AGENTS.md`.
5. Copy `eslint.config.mjs`, `eslint-local-rules/`,
   `architecture-fitness.config.mjs`, and
   `scripts/check-architecture-fitness.mjs`.
6. Merge the scripts and dev dependencies from this template's `package.json`
   into the destination repository's package manifest.
7. Run `npm install` or adapt the dependency names to the repository's package
   manager.

Suggested `docs/_index.md` area entry:

```markdown
### Architecture
- Path: `docs/architecture/_index.md`
- Summary: Product-agnostic architecture principles, module-organization rules,
  JavaScript and TypeScript conventions, ESLint enforcement, and architecture
  fitness functions.
- Read when: The task affects source layout, module boundaries, dependency
  direction, architecture rules, implementation conventions, or mechanical
  enforcement.
- Tags: architecture, codebase, modules, boundaries, eslint, fitness-functions
```

## How To Use This Workflow

Use the docs first and the checks second.

The docs define the intended architecture. The ESLint rules and fitness
functions enforce the parts that can be checked mechanically.

Default commands:

```sh
npm run lint
npm run test
npm run architecture:check
npm run check
```

The defaults assume production source lives under workspace roots such as:

```text
apps/<name>/src/
packages/<name>/src/
```

If the destination repository uses a different layout, update
`architecture-fitness.config.mjs` and the `files` globs in `eslint.config.mjs`
before treating failures as meaningful.

## Technical Documentation

This section describes the full structure of the current repository and how the
template is wired.

Rules for this root `README.md`:

- there should be a Table of Contents directly under the `h1`, without its own
  headline
- the top Table of Contents should include only this document's top-level `h2`
  sections
- the Table of Contents should not list any subheadings from within Technical
  Documentation
- the Technical Documentation section should describe the structure in depth and
  cover the intention of every file

### High-Level Structure

The repository has three layers:

1. Architecture docs in `docs/architecture/`
2. Agent activation rules in `AGENTS.md`
3. Mechanical enforcement in ESLint and `scripts/check-architecture-fitness.mjs`

The intended split is:

- `docs/architecture/` defines the reusable architecture model
- `AGENTS.md` makes the architecture docs part of the agent workflow
- `eslint.config.mjs` and `eslint-local-rules/` enforce JavaScript and
  TypeScript code-shape rules
- `eslint-local-rules.test.js` verifies the reusable local ESLint rules
- `scripts/check-architecture-fitness.mjs` checks filesystem and import
  boundaries that are easier to express outside file-local ESLint rules

### File Inventory And Intent

`AGENTS.md`

- Additive repository-rule fragment.
- Instructs agents to read architecture docs when tasks affect code structure,
  module boundaries, dependency direction, or enforcement files.
- Assumes the destination repository already uses the docs workflow from the
  docs-driven template.

`docs/architecture/_index.md`

- Routing file for architecture docs.
- Defines when each architecture document should be read.

`docs/architecture/README.md`

- Human mental-model entrypoint for the architecture area.
- Explains how philosophy, conventions, and checks relate to each other.

`docs/architecture/_status.md`

- Present-state document for the template architecture baseline.
- Records which defaults are active and what consumers should adapt.

`docs/architecture/_decisions.md`

- Rationale document for the architecture area.
- Explains why principles, module organization, implementation conventions, and
  enforcement docs are separate.

`docs/architecture/principles.md`

- Product-agnostic architecture philosophy.
- Defines conceptual simplicity, top-level composition, late extraction, and
  real-constraint-first optimization.

`docs/architecture/module-organization.md`

- Default source-tree and module-boundary rules.
- Defines `src/` roots, responsibility modules, vertical slices, pure
  interfaces, executable entrypoint separation, shared-code limits, and
  dependency direction.
- Defines pass-shaped files as the default way to keep a bounded process,
  command, workflow step, or use case close to its conceptual flow.

`docs/architecture/javascript-conventions.md`

- JavaScript and TypeScript implementation conventions.
- Defines data-over-classes, filename/export alignment, boolean naming, JSDoc,
  and named-export defaults.
- Defines instruction-shaped functions for non-trivial application code and
  lowest-level exceptions for simple imperative operations.

`docs/architecture/eslint.md`

- Explains what the provided ESLint config enforces and why.
- Defines how to keep lint rules aligned with architecture docs.
- Documents the empty `eslint-plugin-boundaries` element map that destination
  repositories should populate when they need concrete ESLint boundary checks.

`docs/architecture/fitness-functions.md`

- Explains the architecture fitness checks.
- Defines what the checker verifies and how consumers should adapt its config.

`architecture-fitness.config.mjs`

- Configuration file for the architecture fitness script.
- Lets each repository adapt workspace roots, source-root names, file
  extensions, and allowed composition folders without editing the checker.

`eslint.config.mjs`

- Flat ESLint config for JavaScript and TypeScript repositories.
- Wires generic import rules and local architecture rules.
- Registers `eslint-plugin-boundaries` with an empty `boundaries/elements` map
  so destination repositories can add their own concrete boundary model.

`eslint-local-rules/index.mjs`

- Exposes the local ESLint plugin.

`eslint-local-rules/repo-js-rules.mjs`

- Local ESLint rules for pure `index` files, required directory interfaces,
  executable-only `main` files, primary export naming, predicate booleans,
  JSDoc on module-scope functions, and explicit class exceptions.

`eslint-local-rules/shared.mjs`

- Shared helper functions for the local ESLint rules.

`eslint-local-rules.test.js`

- Node test suite for the reusable local ESLint rules.
- Verifies pure index interfaces, required directory interfaces, executable-only
  `main` files, primary export naming, predicate boolean names, function JSDoc,
  and class exception markers.

`scripts/check-architecture-fitness.mjs`

- Product-agnostic architecture fitness checker.
- Scans source roots and import specifiers for boundary violations that are
  awkward to express as file-local lint rules.

`package.json`

- Template package manifest.
- Documents the scripts and development dependencies that should be merged into
  a destination repository.
