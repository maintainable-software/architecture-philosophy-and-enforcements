# Architecture

Architecture docs define product-agnostic source organization, dependency
boundaries, implementation conventions, and mechanical enforcement.

## Documents

- [Architecture Overview](README.md) — Mental model for the architecture layer and the relationship between docs, the canonical boundary registry, ESLint, and tests.
  **Read when:** You need orientation before reading focused architecture rules.
  **Tags:** architecture, overview, mental-model

- [Architecture Status](_status.md) — Current enforced baseline and repository-specific adaptation points.
  **Read when:** You need the present-state architecture model or adoption status.
  **Tags:** architecture, status, baseline, adaptation

- [Architecture Decisions](_decisions.md) — Rationale for conceptual boundaries, topology handling, one executable registry, and ESLint-based enforcement.
  **Read when:** You need to understand why the architecture model has this shape.
  **Tags:** architecture, decisions, rationale

- [Architecture Principles](principles.md) — Principles for conceptual simplicity, explicit composition, late extraction, real-constraint-first optimization, and machine-legible code.
  **Read when:** The task depends on a product data model or changes architecture philosophy or responsibility boundaries.
  **Tags:** architecture, principles, simplicity, boundaries

- [Module Organization](module-organization.md) — Rules for monorepo and single-package layouts, conceptual workspaces, first-level modules, vertical slices, interfaces, composition, technical exceptions, and tests.
  **Read when:** The task affects repository topology, source layout, workspaces, module placement, public interfaces, shared code, or test placement.
  **Tags:** architecture, modules, source-layout, topology, concepts

- [Boundary Registry](boundaries.md) — Canonical registry schema and rules for workspace, module, composition, external, core, and test dependencies.
  **Read when:** The task changes `boundaries.config.mjs`, dependency permissions, workspace or module graphs, source roots, or technical exceptions.
  **Tags:** architecture, boundaries, dependencies, registry

- [JavaScript And TypeScript Conventions](javascript-conventions.md) — Conventions for data modeling, class exceptions, filename/export alignment, instruction-shaped functions, boolean names, JSDoc, and exports.
  **Read when:** The task affects JavaScript or TypeScript source shape.
  **Tags:** architecture, javascript, typescript, naming, jsdoc

- [Test Writing Conventions](test-conventions.md) — Five conventions for writing tests that explain a failure through their names, setup, actions, and assertions.
  **Read when:** Writing or reviewing unit, integration, end-to-end, or tooling tests.
  **Tags:** architecture, testing, test-design

- [ESLint Enforcement](eslint.md) — ESLint boundary translation, strict coverage, local rules, resolution, tests, limits, and exception policy.
  **Read when:** The task changes ESLint, the boundary translator or validator, local rules, resolvers, import forms, or lint exceptions.
  **Tags:** architecture, eslint, lint, enforcement
