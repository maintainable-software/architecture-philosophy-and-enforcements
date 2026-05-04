# ESLint Enforcement

The provided ESLint config exists to keep source code inside small, legible
working sets.

The rules are not style preferences. They are machine-enforced guardrails for
files, functions, exports, and module interfaces.

## Rule intent

- `max-lines` keeps files small enough to reason about without dragging
  unrelated behavior into the same context.
- `max-lines-per-function` keeps function behavior locally understandable.
- `max-params` avoids wide call surfaces that are brittle to refactor.
- `max-statements` pushes functions toward one job.
- `import/no-cycle` blocks circular dependencies that blur ownership.
- `import/no-default-export` keeps imports searchable and renameable.
- `eslint-plugin-boundaries` is registered with an empty `boundaries/elements`
  map so destination repositories can add concrete boundary elements without
  changing the template shape.
- `local/index-reexports-only` keeps every index file a pure explicit interface.
- `local/require-directory-index` requires each production source directory to
  expose an index interface.
- `local/main-no-exports` keeps executable entrypoints separate from import
  surfaces.
- `local/primary-export-name` keeps single-purpose files aligned with their
  primary exported entity.
- `local/predicate-boolean-names` keeps boolean meaning obvious at call sites.
- `local/require-function-jsdoc` requires module-scope named functions to carry
  JSDoc.
- `local/no-classes-for-data` reserves classes for stateful resources and
  imperative adapters.

## Test exceptions

The file-size and function-size budgets are disabled for `*.test.*` and
`*.spec.*` files.

Tests still need to be readable, but test setup and test helpers often need a
different shape from production code.

## Framework exceptions

Some frameworks require default exports in specific files.

Do not weaken the repository-wide default-export rule globally.

Add narrow file-specific exceptions in `eslint.config.mjs` and document the
reason in the destination repository's architecture docs.

## Boundary map adaptation

The template does not define product-specific, runtime-specific, or
framework-specific boundary elements.

`eslint.config.mjs` intentionally leaves `boundaries/elements` empty.

Destination repositories that want ESLint-level boundary checking should add
their own element map and boundary rules in their repository-local architecture
docs and config.

## Maintenance rule

Keep ESLint and the architecture docs in sync.

When a lint rule changes, update the relevant architecture doc in the same
change.

When a destination repository's source layout differs from the default
`apps/*/src` and `packages/*/src` shape, update both:

- `eslint.config.mjs`
- `architecture-fitness.config.mjs`
