# Architecture

Architecture docs define product-agnostic source organization, implementation
conventions, and mechanical enforcement rules.

## Documents

### Architecture Overview
- Path: `docs/architecture/README.md`
- Summary: Human entrypoint for the architecture area, explaining how the
  principles, conventions, ESLint rules, and fitness functions fit together.
- Read when: You need the mental model for this architecture layer before
  reading focused rules.
- Tags: architecture, overview, mental-model

### Architecture Status
- Path: `docs/architecture/_status.md`
- Summary: Current baseline for the reusable architecture rules and which parts
  destination repositories should adapt.
- Read when: You need the present-state view of the architecture template,
  current assumptions, or open adaptation points.
- Tags: architecture, status, baseline, adaptation

### Architecture Decisions
- Path: `docs/architecture/_decisions.md`
- Summary: Rationale for splitting architecture principles, module
  organization, implementation conventions, ESLint, and fitness functions.
- Read when: You need to understand why the architecture area and enforcement
  model are shaped this way.
- Tags: architecture, decisions, rationale

### Architecture Principles
- Path: `docs/architecture/principles.md`
- Summary: Product-agnostic principles for conceptual simplicity, top-level
  composition, late extraction, real-constraint-first optimization, and
  machine-legible code.
- Read when: The task affects architecture philosophy, responsibility
  boundaries, abstraction timing, or tradeoffs between convenience and clarity.
- Tags: architecture, principles, simplicity, boundaries

### Module Organization
- Path: `docs/architecture/module-organization.md`
- Summary: Default source-tree rules for workspace `src/` roots,
  responsibility modules, vertical slices, pure interface files, executable
  entrypoints, shared-code limits, dependency direction, pass-shaped files, and
  tests.
- Read when: The task affects source layout, package or app organization,
  module boundaries, import direction, shared code placement, or test placement.
- Tags: architecture, modules, source-layout, dependencies

### JavaScript And TypeScript Conventions
- Path: `docs/architecture/javascript-conventions.md`
- Summary: Implementation conventions for data modeling, class exceptions,
  filename/export alignment, instruction-shaped functions, boolean names,
  JSDoc, and named exports.
- Read when: The task affects JavaScript or TypeScript source shape, exported
  entity naming, function composition style, classes, booleans, JSDoc, or
  import/search ergonomics.
- Tags: architecture, javascript, typescript, naming, jsdoc

### ESLint Enforcement
- Path: `docs/architecture/eslint.md`
- Summary: Explains the provided ESLint model, local rules, and how lint rules
  map back to architecture principles.
- Read when: The task changes ESLint rules, local lint rules, import rules,
  code-size budgets, named-export policy, or lint exceptions.
- Tags: architecture, eslint, lint, enforcement

### Architecture Fitness Functions
- Path: `docs/architecture/fitness-functions.md`
- Summary: Defines the architecture fitness checks for source roots, directory
  interfaces, pure index files, executable entrypoints, blocked layer buckets,
  and relative import boundaries.
- Read when: The task changes architecture-fitness checks, source-root config,
  module boundary validation, or import-boundary validation.
- Tags: architecture, fitness-functions, checks, boundaries
