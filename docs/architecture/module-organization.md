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

Composition folders may join multiple modules because composition is their
responsibility.

Slice implementations should not import their parent module index. That creates
an avoidable loop between implementation and public interface.

## Keep tests close to ownership

Put tests next to the relevant slice or module when practical.

Prefer the narrowest verification scope that proves the changed behavior.

If a tool requires a separate tests directory, mirror the same module and slice
shape there.
