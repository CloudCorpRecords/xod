# Recipes — the techniques, written for strangers

Every recipe here was paid for by a real failure on the TreeWorld proving
ground. Each one names the registry entries (in `../registry/TOOLS-REGISTRY.md`)
that carry the full evidence: captures, read-backs, measurements. If a recipe
and the registry ever disagree, the registry wins — file an issue (see
`../docs/ITERATION-PROTOCOL.md`).

| Recipe | What it saves you from | Registry |
|---|---|---|
| [blueprint-dsl-cheatsheet.md](blueprint-dsl-cheatsheet.md) | Hours of grammar guessing in the Blueprint DSL: the `(else ...)` rule, the save/load dialect pack, AnimBP scopes, UMG traps | C1–C6, K (UMG entries) |
| [placement-physics-streaming.md](placement-physics-streaming.md) | Floating props, inert physics, pawns falling through streamed floors, invisible WP cells | D1–D6, D10, D11, B3, B4 |
| [characters.md](characters.md) | Headless bodies, floating heads, guns offset from hands, T-pose heroes, shuffled component templates | B5–B7, L1–L3, L7, L8 |
| [world-systems.md](world-systems.md) | Half-rendered lakes, skies destroyed by a warm sun, save systems that don't round-trip | F1, J1, L5 |
| [pcg-and-terrain.md](pcg-and-terrain.md) | PCG graphs that generate nothing, "floating" scatter that isn't, terrain with a 166 m cliff baked in | G1–G3, D7–D9, D12 |
| [verification-and-filming.md](verification-and-filming.md) | "It works" claims with no proof: input metrics, frame timings, Sequencer camera cuts, MRQ jobs that render zero passes | H1–H4, E1, E2, G4 |

**The standing rule behind all of them:** a thing is done only when read back
at the destination. Every recipe ends at a verification step, not a hope.
