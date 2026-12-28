# Changelog — Xod Unreal Pack

All notable changes, keyed by registry id where applicable. Versions follow
semver at pack level (rules: docs/ITERATION-PROTOCOL.md). Consumers diff the
track via VERSION + registry/registry.json + this file (contract:
docs/XOD-INTEGRATION.md).

## [0.5.3] — 2026-12-16

Pass 41 registry sync — four new entries, no new tool code (the L129
helper fix itself shipped in 0.5.2).

### Registry — L129–L132 (Pass 41)
- L129: placement_guard / world_snapshot non-WP tolerance, proven on
  Lvl_CDMX_Test (standalone record for the 0.5.2 fix).
- L130: placement_diff bounds-center decomposition — a bounds center is
  location + constant mesh offset, never a transform; decompose before
  claiming a move (P33_Jet drift verdict).
- L131: dangling-MI recovery recipe — true parents from the donor
  originals' strings, restore the missing master .uassets by file copy,
  reparent with a parameter-signature diff as the no-loss proof
  (106 MIs healed, 0 dangling).
- L132: BP_PlayerCharacter match-state bind guard (IsValid wrap) plus
  the PIE session mechanics banked with it (CaptureEditorImage's
  no-image-block failure during big-level PIE, StopPIE tool over
  editor_request_end_play, death-screen slow-task gate).

## [0.5.2] — 2026-12-16

First public GitHub release. Registry/knowledge sync plus one helper fix —
no new tool code beyond the fix below.

### Registry — L124–L128 (Passes 39–40)
- L124: slow-task gate note. L125: world_import pipeline (external-world
  import route, CDMX proof case). L126: cross-project combination recipe
  (plugin parity, per-project MCP port, migrate-crash verification).
  L127: config parity heal (missing ini enums). L128: CDMX first-slice
  import shape, placement_guard non-WP crash, widget-driven kit deploy.
- `registry/registry.json` regenerated from the markdown source of truth
  (it had lagged at L123); now 180 entries, 176 PROVEN.

### Fix — placement_guard / world_snapshot on non-World-Partition levels
- L128 documented the crash: `get_actor_descs()` returns None on non-WP
  levels. `placement.py` and `snapshot.py` now tolerate None and fall back
  to the loaded-actor census with the same output shape.

## [0.5.0] — 2026-12-16

Pass 38 sync: two new helper modules + four registry entries. New tool
code, hence MINOR.

### Tools — helpers/treebridge_helpers/placement.py + snapshot.py
- **placement_guard** (L120) — placement pre-flight: ceiling, containment,
  ground truth, nav escape, clearance; profiles for spawner/pawn/
  playerstart/car/generic + aircraft (ka52, jet). Live census in two
  levels; caught a −35° helicopter, a +25° helicopter, and a jet parked
  inside a 40 m building; all fixed and re-guarded to PASS in-pass.
- **photo_proof** (L121) — looked-at frames from trace-validated,
  sun-ordered vantages via the real editor viewport.
- **world_snapshot** (L122) — one-call level census at step boundaries;
  PIE-only numbers named, never faked.
- **placement_diff** (L123) — checkpoint diffs against save-reverts.

### Registry — L120–L123 (Pass 38)
See registry entries for the full records.

## [0.4.5] — 2026-12-16

Pass 37 sync: four new registry entries. Registry/knowledge only —
no tool code changes, hence PATCH.

### Registry — L116–L119 (Pass 37)
- **L116 (PROVEN, closes L113)** — the runaway-loop culprit was a null
  GetAllActorsOfClass class literal in the Director's census (plus the
  same disease in two orphan witness graphs), not census volume.
  Compile-status audits after every DSL write; empty broken orphans.
- **L117 (PROVEN)** — Small_City camera airspace: only the E-W street
  bands and the plaza are open air; blocks are solid with interior
  shells; the VT-black plaza block caps elevated plaza shots.
- **L118 (PROVEN as a route)** — Razer step-file transfers: chunked
  up.b64 + decode/fire from direct SSH; `ssh -n` in chunk loops
  (payloads truncating at 4,500 bytes otherwise); the vanishing-.py
  gremlin itself stays OPEN.
- **L119 (PROVEN)** — MRQ in Small_City can tail-hang a few frames
  short; 240 s stall-break, frames on disk are the deliverable; job
  ranges are end-exclusive in file numbers.

## [0.4.4] — 2026-12-15

Pass 36 sync: eight new registry entries. Registry/knowledge only —
no tool code changes, hence PATCH.

### Registry — L108–L115 (Pass 36)
- **L108 (PROVEN)** — duplicating/childing a Blueprint breaks SCS
  component construction; rebuild as a factory child of the healthy
  kit parent and port graphs via DSL.
