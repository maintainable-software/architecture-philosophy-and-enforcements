# Architecture Decisions

## Architecture Rules Need Their Own Area

Architecture rules are not the same thing as product truth or documentation
workflow.

Keeping them in `docs/architecture/` makes the area responsible for source-code
organization, implementation boundaries, dependency direction, and enforcement
rules without mixing those concerns into product docs or process docs.

## Philosophy, Organization, Language Conventions, And Enforcement Stay Separate

The architecture area separates:

- principles
- module organization
- JavaScript and TypeScript conventions
- ESLint enforcement
- architecture fitness functions

These concerns interact, but they are not the same concern.

Principles explain why the rules exist.

Module organization defines where code should live and how boundaries compose.

JavaScript and TypeScript conventions define source-file shape and naming.

ESLint handles file-local and AST-local enforcement.

Architecture fitness functions handle repository-wide shape and import-boundary
checks.

Tests for local ESLint rules stay with the template because those rules are
executable architecture. A rule that is reusable enough to ship in the template
should also carry reusable proof for its expected behavior.

## Conceptual Flow Should Stay Visible

Conceptual simplicity does not require splitting every named operation into its
own file.

When a file owns one bounded pass, command, workflow step, or use case, the file
should make that flow easy to read before lower-level helper extraction.

Pass-shaped files and instruction-shaped functions preserve the reader's view of
the concept. Lower-level helpers should clarify individual instructions, not
scatter the main story.

## Mechanical Checks Should Match The Docs

Architecture rules that can be checked mechanically should have an enforcement
surface.

The docs remain the canonical explanation. ESLint and fitness functions are the
repeatable proof that code still follows the documented shape.

When a mechanical rule changes, the relevant architecture doc should change in
the same commit.

## Defaults Should Be Strict And Configurable

Reusable templates should provide strict defaults because weak defaults do not
teach the intended architecture.

Destination repositories should adapt the configuration explicitly when their
real architecture differs.

That keeps exceptions visible and prevents product-specific shortcuts from
silently weakening the reusable model.

## Boundary Element Maps Belong To Destination Repositories

The template registers `eslint-plugin-boundaries` because boundary checking is a
reusable enforcement mechanism.

The template does not define concrete boundary elements because those elements
depend on the destination repository's real source layout, runtime shape,
package names, and public import surfaces.

Keeping the default `boundaries/elements` map empty makes the extension point
visible without smuggling product-specific architecture into the reusable
baseline.
