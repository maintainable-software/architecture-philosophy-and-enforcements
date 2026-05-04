# Architecture Overview

This area defines reusable architecture philosophy and mechanical enforcement
for repositories that want small, explicit, agent-friendly code.

It is product-agnostic. It should not describe product scope, business
capabilities, user-facing surfaces, deployment topology, or runtime-specific stack
choices.

Read [principles.md](principles.md) for the durable philosophy.

Read [module-organization.md](module-organization.md) when deciding where source
code should live or how module boundaries should work.

Read [javascript-conventions.md](javascript-conventions.md) when shaping
JavaScript or TypeScript files.

Read [eslint.md](eslint.md) when changing lint rules or local ESLint rules.

Read [fitness-functions.md](fitness-functions.md) when changing architecture
checks that operate across the filesystem or import graph.

The intended model is:

- docs define the architecture
- ESLint enforces file-local and AST-local rules
- architecture fitness functions enforce repository-shape and import-boundary
  rules
- destination repositories document any product-specific or framework-specific
  exceptions in their own architecture docs