- **L109 (PROVEN)** — reparenting renames own members with _0
  suffixes and nulls class literals; re-audit DSL + instances after.
- **L110 (PROVEN)** — DSL-write class literals degrade to null when
  the target class can't load at write time; read back and grep.
- **L111 (PROVEN)** — whole-asset DSL writes fail on `(select)`
  nodes; per-graph payloads; cross-object member access forms;
  delegate events must exist before timers bind them.
- **L112 (PROVEN)** — UserDefinedEnumToolset adds enum values;
  Slate enum editors reject synthetic clicks; enum CDO defaults via
  the live-instance value route.
- **L113 (OPEN)** — census sweeps vs the Blueprint runaway-loop
  budget: slicing did NOT cure the pass-36 teardowns; a DSL write is
  not a compile (verify compile status); bisect by disabling the
  newest periodic graphs.
- **L114 (PROVEN)** — TreeBridgeLibrary.add_variable_to_blueprint
  is the verb-1 route; 'object_ref' rejected; TreeBridge vars can't
  be set on game instances.
- **L115 (PROVEN)** — the kit's TakeDamage interface carries no
  attacker; crime attribution is inferred centrally (Enemy==victim).

## [0.4.3] — 2026-12-15

Pass 35 (second sync): one new registry entry. Registry/knowledge
only — no tool code changes, hence PATCH.

### Registry — L107 (Pass 35)
- **L107 (PROVEN)** — desktop capture on a multi-display machine:
  AttachThreadInput foreground (verified by GetForegroundWindow),
  all-screens grab, Message Log floater closed before and after
  StartPIE.

## [0.4.2] — 2026-12-15

Pass 35 sync: five new registry entries. Registry/knowledge only —
no tool code changes, hence PATCH.

### Registry — L101–L105 (Pass 35)
- **L101 (PROVEN)** — WP editor cell loading works via
  `load_actors([guid])`; the pass-24 "load_actors fails" verdict was a
  call-signature error (corrects L68's belief).
- **L102 (PROVEN)** — WP save hazard: GUID-loaded actors need
  `modify()` before save_dirty_packages persists their edits, and
  saves from partially-loaded editor states can revert unloaded
  actors' packages. PIE-verify spawn edits in the same run.
- **L103 (PROVEN)** — spawn-hygiene audit method: top-trace ground +
  nav path to an outdoor anchor; partial paths do not convict (nav
  seams), invalid paths do.
- **L104 (PROVEN)** — car glass shells + missing base paint MIs:
  M_TreeCarGlass master + 56 glass reparents; 9 of 10 missing base
  paint MIs created (completes the L100 family).
- **L105 (PROVEN)** — clean game-viewport capture during PIE: close
  the Message Log floater before AND after StartPIE, verify by window
  enumeration, desktop-capture the viewport.

## [0.4.1] — 2026-12-15

Pass 34 (second sync): one new registry entry. Registry/knowledge only —
no tool code changes, hence PATCH.

### Registry — L100 (Pass 34)
- **L100 (PROVEN)** — parked-car paint, the full diagnosis: the cars a
  player sees are HLOD instances whose slots carry the source MIs (so
  component overrides on the source actors are invisible), and most
  paint MIs had NO parent material in TreeWorld at all — a migration
  gap, not (only) VT fallback. Fix: one non-VT master (M_TreeCarPaint)
  + reparenting all 11 paint MIs to it; the pass-31 colors survive in
  the MIs. Includes the mesh-interface parent-read trap and the
  uasset-strings recovery route.

## [0.4.0] — 2026-12-15

Pass 34: a NEW MCP host tool — hence MINOR. `desktop_text_entry` joins the
six recovery tools on the pack's MCP surface.

### Added — desktop_text_entry (registry L99, PROVEN)
- Enters text into a desktop field on the Windows host and reads it back.
  The caller focuses the field first (mouse click); the tool foregrounds
  the target window (title_contains / pid / foreground), enters via the
  chosen route, and verifies by scanning the window's UIA fields.
- Routes, all proven or disproven with evidence in the interactive session
  (Pass 34 Notepad staging): **sendinput** (user32 SendInput,
  KEYEVENTF_UNICODE) is the primary — the long-standing "synthetic keyboard
  does not reach desktop apps" verdict was a session artifact (input sent
  from SSH/session-0 has no desktop; clicks and inventory only ever worked
  interactively, and so does the keyboard). **uia_value**
  (ValuePattern.SetValue on the focused element) and **clipboard_paste**
  (Set-Clipboard + right-click + Invoke "Paste") are working fallbacks.
  The On-Screen Keyboard route is recorded as NOT viable from a
  non-elevated context (osk.exe launch fails ERROR_ELEVATION_REQUIRED).
- CEF caveat, proven on the Epic Launcher: SendInput text lands in
  Chromium-embedded fields but UIA cannot read the value back, so the tool
  honestly reports verified=false there; a screenshot is the backstop.
