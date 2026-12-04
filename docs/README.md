---
type: Overview
title: Docs Overview
description: Human entrypoint for the repository docs tree, explaining what this documentation area is for and how to approach it.
tags:
  - docs
  - overview
  - mental-model
  - entrypoint
---

# Docs Overview

This repository documents an architecture template for JavaScript and TypeScript
projects, the workflow for maintaining its documentation, and the scenarios used
to verify the [homelab](DICTIONARY.md#homelab).

The architecture area explains how to map concepts to workspaces and modules,
declare permitted dependencies, and enforce them with ESLint. Start with the
[architecture overview](architecture/README.md).

The process area explains how to find relevant docs, resolve missing context,
and keep documentation aligned with the repository. Start with the
[process overview](process/README.md).

The [homelab scenario catalog](homelab-scenarios.md) records what each
rehearsal proves and where to find the operator’s evidence. Its companion
[plan](../PLAN.homelab.md) contains the runbooks, and the
[checkpoint](../PROGRESS.homelab.md) identifies each target’s accepted
release, the disk retained for the next rehearsal, and the next action.

The two areas and the catalog belong to the [OKF v0.2 bundle](DICTIONARY.md#okf-bundle).
The [root index](index.md) leads to shared resources and the area indexes.
Descriptions, reading conditions, and tags let readers select a topic before
opening it. Concept frontmatter supplies the descriptions and tags used in
indexes under the [metadata ownership rules](process/docs-system.md#metadata-ownership).

Indexes own navigation; READMEs explain the mental model. Status documents
describe current reality, decision documents retain rationale, topic documents
own focused rules, and the [Dictionary](DICTIONARY.md) owns terminology.
Optional adjacent file-specific docs remain outside the global routing tree.

For Obsidian, open `docs/` as an existing vault. In **Settings → Files and
links**, disable **Use Wikilinks** and set **New link format** to **Relative path
to file**. Use ordinary Markdown links with explicit file destinations. The
repository root is an alternative vault location when co-located docs elsewhere
should be visible; the OKF boundary remains `docs/`. Personal `.obsidian/`
configuration is ignored in either location. A Markdown editor or GitHub works
without Obsidian or community plugins. See Obsidian's
[link formats](https://help.obsidian.md/links) and
[settings](https://help.obsidian.md/settings).
