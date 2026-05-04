# Module Organization

This document defines a product-agnostic default for organizing production code
inside packages and apps.

It applies to source trees and tests that verify those source trees.

## Default rule

- Each package or app that owns production code should keep that code under
  `src/`.
- First-level folders inside `src/` should name responsibility modules.
- Second-level folders inside a responsibility module should name vertical
  slices, use cases, or focused change paths.
- A vertical slice should own one behavior or change path that tends to move
  together.

## Workspace production root

A package or app boundary answers which workspace owns code.

`src/` answers where production code begins inside that workspace.

Keep workspace metadata, package manifests, build config, lint config, and
workspace-local docs at the workspace root rather than mixing them into `src/`.

## Responsibility modules

The first folder level inside `src/` should answer which capability,
responsibility area, adapter boundary, or ownership domain the code belongs to.

Use names that describe ownership.

Avoid top-level folders that primarily describe technical layers such as
`controllers`, `services`, `helpers`, `utils`, `models`, or `views`.

## Vertical slices

The second folder level should answer which concrete behavior, use case, or
change path the code implements.

A vertical slice may contain request handling, validation, views, data access,
tests, and slice-local helpers when those parts change together.

The point is not to make every slice identical. The point is to keep each change
path local.

When a responsibility module needs one stable public surface, prefer the
module's index interface as that public entrypoint and keep slice entrypoints
under `<module>/<slice>/index.*`.

Every directory that owns production code should expose an index interface.

When code imports an interface, prefer the clean public specifier for that
boundary instead of spelling the physical `index.*` path.

## Keep conceptual flows visible

When a vertical slice implements one bounded process, pass, workflow step,
command, or use case, prefer a primary pass-shaped file that maps directly to
that conceptual flow.

The primary file should keep the reader close to the runtime story: gather
inputs, derive intermediate values, branch on named predicates, invoke the next
operation, and return the result.

Do not split the primary pass into lower-level responsibility files just because
the pass has multiple operations.

Extract a sub-operation only when it is independently meaningful, reused under
current pressure, or imperative enough to hide behind a small boundary.

## Narrow composition exceptions

Some source roots need a narrow composition folder such as `src/app/` for
runtime wiring, provider setup, route composition, or shell assembly.

That folder should compose public module interfaces.

It should not become the home for concrete behavior.

Frontend applications may also need a narrow shared UI boundary such as
`src/components/` when UI components are genuinely reused by more than one
responsibility module or slice.

Move UI into a shared component boundary only after reuse is concrete.

## Keep interface files pure

Treat `index.js`, `index.ts`, and sibling index files as module interfaces.

An index file should only re-export explicit named values from sibling
implementation files or child entrypoints.

Do not use wildcard re-exports.

Do not re-export implementation files that no external caller actually uses.

List the exported names that the folder intentionally exposes.

Do not define constants, functions, classes, boot logic, or side effects inside
index files.

## Keep executable entrypoints separate from interfaces

Executable files such as `main.js`, `main.ts`, `server.js`, or process boot
files should focus on startup and wiring.

Do not also use executable entrypoints as public import surfaces.

Prefer a separate index interface for importable values.

## Keep shared code narrow

`shared/` is allowed only when the code has one clear owner and is already used
by multiple slices inside that owner.

Do not create broad repository-level dumping grounds named `shared`, `common`,
`utils`, `helpers`, `base`, `core`, or `platform` unless the code inside has one
explicit responsibility boundary.

If only one slice needs a helper, keep the helper in that slice.

## Keep dependencies one-way

Dependencies between responsibility modules should stay one-way and explicit.

Do not create cycles between modules.

If one module needs another module, depend on that module's public interface
instead of importing deep implementation files.

If the dependency crosses workspace boundaries, use the destination workspace's
package name or documented public subpath instead of a relative traversal into
another workspace.

Composition folders may join multiple modules because composition is their
responsibility.

Slice implementations should not import their parent module index. That creates
an avoidable loop between implementation and public interface.

## Keep runtime shells thin

If a repository has runtime shell folders, those folders should own
runtime-specific wiring, composition, and environment entrypoints.

Runtime shells should not replace responsibility modules as the primary home for
business-owned code.

Thin runtime entrypoints may live at the `src/` root when they only compose
runtime wiring.

## Keep tests close to ownership

Put tests next to the relevant slice or module when practical.

Prefer the narrowest verification scope that proves the changed behavior.

If a tool requires a separate tests directory, mirror the same module and slice
shape there.

## Placement heuristic

When deciding where new code belongs, ask these questions in order:

1. Which package or app owns this code?
2. Is this production code that belongs under `src/`, or workspace-root
   metadata, config, tooling, or docs?
3. Which responsibility module owns this behavior?
4. Which vertical slice matches the concrete behavior or change path?
5. What is the primary conceptual flow inside this slice?
6. Which file lets a reader understand that flow without opening every helper?
7. Are proposed helper files preserving the flow, or scattering it?
8. Is this code really shared by multiple slices in the same responsibility
   module?
9. Is this runtime wiring rather than business-owned code?
10. Am I extracting this because of repeated evidence, or only because the code
   looks similar?
11. Am I restructuring for a current constraint, or for a speculative future
    one?

If code is not already shared by multiple slices in the same owner, keep it in
the slice.

If code is runtime wiring, keep it in the runtime shell or composition boundary
and have it compose public module interfaces instead of holding concrete
behavior.

If extraction or restructuring is speculative, delay it.
