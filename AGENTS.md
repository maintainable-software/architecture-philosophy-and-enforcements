## Repo Rules

### Architecture Philosophy And Enforcements

* When a task affects source layout, module boundaries, dependency direction,
  implementation conventions, ESLint rules, or architecture fitness functions,
  read `docs/architecture/_index.md` and route to the smallest sufficient
  architecture docs.
* Follow the architecture principles, module organization rules, JavaScript and
  TypeScript conventions, ESLint model, and fitness-function model defined under
  `docs/architecture/`.
* Keep architecture docs and enforcement files aligned. If a rule changes in
  `eslint.config.mjs`, `eslint-local-rules/`, `architecture-fitness.config.mjs`,
  or `scripts/check-architecture-fitness.mjs`, update the relevant
  `docs/architecture/` file in the same change.
* Do not add product-specific, runtime-specific, or framework-specific
  exceptions to the generic architecture rules unless the destination
  repository documents that exception in its own architecture docs.
* Prefer repository-local adaptation through `architecture-fitness.config.mjs`
  and explicit ESLint allow lists over weakening the reusable default rules.
