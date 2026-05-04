# Architecture Status

Current baseline:

- The architecture area is reusable and product-agnostic.
- The default source layout assumes production code lives under
  `apps/<name>/src/` and `packages/<name>/src/`.
- First-level folders inside a `src/` root are expected to name responsibility
  modules.
- Second-level folders inside a responsibility module are expected to name
  vertical slices or focused change paths.
- Vertical slices that implement bounded processes should prefer pass-shaped
  files that keep the conceptual flow visible before extracting lower-level
  helper files.
- Every production source directory should expose an explicit `index` interface.
- `index` files are pure explicit re-export surfaces.
- Executable entrypoints such as `main.js` or `main.ts` do not export values.
- JavaScript and TypeScript implementation files default to named exports.
- Non-trivial application functions should read like instruction sets that
  compose named operations, intermediate values, visible branches, and final
  results.
- Pure information should be represented as data rather than classes.
- Classes require an explicit `@statefulResource` or `@imperativeAdapter` JSDoc
  marker.
- The ESLint config enforces code-size budgets, import cycles, named exports,
  pure interfaces, function JSDoc, predicate boolean names, filename/export
  alignment, and class exceptions.
- The ESLint config registers `eslint-plugin-boundaries` with an empty
  `boundaries/elements` map. Destination repositories are expected to supply
  their own concrete boundary elements when they need ESLint-level boundary
  enforcement.
- The local ESLint rules have a reusable Node test suite.
- The architecture fitness script checks filesystem boundaries and relative
  import boundaries that are awkward to express as file-local lint rules.

Open adaptation points for destination repositories:

- whether the repository uses `apps/` and `packages/`, or different workspace
  roots
- whether production source always starts at `src/`
- which top-level source folders are valid composition exceptions
- which framework files require default exports
- which package subpaths count as public import surfaces
- which ESLint boundary elements and boundary rules apply to the destination
  repository
- which existing directories need transitional exceptions before full adoption
