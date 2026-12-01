---
type: Decision Record
title: Docs Decisions
description: Explains the key choices behind the current docs structure and why routing, mental-model, and status information are split across different files.
tags:
  - docs
  - decisions
  - rationale
  - tradeoffs
---

# Docs Decisions

## Indexes Own Routing

The architecture area previously used `_index.md` for navigation. Its
`index.md` now follows the same linked-list convention as the process area,
so both can be discovered from the shared root index.

## `README.md` Owns The Mental Model

Each docs folder now uses `README.md` as the human entrypoint. This makes the file name familiar and predictable without overloading it with routing duties.

## `_status.md` And `_decisions.md` Are Special-Purpose Docs

Current-state information and rationale change at different rates and for different reasons. Keeping them out of `README.md` reduces drift and makes it clearer where to update the truth.

## Adopt OKF v0.2 And Obsidian-Compatible Links

The global bundle is `docs/`. Each area has its own `index.md` so standard
Markdown readers can follow a link from the root to the relevant architecture
or process topics. Concept documents carry frontmatter and the root index
declares version `0.2`.

Frontmatter owns concept metadata. Descriptions and tags are deliberately
projected into indexes so agents can select documents before opening them;
reading conditions remain curated by the index. Child-area metadata stays in
the parent index because nested indexes have no frontmatter. These are distinct
ownership responsibilities, not a new knowledge-ownership tracking system.

File-relative Markdown links support GitHub and Obsidian without plugins.
Co-located docs keep their locations and adjacency discovery outside the global
routing tree. Status docs, decision docs, and Git history continue to record
reality and rationale; optional OKF tracking fields and `log.md` add no needed
responsibility in this migration.
