# Architecture Principles

These principles constrain code, docs, and enforcement rules.

## Conceptual simplicity beats technical convenience

Simplicity means distinct concerns are not braided together behind one boundary.

Do not treat familiarity, proximity, or compact implementation as simplicity.

Preserve clear responsibility boundaries even when combining concerns would be
technically convenient.

## Compose distinct parts at the top level

Distinct parts should be joined by explicit composition rather than hidden
behind a broad mixed responsibility.

Composition belongs at the boundary where the reader expects multiple parts to
come together.

## One boundary should own one concept

Each module, directory, package, function, class, focused document, or automated
check should own one concept, role, task, or dimension.

Do not merge distinct responsibilities because they happen in sequence, share a
workflow, use the same tool, or are easy to explain together.

## Prefer late extraction over early abstraction

Create shared abstractions only after repeated concrete use proves that the
behavior is truly shared and has one clear owner.

Surface similarity is not enough.

Small local duplication is acceptable when it preserves ownership, narrows
context, and reduces blast radius.

## Optimize only for real constraints

Do not distort module boundaries, runtime shape, data flow, or ownership for
speculative scale or performance concerns.

Performance-motivated structure needs a real bottleneck, measured cost, or
already-documented constraint.

Until then, optimize for clarity, reversibility, and narrow ownership.

## Source should stay machine-legible

Agentic development works better when files are small, imports are explicit,
interfaces are searchable, and dependency direction is mechanically visible.

Architecture rules should preserve local reasoning.

The reader should be able to understand what a file owns, what it exports, and
which boundary it depends on without reconstructing hidden conventions.

## Enforcement is part of the architecture

Review-only architecture rules drift.

Rules that can be checked mechanically should be checked by ESLint or by an
architecture fitness function.

Mechanical checks should explain and reinforce the documented architecture
rather than becoming a second undocumented rulebook.
