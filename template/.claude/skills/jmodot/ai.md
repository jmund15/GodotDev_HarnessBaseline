# AI Systems

## Hierarchical State Machine (HSM)

### Why This Exists
Declarative, data-driven state logic. States and transitions are defined as Resources in the editor, not hardcoded if/else chains. This makes behavior visible, editable, and reusable.

### Mental Model
States are Nodes. A state says when it takes over (`EntryRules`), how hard it is to break into (`Guard`), and which moves only it makes (`Transitions`). On each physics tick the running state asks its moves in order, and the first one whose conditions all pass and that is not refused happens.

```
sibling EntryRules, in scene-tree order (skipped when the Guard stops them) → own Transitions[]
```

| `EntryRule.Strength` | Takes over a running state whose `Guard` is |
|---|---|
| Normal | Open |
| Strong | Open, Steady |
| Unstoppable | Open, Steady, Locked |

Nothing takes over a Final state. The guard in force is the highest among the running state and the states active inside it. The state's `Takeovers` line in the inspector shows the result; `StateMoves` computes it from the scene without running the game.

### HSM vs Behavior Tree - When to Use Which

| Use HSM when... | Use Behavior Tree when... |
|-----------------|---------------------------|
| Mode-switching (Idle → Combat → Flee) | Complex action sequences |
| Clear state boundaries | Reactive, interruptible tasks |
| Transitions based on world state | Priority-based decisions |
| One thing at a time | Parallel behaviors needed |

### Rules

1. **Rules and transitions are stateless** - They're shared resources, don't store per-instance data
2. **Conditions are pure** - Read BB/world state, never modify it
3. **Put an interrupt on the state it leads to, as a `StateEntryRule`** - Then every sibling, a new one included, can be interrupted by it with no list to update. Use a `StateTransition` for a move only one state makes, and for a target outside the compound
4. **`Urgent` bypasses `CanExit()`** - On by default for an entry rule, off for a transition
5. **Order decides ties** - Place the state that must win higher in the scene tree. A move that `CanExit()` refuses does not block the moves behind it. A compound warns when a state with an entry rule sits above one whose rule is Unstoppable
6. **For either-or, add a second rule or transition** - All conditions of one must pass, and one with no conditions never happens
7. **Leave a state's "where next" empty for "go back"** - A state that ends itself calls `Finish(next)`. Empty goes to the compound's start state: `InitialSubState`, or the first child with no entry rules when that is empty too
8. **Set how the body moves on the state** (`MovementStrategyOverride`) - It is held from before `OnEnter` until the state is left. The movement processor has one override slot, so a step under that state that also asks for it is refused, and warns

### Anti-Patterns

**Logic in conditions:**
```csharp
// BAD - condition has side effects
public override bool Check(Node agent, IBlackboard bb) {
    bb.Set(BBDataSig.CurrentTarget, agent);  // NO! Check() must be side-effect-free
    return true;
}
```
What uses a check up (e.g. lowering a one-shot flag) belongs in `OnUsed(agent, bb)`, which runs once the move is made or the step starts. `rules/hsm_bt_patterns.md` §AICondition Authoring owns writing a check; every check extends `AICondition` and fits a move and a tree step alike.

---

## Behavior Trees

### Why This Exists
For complex, sequential action chains that need to be interruptible. Better than HSM when you have "do A, then B, then C" logic that can fail/restart at any step.

### Mental Model
Tree of tasks evaluated top-down. Composites (Sequence, Selector) control flow. Leaf tasks do actual work. Each task returns Success/Failure/Running.

A tree runs under a `BTState`, which decides what its end means. With nothing set, the tree starts over in place and the state is not left. `OnSuccessGoTo` and `OnFailureGoTo` send the state on instead; the ended tree then stays stopped until the state leaves.

### Composites

| Composite | Behavior |
|-----------|----------|
| **Sequence** | Run children in order. Fail on first failure. |
| **Selector** | Run children in order. Succeed on first success. |
| **Parallel** | Run all children simultaneously. |

### A Step's Own Fields

Every step (`BehaviorTask`, composites included) carries its own checks and clocks. Reach for these before writing a check or a wrapper step.

| Field | What it does |
|---|---|
| `StartWhen` | All must be true to start the step. Not looked at again |
| `RunWhile` | All must be true to start. The step fails on the first physics tick one is false |
| `TimeLimit`, `RandomExtra` | Seconds the step may run, plus up to this much more, rolled on each start. 0 means no limit |
| `WhenTimeIsUp` | Whether running out of time fails or succeeds |
| `Cooldown` | Seconds before the step can start again after it succeeds. The rest goes on while the state is left |

- **An attack's range check goes in `StartWhen`, its hit check in `RunWhile`** - A target that steps out of range then does not cut the swing short, and a hit does.
- **`ConditionsMet()` answers "could this step start now?"** - It covers the cooldown and both lists, so a `ReactiveSelector` does not switch to a resting step.
- **A cooldown several steps or systems share stays a check** - `BBCooldownReadyCondition` reading a `CooldownChannel`.
- **A step that runs until something stops it overrides `EndsItself` to false** - The Inspector then warns where a sibling would wait on it for good. A composite says when that is so in `DescribeStarvationBy`. A time limit ends the step anywhere; a `RunWhile` check ends it under a selector.
- **`WhyNotStarted` says which check refused a step** - The tree view shows it beside the step, and the log has a Debug line when the refusing check changes. A check whose `RowText` does not say enough overrides `Sees`, such as "target at 4.2 m".

