# Serving-device choice — design note (no code yet)

Status: DESIGN ONLY, written 2026-12-06 on branch tree/studio-surface-1186.
Scope: how the model picker would let a person choose WHICH device serves
inference — this computer, or another named fleet device that is actually up
and serving — instead of only which engine on this computer. This is Xod
brief problem P2 and the fleet direction recorded 2026-12-06: serving
identity is device + engine + model, and a device that is not reachable or
not serving must read as such, never as available.

## What already exists (the ground this builds on)

- **Naming is done.** Since 1.1.82 every picker row and the BRAIN headline
  name device + engine + model ("Underkeel · phi4:mini · on this
  computer"). `setup_wizard.brain_state()` derives the device from the
  provider and, for an added server, from the source record matching the
  brain's address (`_brain_device`) — never guessed.
- **The picker already has a device list.** `setup_wizard.quick()` returns
  `serving_devices`: "this_computer" (always present, always labeled
  "Purely local") plus one entry per model source that is UP right now.
  Sources the person added under Model servers are probed by
  `model_sources.discover()`, which returns only sources that answer; an
  offline source is never offered as a picker row (it still shows in AI
  models with its state). Choosing a network source's model already serves
  inference FROM that device today, via its base_url.
- **Ground truth is the server's own status.** For Underkeel, the serving
  device's `GET /api/status` is the source of truth for what is loaded,
  its version, and (since Underkeel 0.4.1) its `execution_path` — the same
  field the Keel label reads. Xod's local ledger is never treated as the
  truth about another device.

## The gap

A fleet device running the standalone Underkeel service (the Razer, the
M4) is indistinguishable today from any hand-added OpenAI-shaped endpoint:
it joins the picker only if the person adds it under Model servers by
address, it is probed as a generic source, and picking one of its models
does not drive a load on that device through Xod's normal Underkeel load
path (the load/budget machinery is written against the local server). The
device choice is therefore possible but incidental — not a first-class
"serve from the Razer" decision with the remote server's own state
(load, residency, execution path) presented as the truth.

## Design

1. **Fleet devices are discovered, not just added.** A device becomes a
   serving candidate when (a) the person added it under Model servers, or
   (b) it is a known fleet peer (a paired device / a device Xod already
   manages, e.g. via the fleet bridge) whose Underkeel service answers on
   its known address. Discovery is a probe, repeated at picker-open and on
   the same cadence the header already polls: `GET /api/status` must
   answer AND name `"engine": "underkeel"` (adoption by name, not by
   port — the rule `llm.get_underkeel_status` already enforces locally).
2. **State comes from the remote server's /api/status, verbatim.** The
   device entry carries what that status reports: online, server version,
   loaded_model, weight_bytes, busy, execution_path. The picker groups
   rows by device (the `serving_devices` list is the seed), each device
   labeled with its name and where it is ("on Razer", "on this
   computer"). A device whose probe fails is listed as not answering in
   AI models and is ABSENT from the picker's available rows — the rule
   `quick()` already applies to added sources.
3. **Choosing a device is choosing an endpoint + a load target.** The
   pick persists as (provider=underkeel, model, base_url=<that device's
   address>) — the same shape a network source pick already takes — so
   chats, the BRAIN headline's device segment, and the role slots all
   follow without new plumbing. Driving a LOAD on the remote device goes
   through that device's own `/api/models/load`; the budget judgment for
   it is the REMOTE machine's (its RAM, its floor): the local
   model_budget must not refuse or approve a load on another machine's
   memory. (Consequence: `check_load` needs a "remote device" scope that
   records the decision in the ledger as observed/remote instead of
   judging it against this machine — a deliberate, visible exemption, not
   a silent skip.)
4. **Local stays first-class.** "This computer" is always offered, always
   labeled purely local, and remains the default. Serving from another
   device is a choice the person makes per pick; nothing re-routes an
   existing local pick to a fleet device on its own (the pick-stickiness
   rule: a pick is a swap the person made, never an addition Xod makes).
5. **Truth rules, inherited from the Keel label work.** A device is
   "serving" only while its own status says so; the loaded model, the
   tok/s, and the execution path shown for a remote pick are the remote
   server's reported values, never the local server's and never
   estimates. If the device drops mid-session, the BRAIN state reads
   offline for that pick (the existing local/custom probe path already
   produces this shape) — it does not silently fall back to a local
   model.

## What must not happen

- An unreachable or non-answering device offered as an available serving
  choice, in the picker or anywhere else.
- A remote device's state inferred from this machine's ledger, cache, or
  the model's name.
- The local memory budget approving/refusing loads on another machine's
  RAM (in either direction: no local refusal of a remote load that fits
  there, no local approval treated as proof it fits there).
- A silent fallback: if the chosen device goes away, the state says so;
  inference does not quietly move to another device or engine.

## Open questions for the build

- Address book: do fleet peers advertise their Underkeel address (fleet
  bridge / pairing record), or does the person add each device once under
  Model servers and discovery only re-probes known addresses? (The
  second is shippable today on existing code; the first is the better
  product.)
- Authentication: the standalone server currently answers on the LAN
  without a key. A remote LOAD is a stronger action than a status read —
  does driving loads on a fleet device need the pairing credential the
  fleet bridge already holds?
- Load latency: a cold remote load of a large model takes minutes; the
  picker's "waiting" vocabulary (a load genuinely in flight, named) is
  the honest state to reuse, with the remote server's `loading_model`
  field as its source.
