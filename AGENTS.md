## Repo Rules

### Architecture Philosophy And Enforcements

- When a task affects source layout, workspace or module boundaries, dependency
  direction, implementation conventions, or ESLint enforcement, read
  `docs/architecture/_index.md` and route to the smallest sufficient documents.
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