- Live proof through the shipped server on the Razer: auto -> sendinput,
  read-back exact; uia_value, read-back exact. First real job: typed
  "Ka-52" into the Epic Launcher's Fab search, which led to the Ka-52
  Alligator (East) pack landing in TreeWorld (40 assets registered,
  skeletal mesh + blueprints load in UE 5.9). The same tool unblocks the
  long-standing Quantum Modular Character add (not done in Pass 34).
- Contract tests extended (tests/test_host_tools_local.py): the
  non-Windows windows_host_required contract, server registration, and the
  route-source pins now cover all seven host tools.

### Registry — L99 (Pass 34)
- **L99 (PROVEN)** — desktop text entry: the session-artifact verdict, the
  four route verdicts, the CEF read-back caveat, and the Launcher dialog
  rules learned landing the Ka-52 (maximized-window clicks only; one
  automation step per dialog sequence; never SW_RESTORE a maximized
  window mid-flow).

## [0.3.1] — 2026-12-15

Pass 33 sync: five new registry entries (L94–L98) plus the 617.42 evidence
record. Registry/knowledge only — no new tool or recipe code, hence PATCH.

### Registry — L94–L98 (Pass 33)
- **L94 (PROVEN)** — City Sample's parked cars were stripped from the game
  world by bIsEditorOnly ISM components, not by data layers; the flip +
  save_dirty_packages recipe, with the vehCar VT-fallback residual named.
- **L95 (PROVEN)** — donor buildings collide as WorldDynamic
  (ObjectTypeQuery2), ground as WorldStatic (Q1): every LOS/cover trace in
  this project must query both, and a 0%/100% trace reading is an instrument
  bug until probed per type.
- **L96 (PROVEN for movement)** — cover-seeking via Combat Mode destination
  bias in the parent BP_AI (ring pick, Q1+Q2 traces, fallback to the kit
  charge); crouch enabled at the CDO; crouch-at-cover wired but not yet
  observed — the hold/crouch refinement is the named follow-on.
- **L97 (PROVEN)** — fall damage via a velocity-sampled Fall Watch riding
  the pawn's own MyInterface.TakeDamage; staged-drop proofs for AI and
  player at 3 / 9 / 16 m.
- **L98 (PROVEN)** — the concurrency ladder method (census + host sampler
  rungs, one dial per rung) and its verdict for this build: 287 concurrent
  fighting pawns measured, still climbing, nothing saturated — the ceiling
  is spawn inflow, not hardware.

### Added — driver-crash-companion
- `PATCH-617.42.md` — the full 617.42 evidence record: eight faults, the
  35%-VRAM signature, the nvlddmkm 153 pre-fault, ranked no-reboot
  mitigations, and the driver/TDR/reboot levers named as the owner's word
  only.

## [0.3.0] — 2026-12-15

Pass 32 sync: one new registry entry plus a new shipped recipe — the crash
bell (MINOR per the versioning rules: a new recipe/tool lands).

### Registry — L93 (PROVEN, Pass 32)
- **L93** — TreeCrashBell: crash DETECTION without a watchdog. A named-keeper
  Task Scheduler task triggered by the crash event itself (System /
  nvlddmkm / Event 153 — verified as the event that really fired in the
  2026-12-15 07:56:55 PT GPU crash — plus Application Error 1000
  XPath-filtered to UnrealEditor.exe, which did not fire that day and is
  registered for process-fault crashes only). One hidden PowerShell run
  snapshots evidence (newest .nv-gpudmp + crash folder, editor process
  state, nvidia-smi line, full desktop screenshot) into
  crash-reports\<timestamp>\ + one bell.log line, then exits. It never
  clicks, kills, relaunches, or shows a window; lanes read bell.log at step
  boundaries. Proven live via a temporary eventcreate test trigger (real
  report + looked-at screenshot, LastTaskResult 0), then the test trigger
  was removed and the exported XML read back with only the two real
  triggers.

### Added — driver-crash-companion
- `CRASH-BELL.md` (the bell-not-watchdog design + rebuild steps),
  `crash-bell.ps1`, and `TreeCrashBell.xml` (the registerable task
  definition) ship in the companion folder; its README indexes them.

### Also recorded upstream this pass (registry evidence, no pack code change)
- Pass 32 item 1: harness cycle 17/17 PASS (the twice-owed cycle).
- Pass 32 item 2: the player loop (§14) built + proven on BP_TreeHero2 —
  including the AnimBP cast rule (the player pawn must be a true
  FPS_Character subclass; a non-subclass pawn cost 10,215 Blueprint Runtime
  Errors in one session before the rebuild, 0 after).
