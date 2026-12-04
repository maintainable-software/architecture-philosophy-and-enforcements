---
type: Status
title: Docs Status
description: Current state of the docs system, including what is already in place and which parts remain unsettled.
tags:
  - docs
  - status
  - current-state
  - gaps
---

# Docs Status

The [root index](index.md) routes to two areas. The
[architecture status](architecture/_status.md) records the current enforcement
baseline and the choices each adopting repository makes. The
[process status](process/_status.md) records the active documentation workflow.
Both areas use the [repository dictionary](DICTIONARY.md). The root index also
links directly to the [homelab scenario catalog](homelab-scenarios.md), which
records pass conditions, observed results and evidence locations.

The bundle declares OKF v0.2 in the root index. Each area maintains an
`index.md` with reading conditions and a `README.md` for orientation. Index
entries use descriptions and tags from concept frontmatter.

The documentation CI checks metadata, index coverage, and local links on
pushes and pull requests. Obsidian compatibility is checked statically.