### Rules

1. **Tasks are stateless between runs** - Reset state in `OnEnter()` (`Enter()`, `Exit()` and `Process*` are the framework's wrappers; never override them)
2. **Return Running for multi-frame work** - Don't block in `OnProcessPhysics()`, where gameplay runs
3. **`OnExit()` cleans up** - Cancel animations, timers, etc.
4. **Give a tree that can fail at once something that takes time** - A Selector's last child, such as a `Lag`. A tree that ends as it starts is run again up to a cap per frame and then once per frame, which holds the frame together but does no work
5. **Keep a tree from being interrupted with its state's `Guard`** - The tree has no lock of its own

---

## Perception System

### Why This Exists
Decouples "sensing" from "deciding". Sensors fire events when they detect things. A memory bank stores what was seen and decays over time.

### Mental Model
```
Sensors fire PerceptUpdated → PerceptionManager stores in memory → memory decays → AI queries memory
```

This allows AI to "forget" things not recently seen, enabling behaviors like search patterns when target is lost.

### Rules

1. **Sensors are autonomous** - They fire events, don't care who's listening. The manager hears every sensor on its entity, so there is no list to fill; an entity nested inside keeps its own
2. **Memory has decay** - A sensor's empty decay slot uses the manager's default; fill it only where this sense forgets differently
3. **Query memory, not sensors** - AI decisions use the memory bank
4. **The manager forgets on its own** - It makes its own cleanup timer; a scene adds none
5. **A reader of the main target says when nothing publishes it** - The publisher is a `[Tool]` script that implements `IPrimaryTargetPublisher`. A new reader reports `ConfigWarnings.PrimaryTargetPublisher`: a resource from `IAgentConfigurationWarnings`, a node from `_GetConfigurationWarnings`. The warning never stops a run

---

## Navigation & Steering

### Why This Exists
Utility-based movement decisions. Instead of "move toward target", you have multiple Considerations that score each direction. Highest score wins.

### Mental Model
```
Considerations score directions → Modifiers apply personality → sum scores → pick best direction
```

### Key Concepts

- **Consideration**: Scores directions based on world state (seek target, avoid danger)
- **Modifier**: Adjusts scores based on personality (aggressive AI weights attack directions higher)
- **DirectionSet**: The discrete directions being scored — a `DirectionSet3D` Resource family (`Dir4`/`Dir8`/`Dir16`/`Custom` variants, 2D mirrors exist)

### Rules

1. **Considerations are stateless** - Same input → same scores
2. **Modifiers are personality** - Use them to differentiate AI types
3. **Sum all considerations** - Final direction is highest combined score
4. **A creature's own terms go in Extra Considerations** - Editing the inherited `Considerations` replaces the whole list; edit it only to drop or swap a standing term
5. **Path following needs no setup** - An entity with an `AINavigator3D` gets the default nav-path term; fill `_navPathConsideration` only to change its weight

---

## Movement Steps — MoveAction & Goals

### Why This Exists
One BT action carries both halves of movement: a goal that owns WHERE the agent goes and WHEN the step ends, and the style terms that bend HOW it gets there.

### Mental Model
```
MoveAction
├── Goal (MovementGoal3D)       → destination + completion; registers as one steering term
└── Style terms (considerations) → how it gets there
```

### Key Concepts

- **Goal families**: `MovementGoal3D` → `TargetedMovementGoal3D` (typed target) → `SteeredGoal3D` (weighted scoring). Built-ins: `OrbitGoal3D`, `ApproachGoal3D`, `NavApproachGoal3D`, `HoldRangeGoal3D`, `RetreatGoal3D`, `FleeGoal3D`, `WaypointGoal3D`, `IdleGoal3D`.
- **Typed targets** (`Jmodot/Implementation/AI/Navigation/Targets/`): `TrackedTarget3D` follows a BB memory key (default `PrimaryTargetMemory`); `CategoryTarget3D` picks by category through a `TargetPolicy3D` (`NearestMemberPolicy3D`, `AllMembersPolicy3D`). An empty `Target` slot follows `PrimaryTargetMemory`.
- **Adapter-keyed runtime**: the action wraps the goal in a `GoalSteeringTerm` and resolves it through `AISteeringProcessor3D.GetOrCreateRuntime(adapter)`, so per-actor goal state never lives on the shared `Resource`.

### Rules

1. **A goal owns destination and completion; considerations are style only** - a consideration that decides when the step ends belongs in the goal.
2. **A new goal subtype implements `Advance` and, when it steers, `ScoreSample`** - subclass `SteeredGoal3D` for a steering goal or `MovementGoal3D` for a step that only completes.
3. **`ControlMode` other than `Full` claims the steering processor and releases it on exit** - `NavigationOnly` silences non-ambient style terms, so keep only ambient terms on that step.
4. **An unusable band or a set target on a single-member goal warns in the Inspector and throws at `Init`** - `Weight` 0 keeps the goal registered but pulls nothing, which the host also warns about.

---

## Utility AI - Composite Considerations

### Why This Exists
Complex utility calculations often need to combine multiple factors. Instead of writing custom code for each combination, `CompositeConsideration` provides flexible composition modes.

### Composition Operators

Enum: `ConsiderationOperator` in `Jmodot/Implementation/AI/UtilityAI/CompositeConsideration.cs` — 11 values (cite the file, don't trust stale tables):

| Operator | Formula | Use When |
|----------|---------|----------|
| **Average** | `Σ(scores)/n` | Balanced blend of factors (**exported default**) |
| **Add / Subtract / Multiply / Divide** | pairwise fold | Code comments suggest 2 considerations only |
| **Min** | `min(scores)` | Bottleneck determines outcome |
| **Max** | `max(scores)` | Any good reason suffices |
| **WeightedAverage** | `Σ(score*weight)/Σ(weight)` | Some factors matter more (missing weights default 1.0; empty `Weights` → plain average) |
| **Veto** | `0 if any≤0, else multiply` | Hard requirements that block if missing |
| **ThresholdGate** | `0 if any<Threshold, else average` | Filter low-confidence options (`Threshold` default 0.1) |
| **Random** | Per-agent deterministic child pick | Personality variety. NOT per-call randomness — derived from `BBDataSig.EntitySeed` via `EntityRngResolver`, so the pick is FIXED per agent (seed-determinism discipline, see `rules/jmodot_utilities.md` §JmoRng) |

Final result is clamped to [0, 1].

### Usage Examples

```csharp
// Veto: Any zero vetoes the whole thing
CompositeConsideration (Operator: Veto)
├── HasAmmoConsideration → 0.0  ← VETO!
├── HealthConsideration → 0.8
└── TargetDistanceConsideration → 0.9
Result: 0.0 (can't attack without ammo)

// WeightedAverage: Prioritize certain factors
CompositeConsideration (Operator: WeightedAverage)
├── DamageOutput (weight: 2.0) → 0.6
├── Risk (weight: 1.0) → 0.4
└── Cooldown (weight: 0.5) → 0.8
Result: (0.6*2 + 0.4*1 + 0.8*0.5) / 3.5 = 0.57

// ThresholdGate: Filter weak options
CompositeConsideration (Operator: ThresholdGate, Threshold: 0.3)
├── ConfidenceConsideration → 0.2  ← Below threshold!
├── OpportunityConsideration → 0.8
└── SafetyConsideration → 0.7
Result: 0.0 (confidence too low)
```

### Properties

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `Considerations` | `Array<UtilityConsideration>` | empty | Child considerations to combine (empty → score 0) |
| `Operator` | `ConsiderationOperator` | `Average` | How to combine scores |
| `Weights` | `Array<float>` | empty | Per-child weights (WeightedAverage only) |
| `Threshold` | `float` | `0.1` | Gate threshold (ThresholdGate only) |

---

## Blackboard Provisioning

Each component declares what it publishes; `EntityNodeComponentsInitializer` collects every
declaration in Phase 0, before any `IComponent.Initialize(bb)` runs, so a component resolving a
sibling from the blackboard always finds it.

```csharp
public partial class AISteeringProcessor3D : Node, IBlackboardProvider
{
    public (StringName Key, object Value)? Provision => (BBDataSig.SteeringComp, this);
}
```

### Rules

1. **Declare `IBlackboardProvider`, do not hand-wire** - a wiring component that discovers siblings
   and sets keys on their behalf fights Phase 0 and constructs its own `Blackboard` child, which the
   entity template scene (its `BlackboardGraph/Blackboard` node) already owns.
2. **One key per provider** - `Provision` returns a single pair; a component publishing two concepts
   is two components.
3. **Phase 0 re-runs on pooled reuse** - `Provision` is read again per activation, so return live
   state rather than a value captured at `_Ready`.

---

## Stat-Driven AI

AI reads stats so buffs, debuffs and per-creature stat sheets change behavior without code. AI attributes live in `Global/Attributes/AI/`. A sensor resizes from a stat only through its `_rangeDefinition`, as `NPCs/sight_sensor.tscn` does with `sight_range`.

| Component | Type | Purpose |
|-----------|------|---------|
| `StatConsideration` | Utility AI | Score based on stat value (normalized 0-1) |
| `StatConsiderationModifier` | Utility Modifier | Scale scores by stat via curve (`ResponseCurve` required) |
| `StatDrivenConsideration3D` | Steering | Stat-driven behavior parameters (e.g., sight range) |

---

## Squad Formation System

Coordinated movement for groups of AI agents: [squad_formations.md](squad_formations.md).

---

## Integration Points

- HSM states receive **BB** in `Init()` - query for services
- States can run **BT** for complex sub-behaviors (BTState)
- Perception feeds into **BB** values that conditions check
- Navigation outputs to **MovementProcessor** for execution
- **IBlackboardProvider** components publish their BB keys in ENCI Phase 0, before any `Initialize` runs