- The 2026-12-15 07:56:55 PT GPU crash data point for the 617.42 record:
  DXGI_ERROR_DEVICE_HUNG, VRAM 5,420.40 MB of 15,405 MB at fault (fault
  class, not exhaustion), ~2.8 min into a PIE proof session, editor pid
  152048 at 4,769 s of life; recovery completed with zero pass-32 work lost.

## [0.2.5] — 2026-12-15

Pass 31 registry sync: five new entries (registry only — no code changes).

### Registry — L88–L92 (PROVEN, Pass 31)
- **L88** — the L87 workaround, proven: respell BP_AI Fire's GUI `(select)` as two if-branched SpawnActorFromClass calls with fixed material literals; the statement list then edits cleanly (impact FX landed on the next Write).
- **L89** — vehicle paint MIs are identified by mesh slot NAME (`veh_carPaint`), never by MI index pattern or parent reads (both mislead through this binding); paint via the full `set/get_material_instance_vector_parameter_value` names.
- **L90** — HLOD commandlet vs the live editor: close the editor first (SavePackage fatal otherwise); judge the build by the `Built N HLOD actors` log line, not the wrapper exit code; a detached builder survives its SSH wrapper dying.
- **L91** — editor viewport camera setter takes (location, rotation, key) — key last; floating Slate windows (Message Log) close via a ctypes click in the interactive session.
- **L92** — Small_City's CARS TemplateActors never enter the PIE game world (editor-only presence, censused); WP streaming in PIE follows the player pawn, not a teleported camera rig.

## [0.2.4] — 2026-12-15

Pass 30 registry sync: one new entry (registry only — no code changes).

### Registry — L87 (PROVEN, Pass 30)
- L87: DSL statement-list edits fail on BP_AI Fire — the writer
  re-validates the pre-existing GUI-authored (select) inside
  SpawnActorFromClass and rejects the whole re-application
  (pin-level patches inside an existing call still work). Spike
  evidence: the identical select writes cleanly into a fresh
  scratch BP. Workarounds scoped: respell the select as two
  if-branched SpawnActorFromClass calls with fixed material
  literals, GUI edit, or a TreeBridge graph verb. This is the
  blocker that kept the world-hit impact FX out of Pass 30's
  bullet restyle (the restyle itself shipped: lights killed,
  life 3.0 -> 0.6 s, slim HDR tracer rod).

## [0.2.3] — 2026-12-15

Pass 30 registry sync: five new entries from Pass 29 (registry only —
no code changes).

### Registry — L82–L86 (all PROVEN, Pass 29)
- L82: ground height from Python — the 5.9 trace class is
  `unreal.SystemLibrary`, its traces return a bool only (HitResult
  fields unreadable), so ground Z is measured by binary-searching the
  trace endpoint. Used to audit all 9 battle spawners and fix the
  three real drops.
- L83: the BP DSL reader omits default-valued pins — a fix that sets a
  pin TO its default (DrawDebugType "None") is proven by the old
  non-default value's absence + BS_UP_TO_DATE + PIE corroboration,
  never by a literal read-back of the default.
- L84: saving a moved World Partition external actor needs
  `save_dirty_packages`; `save_current_level` can return True while
  persisting nothing. Reload read-back is the only proof.
- L85: DSL Write refuses blueprints whose scope reads contain foreign
  interface-event forms (FPS_Character) — the failure is atomic and
  the asset verifies unchanged; don't retry variations.
- L86: SceneCapture2D renders VT-material fallback shading in
  VT levels (bleached facades, black floors) — census/motion
  instrument only, never visual proof there; and RT exports are
  fixed-size files, so frames are identified by content hash, not
  byte size.

## [0.2.2] — 2026-12-15

Pass 28 registry sync: four new entries from the combat-brains pass
(registry only — no code changes).

### Registry — L78–L81 (all PROVEN, Pass 28)
- L78: runaway-loop errors name a stack frame, not the loop. The kit's
  NearestActor is provably bounded; the real cycle was BP_AI.ChaseMode's
  DoOnce loop with a zero-latent OnFail path — bounded with a latent
  Delay 0.3 on both loop-back paths.
- L79: kit combat range was a 50–60 m AIMoveTo acceptance radius —
  now a 9–14 m fighting band; the same event's stale-target first-read
  fixed by substituting the uses (the DSL apply hoists moved binds
  back — verify every edit by read-back).
- L80: TW Proximity Brain — measured standoffs were 100% null-Enemy
  pairs; a 0.5 s child-class brain assigns the nearest LOS-visible
  opponent within 28 m. Standoff pair-seconds 18.5 -> 3.3 (−82%).
  Includes the accumulator rule: member variables, never binds (the
  compiler hoists loop-invariant binds to the event top).
- L81: measured platform limits — DSL child overrides of parent
  CUSTOM events fail entry-create (interface events only), and
  TreeBridge verb 1 creates primitive-typed variables only (no
  object references).

