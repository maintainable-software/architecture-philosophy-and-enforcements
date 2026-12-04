---
okf_version: "0.2"
---

# Docs

Start here to discover global documentation.

## Documentation Resources

- [Docs Overview](README.md) — Human entrypoint for the repository docs tree, explaining what this documentation area is for and how to approach it.
  **Read when:** You need the mental model for the repository's documentation system rather than just the routing metadata.
  **Tags:** docs, overview, mental-model, entrypoint

- [Docs Status](_status.md) — Current state of the docs system, including what is already in place and which parts remain unsettled.
  **Read when:** You need the present state of the docs workflow, known gaps, or open questions.
  **Tags:** docs, status, current-state, gaps

- [Docs Decisions](_decisions.md) — Explains the key choices behind the current docs structure and why routing, mental-model, and status information are split across different files.
  **Read when:** You need rationale for the current docs model or want to understand why these file roles exist.
  **Tags:** docs, decisions, rationale, tradeoffs

- [Dictionary](DICTIONARY.md) — Canonical definitions for the repository terminology used by this repository's own `docs/` tree.
  **Read when:** The task depends on repository terminology, term consistency, ambiguous repository language, or docs changes that may introduce, rename, redefine, or remove important terms.
  **Tags:** docs, dictionary, terminology, glossary, repository-language

## Homelab

- [Homelab Infrastructure Scenario Catalog](homelab-scenarios.md) — Preparation, pass conditions, and evidence for homelab infrastructure tests and persistent counter rehearsals.
  **Read when:** Checking homelab acceptance evidence, preparing a repeat rehearsal, verifying SQLite recovery after disk loss, or looking up the live counter handover and the isolated two-job or historical one-job restores.
  **Tags:** homelab, infrastructure, acceptance, recovery

## Areas

- [Architecture](architecture/index.md) — Conceptual source organization, explicit dependency boundaries, JavaScript and TypeScript conventions, test writing, and ESLint enforcement.
  **Read when:** Writing or reviewing tests, or when a task depends on a product data model or affects repository topology, source layout, workspaces, modules, dependency direction, implementation conventions, or enforcement.
  **Tags:** architecture, modules, boundaries, eslint, topology, testing

- [Process](process/index.md) — Repository-wide conventions for docs routing, maintenance, demand-driven context sufficiency and curation, and the split between global indexed docs and optional co-located docs.
  **Read when:** The task changes documentation workflow, repository instructions, indexing conventions, how agents discover or maintain docs, how missing task context is identified, clarified, and curated, or how shared agent skills are synchronized.
  **Tags:** docs, process, routing, maintenance, agent-workflow, context-gaps
