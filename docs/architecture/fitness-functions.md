# Architecture Fitness Functions

Architecture fitness functions are automated checks that verify architecture
shape rather than product behavior.

They complement ESLint.

ESLint is best for file-local and AST-local rules. The fitness checker is best
for repository-shape and import-boundary rules.

## Provided checker

The template provides:

```text
scripts/check-architecture-fitness.mjs
architecture-fitness.config.mjs
```

Run it with:

```sh
npm run architecture:check
```

## Checks

The checker verifies:

- workspace source roots under configured workspace roots
- blocked top-level source folders such as `services`, `controllers`, `utils`,
  `helpers`, `models`, and `views`
- production source directories exposing an index interface
- index files containing only explicit named re-exports
- executable entrypoints not exporting values
- relative imports not crossing workspace boundaries
- relative imports not crossing responsibility-module boundaries outside
  configured composition folders
- slice implementation files not importing their parent module index

## Configuration

Use `architecture-fitness.config.mjs` to adapt the defaults.

Typical adaptation points:

- workspace root names
- source-root folder name
- production file extensions
- test file pattern
- index file names
- executable entrypoint file names
- composition folder names
- blocked root folder names

Do not edit the checker for ordinary repository adaptation. Prefer config first.

## Adoption in existing repositories

Existing repositories may fail many checks on first adoption.

Do not weaken the defaults just to make the first run pass.

Instead:

- document which checks reflect the intended architecture
- fix violations that are cheap and low-risk
- add narrow transitional exceptions only when the repository needs time to
  migrate
- remove transitional exceptions as the source tree normalizes
