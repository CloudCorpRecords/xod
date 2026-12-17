# Character patterns

*Registry: B5, B6, B7, L1, L2, L3, L7, L8. Hard-won on the TreeWorld hero +
NPC walkers; the failure modes are all silent — everything compiles, and the
character is wrong in ways only a capture reveals.*

## Repair/build characters by template editing, never by resurrecting a damaged BP (B5)

A BP whose SCS tree is damaged (templates exist, never construct) cannot be
fixed by adding components, and the DSL can't read it. Route: enumerate
component templates via the SubobjectData subsystem's `export_text()` (full
object paths), `unreal.load_object` them, edit properties directly, save.
For a NEW character: **duplicate a BP that provably constructs**, then apply
your deltas to the duplicate. Template paths carry per-BP hash suffixes —
enumerate fresh every time, never hardcode. (TreeBridge `AddComponent`
automates the add; see the L1 hazard for why the Python add route is risky.)

## After ANY Python component add: re-census every sibling (L1)

`add_new_subobject` can take over a sibling's SCS slot: the new component
inherits a fitted sibling's transform while that sibling is renamed and reset
to identity — gun at the pawn's feet, head in the sky, everything compiling.
Rules: duplicate the BP before component surgery (the backup made diagnosis
one read); after any add, re-census EVERY sibling template (mesh + relative
transform) from a fresh spawn before saving. TreeBridge's C++ add (A2) does
not have this failure mode.

## CDO variables can silently unbind from their components (B6)

After asset migration, a BP's CDO variables (`SK_Gun`, `SK_Arms`, camera) can
read `None` at runtime while the components exist with the right meshes.
Census the package's `*_GEN_VARIABLE` templates, bind each CDO variable to
its template via the ObjectToolset `SetProperties`, save — and **verify again
after a full editor restart**; same-session read-back is not proof for CDO edits.

## Per-instance values: child-class CDO defaults (B7)

Variables added via `add_member_variable` are **not instance-editable**, and
there is no `remove_member_variable`. Per-actor config (NPC role, seed) goes
on a **child Blueprint's CDO**; place instances of the child. Trap: a
variable named `Role` collides with AActor's native `Role` and is silently
renamed `Role_0` — prefix your state variables. (TreeBridge
`SetVariableDefault` will automate this; it is verb 3, still DESIGNED.)

## Separate head meshes follow via their AnimBP, not LeaderPose (L2)

For City Sample-style split head/body: setting only the component's
`leader_pose_component` leaves the head rendering at its own transform
(floating head). The mechanism is the head's own AnimBP (**ABP_Head**):
head component = head mesh + `anim_class = ABP_Head` + relative transform
(0,0,0) + leader_pose = None.

## Weapon fit on a new skeleton = socket transform in mesh-local space (L3)

There is no attach-socket property on the component template in this build.
On a spawned instance, read `mesh.get_socket_transform('hand_r', RTS_COMPONENT)`;
write that translation + rotation (`.rotator()`) onto the gun template's
relative transform; compile, save, respawn, measure gun-to-socket distance
(proof standard: 0.0 cm, and again in PIE).

## A corrective AnimBP is not a locomotion AnimBP (L7) — the T-pose trap

City Sample's `ABP_PlayerFemale_Body` is `CopyPoseFromMesh → ControlRig
correctives → Root`: no state machine, no sequence players. Assigned directly
to a character it outputs the **bind pose forever** — a T-posing hero that
looks "set up" in every static check. Fix: build a plain locomotion ABP on
the same skeleton (EventGraph mirrors ABP_Manny: GroundSpeed =
VSizeXY(velocity), ShouldMove = GS > 3; one state machine — Idle/Walk/Jog
from the pack's FP_* sequences, crossfades 0.2–0.25; float/bool vars via
TreeBridge verb 1). If the correctives are ever wanted, layer a leader mesh
instead of replacing the locomotion ABP. Prove with bone telemetry + captures
(idle drift, walk stride), not with "the anim class is set".

## Anim tick option: POSE alone leaves bones stale (L8)

With `VisibilityBasedAnimTickOption = ALWAYS_TICK_POSE`, the capsule moves
and AnimBP variables update, but sampled bone transforms stay bit-identical
for seconds — a statue gliding. Set the body component to
**ALWAYS_TICK_POSE_AND_REFRESH_BONES** (via the CDO/template route). For a
handful of heroes/NPCs the cost is irrelevant; Mass-scale crowds are where
the cheaper options belong.
