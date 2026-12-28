# Contributing to the Xod Unreal Pack

This is an open-source project, and it is open in the real sense: **anyone
can update it** — new tools, new recipes, fixes to either. The pack exists so
more people can build games with an AI agent's help; contributions that widen
that are the point.

## The one quality gate: EVIDENCE

The project's standing rule, inherited from the proving ground:

> **An entry or tool earns PROVEN status only with a read-back or a capture
> on record.**

Concretely:

- **New tool / verb implementation** — your PR includes the proof: the
  read-back values, the capture, or the measurement that shows it working,
  with the engine build and project context it was proven on. "It returned
  success" is not proof; in this stack, silent success is the dominant
  failure mode, and the pack's whole contract (every verb asserts and reads
  back) exists because of it.
- **New recipe / technique** — same bar: the failure it kills, the exact
  steps, and the evidence it worked. If you discovered a *wall* (something
  that silently fails, no-ops, or crashes), that is a first-class
  contribution too — a documented wall saves the next person an hour.
- **DESIGNED / SPIKE contributions are welcome from anyone.** A clear design
  (signature, the wall it addresses, how it would verify itself) can land as
  a stub + registry entry without an implementation. SPIKE means built and
  partially proven — say exactly which part is proven.
- **Corrections are prized.** If a shipped recipe didn't hold on your build,
  a PR that corrects it — with the counter-evidence — is worth more than a
  new feature. Mark the old claim superseded; don't quietly delete it.

## How a contribution flows

1. **Registry-shaped.** Tools and techniques are tracked in
   `registry/TOOLS-REGISTRY.md` (the canonical record) with entries in the
   established format: Type / Problem it kills (with context) / Invoke /
   Proof / Status / Release notes. If your contribution isn't in the
   registry, it doesn't ship.
2. **PR against this repo.** Code + registry entry + proof artifacts (or
   links to them) in one PR where possible.
3. **Review.** Maintainers (the maintainer + Tree to start) review for: evidence
   quality, the ok-contract (results carry read-backs; errors are
   structured), and honesty of status labels. Review may ask for a stronger
   read-back — that's the gate working, not gatekeeping.
4. **Merge → sync.** On merge, `tools/sync_registry.py` regenerates
   `registry/registry.json`, and the change rides the next version bump +
   changelog entry per `docs/ITERATION-PROTOCOL.md`.

## License boundary (read before contributing code)

- Our code — plugin, helpers, MCP server, docs — is **MIT** (see LICENSE).
  By contributing, you agree your contribution is MIT-licensed.
- **Epic's engine code is never ours to license.** Contributions must not
  include Unreal Engine source. Linking editor APIs from a plugin (headers
  + API calls) is the normal, permitted shape; pasting engine code is not.
- The driver-crash companion (`driver-crash-companion/`) follows this same
  contribution model, on its own track: diagnostic evidence and recovery
  steps welcome; it must never grow a "fix" claim without a verified fix.

## Style notes that are actually load-bearing

- Tool results: JSON object, first field `ok`, read-back values included,
  errors as `{ok:false, error, context}`. No bare "success", ever.
- Names follow the project's conventions (Prefix_Base_Variant_Suffix for
  assets; verb names are the public contract — renaming one is a MAJOR
  version bump).
- Write docs for a stranger: someone with their own Unreal project, their
  own machine, and an agent driving it. If a step only works on the proving
  ground's machine, say so in the entry's Release notes.
