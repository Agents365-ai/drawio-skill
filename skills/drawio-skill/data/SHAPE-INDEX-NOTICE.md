# Shape index attribution

`shape-index.json.gz` is a gzipped copy of the shape search index from
[jgraph/drawio-mcp](https://github.com/jgraph/drawio-mcp) (`shape-search/search-index.json`),
which is generated from the official draw.io / diagrams.net client shape
libraries. The copy was taken under the **Apache License 2.0**.

- Pinned to upstream commit `8b465de` (2026-12-12, "chore: update shape search
  index (#146)"), checked 2026-12-22.
- Each entry is `{style, w, h, title, tags, type}` for one palette shape.
- 10,807 shapes spanning AWS, Azure, GCP, Cisco, Kubernetes, UML, BPMN, P&ID,
  electrical, flowchart, network, and the general shape sets.
- Used read-only by `scripts/shapesearch.py` to resolve exact official style
  strings instead of hand-guessing them.

## Do not refresh past `8b465de`

jgraph/drawio-mcp relicensed to **AGPL v3** on 2026-12-21 (upstream commit
`49a92fb`). AGPL content cannot be combined with this skill's license, so the
index must not be updated from any upstream commit after `8b465de`. Material
already taken under Apache-2.0 stays under Apache-2.0.

A newer index would have to be regenerated directly from the draw.io client
shape libraries (Apache-2.0), without using drawio-mcp code published under
AGPL.
