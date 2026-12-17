# Blueprint DSL cheat-sheet

*Registry: C1, C2, C4, C5, the Pass 13 UMG entries (widget dialect, canvas
slots, 0×0 buttons). Context: Unreal's Python cannot author Blueprint graphs
at all (K3) — the MCP Blueprint DSL is the route, and its grammar is not
guessable. Every form below is compiler-proven; every trap cost real time.*

## The one rule to tattoo first (C1)

An `(if cond A B)` with **bare trailing statements has NO else** — the
trailing statements join the THEN branch. Spell the else explicitly:
`(else stmt ...)`. Prefer sequential single-branch `if`s for multi-way state,
each fully setting its locals.

## Working forms (C2)

- Member call head: `self.SetVisibility`, target pin named `self`.
- Member reads: `(self.LoadPanel)`. Enum values are plain strings (`"Visible"`).
- Struct field access goes through the break node (`GameplayStatics.BreakHitResult`).
- DSL writes **upsert**: rewriting one handler preserves the BP's other handlers.

## Save/load dialect pack (C4) — the canonical worked example

Proven in a full save/load round-trip (position/time/weather restored exactly):

- Create the function graph first from Python
  (`BlueprintEditorLibrary.add_function_graph`), then `Write` with
  `scope = "<FunctionName>"`. Check the normalized DSL the Write returns.
- **Parameters are referenced by BARE name** (`` `SlotIdx` ``), not
  `local.SlotIdx` (the compiler error says so). Declared locals do use `local.Name`.
- Authored names are mandatory: `Actor.K2_GetActorLocation`, not `GetActorLocation`.
- Member get on another object = call form with target positional:
  `` (`/Game/Path/BP.Member` _obj) ``. Member set:
  `(set `/Game/Path/BP.Field` _obj value)`.
- Class args: `class:/Game/Path/BP.BP_C`. Statics omit the hidden
  WorldContext pin: `(`GameplayStatics.GetPlayerPawn` 0)`.
- **Vectors:** `(make `Vector` ...)` FAILS (native make function) — use
  `(`KismetMathLibrary.MakeVector` x y z)`; split with the multi-output bind
  `(bind (_x _y _z) (`KismetMathLibrary.BreakVector` _v))`.
- Casts bind as expressions: `(bind _save (cast `/Game/Path/BP` _loaded))`.

## AnimBlueprint writes (C5)

- Scope `AnimGraph` accepts ONLY the single `(AnimGraph ...)` document; each
  state machine is a separate Write with **scope = the machine's name**.
- SequencePlayer/state forms: `(bind SequencePlayer_0 (`SequencePlayer` :`Sequence` /Game/Path/Anim.Anim))`,
  `(bind StateResult_0 (`StateResult` :`Result` SequencePlayer_0))`,
  transitions `(transition `From` `To` :`CrossfadeDuration` 0.2 (rule ...))`;
  rules read ABP vars as (`self.GroundSpeed`).
- EventGraph update event: `self.BlueprintUpdateAnimation` with
  `(params (DeltaTimeX :type "Float (single-precision)"))`. A cast result
  cannot head an IsValid branch — inline the cast as the target of the member
  read and let the writer normalize it (the ABP_Manny shape).

## Widget graphs + UMG traps (Pass 13 entries)

- Create-widget node is the special palette node `` `|CreateWidget` ``;
  `UserWidget.AddToViewport` is the add node. `GetAllWidgetsOfClass` exposes
  only [WidgetClass, TopLevelOnly] pins in this DSL — read the schema error,
  it prints the real pin list.
- Struct arguments go as keyword values; a positional struct after a `:self`
  keyword is an error. Struct field reads normalize to `(.x expr)`.
- **Tree-surgery order rule:** rewrite/delete any graph that references a
  widget BEFORE compiling after removing/recreating that widget, or the next
  compile breaks on the purged reference.
- **0×0 button trap:** a Button created as a direct VerticalBox child can
  arrange at 0×0 — it paints (Slate doesn't clip its child) but has no hit
  area. Put buttons in their own HorizontalBox rows. When a scripted button
  won't click, check its arranged size before its handler.
- **Border brush trap:** a Border whose brush `resource_object` is null
  paints NOTHING regardless of draw type or tint. Assign
  `/Engine/EngineResources/WhiteSquareTexture` + draw IMAGE.
- **CanvasPanelSlot point anchors:** with min == max anchors, the arranged
  size is `(Offsets.Right, Offsets.Bottom)` — Right/Bottom are the SIZE, not
  the far corner. A child you want auto-sized needs the slot's
  `auto_size = True`, or it arranges at 0×0 and vanishes silently.
- `remove_widget` / `toggle_widget_as_variable` take the widget **object**,
  not the UMGWidgetInfo.
- Key events delegate cleanly (`(event `Key|Tab` ...)`), and because BP
  functions are callable from Python by snake_case name, the *function* is
  the provable unit even when the keypress itself can't be synthesized (K2/K6).

## State without float variables (C3)

Until TreeBridge is installed: float member variables cannot be created from
Python (they crash the editor — K1). Store BP member state as **integers in
centimeters** (ticks for time); do float math inside graph expressions.
TreeBridge `SafeAddVariable` (registry A1) removes this constraint.