## [0.2.1] — 2026-12-15

Pass 28: Tree main's live proof of 0.2.0 completed — one tool's ping was
broken and is fixed here; all six host tools are now live-proven (registry
L71–L76 PROVEN).

### Fixed — editor_state MCP ping (registry L74)
Tree main's live calls (2026-12-14 ~23:52 PT) found the 0.2.0 ping broken
three ways against a HEALTHY editor: the default endpoint was port 8000
(the editor MCP listens on 8123), the ping called client methods that do
not exist (an initialize and a run_python — the client exposes init() and
the Editor facade's run_py), and it set a UE_MCP_TIMEOUT env var the
client never reads. The tool therefore reported mcp_responsive:false /
"wedged_or_starting" for a healthy editor. 0.2.1 factors the ping into
_ping_editor(): UEClient(url, timeout) -> init() -> Editor.run_py with a
defensive snippet (in-editor failures return as data; an unparsed level
read surfaces as level_error, never a silent null). The MCP tool now also
honors an explicit mcp_url argument (schema + dispatch). Live after the
fix: mcp_responsive true, level /Game/World/CityBattle/Lvl_CityBattle,
verdict healthy. Regression coverage in tests/test_host_tools_local.py:
static pins for all three failure modes + a fake client shaped exactly
like the real one.

### Proven live — the host recovery set (registry L71–L76)
Against the real Razer desktop (interactive session, editor pid 142924):
desktop_window_inventory returned 19 visible windows including the editor
(an SSH-session run returns count 0 — the tool must run in the desktop
session); dialog_dismiss BM_CLICK-dismissed a staged #32770 dialog and
verified it gone; desktop_screenshot returned a 5760x1419 desktop frame
that was looked at; editor_recover took its safe branch (none_needed)
against the healthy editor; crash_diagnose mined the newest crash folder
(an Ensure in MovieRenderPipeline camera evaluation) with callstack head
and signature counts.

## [0.2.0] — 2026-12-14

Pass 27: the on-demand recovery toolset + the Filming Director. NO background
watchdogs anywhere in this release (the maintainer's standing order, 2026-12-14) —
every tool runs when called, once.

### Added — host recovery tools (registry L71–L76), MCP server
Six Windows-host tools in `host_tools.py`, registered as IMPLEMENTED in the
MCP server (on a non-Windows host they return ok:false /
windows_host_required — the contract the tests pin):
- **desktop_window_inventory** (L71): EnumWindows top-level window census
  (hwnd/title/class/pid/visible/rect). A process list does not prove what
  is on the desktop.
- **dialog_dismiss** (L72): BM_CLICK a real button first, WM_CLOSE fallback,
  dismissal verified by re-inventory. For the MCP-blocking modals
  (BP compile errors, crash reporters, Restore Packages).
- **desktop_screenshot** (L73): full virtual-screen PNG — the UI proof
  route (the editor `shot` command omits the Slate/UMG overlay).
- **editor_state** (L74): process + bounded-timeout MCP ping + level + GPU
  + verdict (healthy / wedged_or_starting / editor_not_running).
- **editor_recover** (L75): the proven L46/L51/L67 + Pass-27 sequence as
  one call — inventory, dismiss reporter, taskkill the wedged editor,
  Autosaves aside, relaunch VISIBLE (never hidden), poll MCP.
  TreeUEAgent is NOT the launcher (documented trap).
- **crash_diagnose** (L76): newest Saved/Crashes context (type, error,
  callstack head, minidump) + latest-log driver/fatal signature mining.

### Added — Filming Director v1 (registry L77), helpers
`treebridge_helpers/director.py`: live-centroid targeting from the battle
census, framing templates with per-venue blacklist rectangles (the
Small_City black courtyard), and a pre-take verification gate whose primary
test is a MOTION pixel census (soldiers move, buildings don't — the static
hue census was measured non-discriminative in CityBattle's sunset: the lit
facade floods the red band at 0.228). Deterministic capture only:
SceneCapture2D render-target exports; the `shot` viewport race is banned
for deliverables. Unit tests: tests/test_director_local.py (incl. the
sunlit-orange false-positive guard). Live first use: Pass 27, CityBattle.

### Tests
- tests/test_host_tools_local.py — host-tool contracts + server
  registration + static no-watchdog checks.
- tests/test_director_local.py — director logic.
- Existing suites (helpers, contracts) + stdio smoke: all passing.

## [0.1.5] — 2026-12-14

Registry sync (Pass 23): mirror upstream **L64–L67** (115 → 119 entries,
117 PROVEN / 1 DESIGNED / 1 SUPERSEDED, no duplicate ids). No tool contracts
changed; no tool graduations this sync.

### Registry sync (Pass 23)
- **L64 (PROVEN):** per-faction patrol residency over the kit's global point
  pool — a pawn-side zone guard on the TreeWorld pawn child class re-picks
  in-span targets (RED 85.6% / BLUE 91.1% own-turf residency, 0% enemy turf
  over 300 s of organic PIE).
- **L65 (PROVEN):** backup/distress calls — blackboard director actor +
  pawn brains (0.5 s poll, 1.5–3.0 s distress beat, 90 m radius, p=0.65,
  cap 3). The caller-only validation rule: v1 let any nearby ally
  validate/cancel, which cancelled 24/24 organic calls; the caller alone
  validates at beat end. Proven distribution: 2/13 calls dispatched,
  staggered arrivals, most calls die with the caller — by design.
- **L66 (PROVEN):** the kit's ZOMBIE faction is a real third faction —
  RED/BLUE perceive and kill zombies on sight (21/21 in 300 s); usable as a
  chaos seed, not a turf holder.
- **L67 (PROVEN, as limits):** MRQ against the migrated Small_City level
  destabilizes the editor and the plaza cell doesn't render from above;
  carries the proven editor recovery recipe (kill → Autosaves aside →
  visible TreeUEAgent relaunch → verify exactly one editor) and the rule:
  no Small_City MRQ until the WP cell-loading regression is diagnosed.

## [0.1.4] — 2026-12-14

Registry sync (Passes 22–23): mirror upstream **L51–L63** (102 → 115 entries,
113 PROVEN / 1 DESIGNED / 1 SUPERSEDED, no duplicate ids). No tool contracts
changed; no tool graduations this sync.

### Registry sync (Pass 22)
- **L51 (PROVEN):** dismissing the modal "GPU Crashed or D3D Device Removed"
  dialog (#32770) — rect-fraction clicks fail on this multi-display/DPI
  layout; post BM_CLICK (0x00F5) directly to the OK button's HWND.
- **L52 (PROVEN):** setting a UUserDefinedEnum value on an instance — read a
  live instance's value, take `type(value)`, set with the generated class's
  attribute (int/str sets are refused).
- **L53 (PROVEN):** a level's WorldSettings is reachable via
  `unreal.load_object` on the PersistentLevel path — it never appears in
  actor descs; the GameMode override route for migrated levels.
- **L54 (PROVEN):** the RebuildNavigation console command creates the
  RecastNavMesh for a from-scratch battle cell; save, then PIE-verify.
- **L55 (PROVEN):** WP pin-by-bounds / pin-by-center-distance on
  ActorDesc.bounds (name filters are useless on template-heavy levels).
- **L56 (PROVEN):** BSP blockout ignores material overrides — cover it with
  a NoCollision slab in a real material 2 cm over the top.
- **L57 (PROVEN):** editing SCS template components via the SubobjectData
  subsystem (CDO component sweeps can't see them); the faction-label fix.
- **L58 (PROVEN, verdict):** City Sample's VT material family renders a
  checkerboard fallback without its VT feed in this project — film ground
  with non-VT materials (MI_Slums_Concrete_Tiles).
- **L59 (PROVEN):** dressing a bare vista by duplicating an in-level actor
  cluster; pick the cluster by shape (stack → tower, row → street wall).

### Registry sync (Pass 23)
- **L60 (PROVEN):** interface-event graphs are DSL-write-locked in the
  owning Blueprint (entry-create-failed on Write and Edit; the nested graph
  has no scope) — override the event in a CHILD class instead and repoint
  the spawner (BP_AI_TW + the BP_Spawner class-literal edit).
- **L61 (PROVEN):** DSL dialect facts — Edit takes
  `{oldString, newString, bReplaceAll}` items; Write is upsert-per-entry;
  the Cascade spawn node is `CascadeFunctionLibrary.SpawnEmitterAtLocation`;
  the writer canonicalizes (default pins dropped, unused outputs trimmed) —
  verify against the read-back, not the sent text.
- **L62 (PROVEN):** ground-hugging placements in migrated City Sample
  content must trace the Visibility CHANNEL — a WorldStatic object trace
  hits the z=0 base plate under streets whose walkable collision ground
  (z=68) is not WorldStatic-typed; pools placed by it spawn buried.
- **L63 (PROVEN):** the kit's death path already ragdolled; the broken reads
  were the 5 s corpse lifetime, zero fall momentum, and zero hit FX. The
  TreeWorld death stack (in the child-class TakeDamage override): blood
  puff per hit (real pack Cascade asset), pelvis topple impulse, blood
  pool on a channel trace (45 s life), corpse lifetime 25 s.

## [0.1.3] — 2026-12-14

Registry sync (Passes 20–21): mirror upstream **L47–L50** (98 → 102 entries,
100 PROVEN / 1 DESIGNED / 1 SUPERSEDED, no duplicate ids). No tool contracts
changed; no version-worthy tool graduations this sync.

### Registry sync (Pass 20)
- **L47 (PROVEN):** HLOD builds fine via the WorldPartitionBuilder commandlet
  — the `-SetupHLODs` step is what creates the actors; `-BuildHLODs` alone is
  a silent no-op. Launch via a durable scheduled task, never as an SSH child.
- **L48 (PROVEN):** closing the Message Log panel (and PIE-session panels
  generally) via WidgetFinder/WidgetExecutor — query the SDockTab close
  button by window title, click, re-query to verify.
- **L49 (PROVEN):** PIE timing traps — the post-load slow-task window poisons
  StartPIE and the widget finder; harness pacing fixes (probe retries,
  widgetCount verification, pie_start waits for a clean ping + buffer), plus
  the mirror-drift lesson (never overwrite the live harness with a stale
  mirror).
- **L50 (PROVEN, verdict):** a filesystem closure copy is NOT a
  dependency-complete migration — City Sample's Small_City arrived with
  static_mesh = null on every BLDG ISM (buildings neither render nor collide;
  visible towers were HLOD stand-ins). Pass 21 closed it with a two-wave
  AssetRegistry dependency closure copy (6,075 files / 9.98 GB): census
  1,566/1,566 meshes non-null, zero "Failed to compile" after restart.

## [0.1.2] — 2026-12-14

Live-fire release: SYNC-GAPS **G4 closed** by the game lane (Pass 19) —
the pack's MCP server ran end-to-end against the live TreeWorld editor
(UE 5.9 + TreeBridge). The run caught three helper bugs that no local
test could see; all three are fixed here, each with a contract test.
No new tools; no tool contracts changed.

### Fixed
- **`Editor.run_py` result parsing (helpers):** UE 5.9's `execute_python`
  returns the script's value under `returnValue` (JSON string); run_py
  only recognized a `value` key and returned the raw envelope unparsed,
  silently breaking every run_py consumer against a real editor.
- **Discovery wrappers (helpers):** `describe_toolsets()` now enumerates
  via the server's `list_toolsets` meta-tool (plain-text bullets; names
  parsed), and `describe_tools(name)` describes via
  `describe_toolsets {toolset_names, include_schemas}` — the v0.1.1
  wrappers called meta-tools with shapes the real server rejects.
- **`verify_actor_grounded` snippet (helpers):** `unreal.EDrawDebugTrace`
  does not exist in the 5.9 Python bindings; the enum is
  `unreal.DrawDebugTrace`.

### Registry sync (Pass 19)
- `registry/` re-mirrored from upstream for the first time since v0.1.1:
  72 → 98 entries (96 PROVEN / 1 DESIGNED / 1 SUPERSEDED, zero duplicate
  ids). New since the last mirror: L19–L36 and L39–L46 (Passes 15–19 —
  mode-build traps, MRQ pawn rule, mid-render detonation, graph-debris
  cleanup, screen/media routes, the HLOD build limit L45, and the live
  MCP shape record L46).

### Verified live (Pass 19, 2026-12-14)
- `describe_editor_toolsets`: 144 toolsets enumerated; PythonScriptingTools
  described with schemas. `census_actors`: 38 loaded actors, matching the
  proving-ground census. `verify_actor_grounded`: PlayerStart_Spawn
  ground gap measured at 62.62 cm. `scan_compile_log`: live editor log,
  0 material-compile failures. Full record: docs/SYNC-GAPS.md (Pass 19
  section). Local suites still green: test_contracts_local (incl. the
  three new G4 checks), test_helpers_local, smoke_mcp.

## [0.1.1] — 2026-12-13

Fix release: the Pass 14 sync findings from the proving ground, applied
(SYNC-GAPS G1/G2/G3). No new tools; the shipped ones now match reality.

### Added
- **TreeBridge plugin source** (`plugin/TreeBridge/`, SYNC-GAPS G1): the
  fixed C++ source, copied from the proving ground by the game lane
  (uplugin + Build.cs + Public/Private source; SYNC-NEEDED.md removed).
  Both proven verbs were re-shaped in C++ to `void` + out-params (see
  Fixed) — this repo's copy IS that fixed source.

### Fixed
- **Verb tuple contract (A1/A2, the Pass 14 wart fix):** UE's Python glue
  drops out-params on bool returns, so a verb FAIL used to reach Python as
  `None` and its report was lost. The plugin verbs now return tuples on
  every path — verb 1 `(ok, report)`, verb 2
  `(ok, constructs_in_spawn, report)` — and `server.py` unpacks exactly
  that; failure reports (e.g. the duplicate-name guard) now surface in the
  tool result's `report` field.
- **Verb 1 symbol (G2):** `TB_ADD_VARIABLE_FN` was `safe_add_variable`,
  which does not exist. It is `add_variable_to_blueprint`, confirmed by
  live-editor probe; verb 1 would have failed against a real editor.
  Verb 1's read-back now uses the plugin's own `get_variable_type`.
- **Helper shapes (G3), corrected to the proving-ground originals:**
  `run_py` calls `PythonScriptingTools.execute_python` with
  `{"script": {"content", "language": "Python"}}` (was a discovered tool
  with `{"code": ...}`); `capture` sends `{}` and decodes the inline
  base64 image itself, returning `{saved, bytes}` (was an `outputPath`
  argument that produced no file); `UEClient` SSE parsing handles every
  `data:` line (single event, or `{"events": [...]}`).
- **Error contract (G3):** `UEClient.rpc()` now mirrors `mcp.py` — it
  returns the full envelope and never raises; HTTP failures are
  `{"http_error": ...}` and empty bodies `{"empty": True}` dicts. The
  pack's one deliberate divergence is documented in `client.py`: the
  semantic layer (`call_tool` / describe wrappers) converts those
  sentinels into `UEClientError`, so a forgotten check can't read as a
  silent success. Pack-only code (`verify.py` local helpers, describe
  wrappers) is now marked PACK-ONLY in its docs.

### Registry sync
- `registry/TOOLS-REGISTRY.md` re-mirrored from upstream and
  `registry.json` regenerated: **72 entries** (70 PROVEN, 1 DESIGNED,
  1 SUPERSEDED). The Pass 13 id collisions are resolved upstream
  (K3→L9, K4→L10, K5→L11, K6→L12; SYNC-GAPS G7) — `registry.json` flags
  **zero** duplicate ids. Upstream also fixed A3 (G6) and revved
  BRIDGE-PLUGIN-SPEC.md to v0.2 (G5) in the same pass.

### Tests
- New `tests/test_contracts_local.py` (20 checks): run_py/capture argument
  shapes, the rpc envelope + SSE contracts against a stub HTTP server, and
  the server-side tuple handling incl. both verbs' failure paths.
  `tests/smoke_mcp.py` and `tests/test_helpers_local.py` still pass.

### Known limitations at this version
- SYNC-GAPS G4 stays open by design: editor-backed tools still await a
  live-editor end-to-end run of the pack server (a proving-ground task).

## [0.1.0] — 2026-12-13

Initial packaging from the TreeWorld proving ground (passes 1–13).

### Added
- **MCP server** (`mcp-server/`, `xod-unreal-mcp`): 20 tools under the
  ok-contract. Implemented: `treebridge_add_variable` (verb 1, A1),
  `treebridge_add_component` (verb 2, A2), `verify_actor_grounded` (D1),
  `census_actors` (D10-aware), `scan_compile_log` (L6), 
  `describe_editor_toolsets` (B2). Stubbed with spec signatures: verbs 3–15
  (A3) + `treebridge_spawn_actor` (spec wall 6).
- **Helper library** (`helpers/`, `treebridge-helpers`): raw editor-MCP
  client (B2), editor facade (B1/H4), verification helpers (D1, D8, D10, L6).
  Clean-room rebuild from registry-recorded behavior — see docs/SYNC-GAPS.md G3.
- **Recipes** (`recipes/`): Blueprint DSL cheat-sheet (C1–C6 + UMG traps),
  placement/physics/streaming (D1–D6, D10, D11, B3, B4), characters
  (B5–B7, L1–L3, L7, L8), world systems (F1, J1, L5), PCG + terrain
  (G1–G3, D7–D9, D12), verification + filming (H1–H4, E1, E2, G4).
- **Registry track**: `registry/TOOLS-REGISTRY.md` mirrored from upstream;
  `registry/registry.json` generated (63 entries: 61 PROVEN, 1 DESIGNED,
  1 SUPERSEDED; duplicate ids K3/K4/K5 flagged, see SYNC-GAPS G7);
  `tools/sync_registry.py` is the generator.
- **Driver Crash Companion** (`driver-crash-companion/`): diagnostics,
  mitigation checklist, recovery runbook for the NVIDIA 617.42 editor-crash
  family. Separate from the tool code; no fix claimed.
- **Docs**: pack design + iteration protocol + Xod integration spec
  (including the update-feed contract and the gap-log rule).
- **Plugin staging** (`plugin/TreeBridge/`): SYNC-NEEDED.md only — the C++
  source still lives on the proving-ground machine (SYNC-GAPS G1).

### Known limitations at this version
- No live-editor end-to-end test of editor-backed tools yet (SYNC-GAPS G4);
  smoke tests cover startup, tool listing, and the ok-contract including
  the editor-unreachable path.
- Verb 1's in-editor Python symbol is unconfirmed (SYNC-GAPS G2).
