# Architecture & Design

This document explains *how* the Python wrapper drives a real Forge game, and
*why* it is built the way it is. If you only want to use it, the
[README](../README.md) and [API reference](API.md) are enough; read this if you
want to understand the internals, extend decision coverage, or build an MCP
server on top.

- [The goal](#the-goal)
- [Why a Java bridge is unavoidable](#why-a-java-bridge-is-unavoidable)
- [Which controller to build on (and the deadlock that decided it)](#which-controller-to-build-on)
- [Component overview](#component-overview)
- [The decision hand-off and threading model](#the-decision-hand-off-and-threading-model)
- [Game lifecycle](#game-lifecycle)
- [The decision protocol](#the-decision-protocol)
- [How a chosen play is executed](#how-a-chosen-play-is-executed)
- [Affordability filtering](#affordability-filtering)
- [The headless bootstrap (`FModel.initialize`)](#the-headless-bootstrap)
- [No AI fallback: validate → reject → re-ask](#no-ai-fallback-validate--reject--re-ask)
- [File map](#file-map)

---

## The goal

Run a complete, rules-accurate game of *Magic: The Gathering* in which **every
decision is made from Python**, so that a policy — ultimately an LLM, reached
through an interface such as an MCP server — can play. Forge already implements
the entire rules engine (the stack, priority, triggers, replacement effects,
state-based actions, layers, combat, ~30k cards). We do **not** want to
re-implement any of that; we want to *plug into* Forge's decision points.

## Why a Java bridge is unavoidable

Forge decides things by calling methods on a per-player **`PlayerController`**.
There are two built-in implementations:

| Controller | Used by | Interactive? |
|---|---|---|
| `PlayerControllerHuman` (in `forge-gui`) | the GUI | yes — blocks on a UI input queue |
| `PlayerControllerAi` (in `forge-ai`) | the AI | no — computes decisions in-process |

To control a player from Python we need a *third* `PlayerController` that asks
Python. The natural idea is to implement it in Python with JPype. **That does
not work:** JPype can implement Java *interfaces* (via `JProxy`), but it cannot
subclass an abstract Java *class*, and `PlayerController` is an abstract class
with 108 abstract methods. So a small **Java** subclass must be compiled into
Forge. There is no pure-Python path. (We confirmed there is no `PlayerController`
interface to proxy, and that `PlayerControllerForTests` — Forge's own test
controller — is a compiled subclass, exactly the shape we need.)

## Which controller to build on

Our bridge could extend either built-in controller. The choice is forced by a
single fact about Forge's human-play code:

> Targeting and mana payment in the human path run through Forge's interactive
> **input system** (`TargetSelection` → `InputSelectTargets.showAndWait()`,
> `CostPayment` → `InputPayMana`). `showAndWait()` blocks the game thread on an
> input queue that is only ever fed by a running GUI thread.

Head-less, nothing feeds that queue, so reusing the human path (`HumanPlay`,
`PlayerControllerHuman`) would **deadlock** the moment a spell needs a target or
mana. Therefore the bridge extends **`PlayerControllerAi`**, the *non-interactive*
controller (the same one [`SimulateMatch`](../../forge-gui-desktop/src/main/java/forge/view/SimulateMatch.java)
uses to run AI-vs-AI games head-less). We override the handful of decision
methods we want Python to make; everything else keeps the AI's behaviour. A nice
consequence: **mana is paid automatically** (via `AiCostDecision`), so a policy
chooses *which* spell to cast and *what* to target, not which individual lands to
tap.

```
            ┌───────────────────────────┐
            │      PlayerController      │  abstract, 108 methods (forge-game)
            └───────────────┬───────────┘
              ┌─────────────┴───────────────┐
   ┌──────────▼──────────┐      ┌───────────▼────────────┐
   │ PlayerControllerHuman│      │   PlayerControllerAi   │
   │  (GUI, interactive)  │      │ (head-less, in-process)│
   └──────────────────────┘      └───────────┬────────────┘
                                              │ extends
                                  ┌───────────▼────────────┐
                                  │ PlayerControllerBridge │  ← ours: routes
                                  │  (asks Python; else AI)│    chosen decisions
                                  └────────────────────────┘    to Python
```

## Component overview

```mermaid
flowchart LR
    subgraph PY["Python process"]
        Policy["Your policy / LLM / MCP"]
        FG["ForgeGame<br/>(game_interface.py)"]
        Policy <--> FG
    end

    subgraph JVM["JVM (same process, via JPype)"]
        GB["GameBridge"]
        DC["DecisionChannel<br/>(SynchronousQueue hand-off)"]
        PCB["PlayerControllerBridge<br/>extends PlayerControllerAi"]
        ENG["Forge engine<br/>(Match.startGame on its own thread)"]
        GB --> DC
        PCB --> DC
        ENG --> PCB
        GB -. starts .-> ENG
    end

    FG -- "awaitDecision() / submit()" --> GB
    FG -- "read state while paused" --> ENG
```

Everything runs in **one OS process**: JPype loads the JVM in-process, so Python
calls Java directly and shares objects by reference (no serialization, no socket).

## The decision hand-off and threading model

`Match.startGame(game)` runs the **entire** game synchronously on its calling
thread, blocking inside the controller whenever it needs a decision. So
`GameBridge.start()` launches it on a dedicated **daemon Java thread**. The game
thread and the Python thread rendezvous through `DecisionChannel`, which is a
pair of single-slot `SynchronousQueue`s:

```mermaid
sequenceDiagram
    participant PY as Python (ForgeGame)
    participant CH as DecisionChannel
    participant GT as Forge game thread
    participant EN as Forge engine

    PY->>GT: GameBridge.start()
    activate GT
    GT->>EN: Match.startGame(game)
    EN->>GT: needs a decision (e.g. priority)
    GT->>CH: ask(request)  (put on requests, block on responses)
    PY->>CH: awaitDecision() → request
    Note over PY: inspect game state<br/>(safe: game thread is parked)<br/>run policy / LLM
    PY->>CH: submit(response)
    CH-->>GT: response
    GT->>EN: apply decision, resolve stack/triggers/SBAs…
    EN->>GT: needs next decision …
    Note over EN,GT: loop until game over
    GT->>CH: markGameOver()
    deactivate GT
    PY->>CH: awaitDecision() → null
    Note over PY: is_game_over() == True
```

Why this design is robust:

- **No Java→Python callbacks.** The game thread only ever calls *Java* (the
  queues). Python calls *Java* blocking methods (`awaitDecision`, `submit`).
  This sidesteps the usual JPype hazard of a foreign Java thread trying to
  acquire the Python GIL.
- **GIL is released while blocked.** JPype releases the GIL during blocking Java
  calls, so while Python waits in `awaitDecision()`, *other* Python threads keep
  running — which is exactly what an MCP server needs.
- **State reads are race-free.** Python only reads the Forge game while a
  decision is pending, i.e. while the game thread is **parked** inside
  `ask(...)`. Nothing mutates the game during that window.

## Game lifecycle

```mermaid
stateDiagram-v2
    [*] --> Created: GameBridge.create(...)
    Created --> Running: start()  (spawns game thread)
    Running --> Pending: engine reaches a decision
    Pending --> Running: submit(response)
    Running --> Over: Match.startGame returns
    Pending --> Over: game ends mid-decision (rare)
    Over --> [*]
    note right of Pending
        awaitDecision() returns the request.
        ForgeGame exposes it as current_decision.
    end note
    note right of Over
        awaitDecision() returns null.
        winner via game.getOutcome().
    end note
```

## The decision protocol

When the engine asks for something, `PlayerControllerBridge` builds a
**`DecisionRequest`** (plain Java getters Python reads), the Python side answers
with a **`DecisionResponse`** carrying *indices into the request's option list*
(or a number / flag / index-pairs). The bridge keeps the real Java game objects
keyed by index, so the wire only ever carries small integers and strings.

```mermaid
classDiagram
    class DecisionRequest {
        +String type
        +int playerId
        +String prompt
        +int min
        +int max
        +boolean optional
        +List~Option~ options
        +List~Option~ extraOptions
        +int sourceCardId
        +String sourceName
    }
    class Option {
        +int index
        +String label
        +String kind
        +int gameId
        +String zone
    }
    class DecisionResponse {
        +int[] indices
        +int[] pairs
        +int number
        +boolean flag
    }
    DecisionRequest "1" --> "*" Option
```

The eight decision **types** the bridge currently emits, and how each is
answered:

| `type` | When | `options` | `extraOptions` | Answer (`DecisionResponse`) |
|---|---|---|---|---|
| `priority` | a player has priority | pass + every legal, affordable play | — | `indices=[i]` (0 = pass) |
| `target` | a spell/ability needs targets | legal targets | — | `indices=[…]` (`min`..`max`) |
| `declare_attackers` | declare-attackers step | possible attackers | possible defenders | `pairs=[atk,def,…]` |
| `declare_blockers` | declare-blockers step | possible blockers | the attackers | `pairs=[blk,atk,…]` |
| `mulligan` | opening hand | `[mulligan, keep]` | — | `indices=[1]` keep / `[0]` mull |
| `choose_entity` | an effect chooses one card/player | the candidates | — | `indices=[i]` |
| `choose_number` | a number (e.g. X) | — | — | `number=n` (`min`..`max`) |
| `confirm` | a yes/no question | `[no, yes]` | — | `indices=[1]` yes / `[0]` no |

Every *other* Forge decision (≈99 controller methods) is **not** surfaced — the
inherited AI handles it. See [EXTENDING.md](EXTENDING.md) for the full coverage
matrix and how to route more.

## How a chosen play is executed

`priority` is the heart of it. The flow across the engine and bridge:

1. The engine's `PhaseHandler` gives a player priority and calls
   `controller.chooseSpellAbilityToPlay()`.
2. Our override **enumerates** the legal plays — for every card in the player's
   Hand, Battlefield, Graveyard, Exile, Command and Library it collects
   `card.getAllPossibleAbilities(player, true)` (exactly what the GUI shows),
   drops mana abilities, and keeps only [affordable](#affordability-filtering)
   ones. It surfaces them as a `priority` decision and returns the chosen
   `SpellAbility` (or `null` to pass).
3. The engine then calls `controller.playChosenSpellAbility(sa)`. Our override
   delegates to **`ComputerUtil.handlePlayingSpellAbility(player, sa, game,
   chooseTargets)`**, which:
   - moves the spell to the stack,
   - resolves modes/splice if any,
   - runs our `chooseTargets` callback → `chooseTargetsFor(sa)` (a `target`
     decision routed to Python, with AI fallback),
   - **pays all costs automatically** via `CostPayment.payComputerCosts(new
     AiCostDecision(...))` — including tapping lands for mana,
   - adds the spell to the stack and unfreezes it.
4. The engine resolves the stack, fires triggers, checks state-based actions,
   advances phases — all on its own. Control returns to step 1 for the next
   priority.

```mermaid
sequenceDiagram
    participant EN as PhaseHandler
    participant BR as PlayerControllerBridge
    participant PY as Python
    EN->>BR: chooseSpellAbilityToPlay()
    BR->>BR: enumerate legal + affordable plays
    BR->>PY: priority decision
    PY-->>BR: pick option i (or pass)
    BR-->>EN: return [sa] (or null)
    EN->>BR: playChosenSpellAbility(sa)
    BR->>EN: handlePlayingSpellAbility(…, chooseTargets)
    EN->>BR: chooseTargets ⇒ chooseTargetsFor(sa)
    BR->>PY: target decision
    PY-->>BR: pick target(s)
    Note over EN: pay costs via AiCostDecision (auto mana),<br/>put on stack, resolve, triggers, SBAs
```

## Affordability filtering

Forge's `getAllPossibleAbilities(..., removeUnplayable=true)` filters by *timing
and zone*, but not by whether you can actually **pay**. If we surfaced an
unaffordable spell and the policy picked it, `handlePlayingSpellAbility` would
fail at payment — and Forge's rollback only restores a card whose captured zone
was the stack, so a hand spell could get stranded. To keep the action list
genuinely *legal*, the bridge additionally checks
`ComputerUtilMana.canPayManaCost(sa, player, 0, false)` for every non-land play.
Result: the `priority` options are exactly the plays you can make right now, and
there are no failed casts.

## The headless bootstrap

Before any game, `python_wrapper.boot()` runs Forge's standard
`FModel.initialize(...)` — the same call `SimulateMatch` uses — which loads
preferences, the card database, editions, translations and AI profiles. Two
notes:

- The **core engine (`forge-game`) does not depend on `FModel`**, but the
  `forge-gui` helpers we build on (and the AI) read `FModel.getPreferences()`,
  so the bootstrap is required.
- It runs head-less against a minimal `IGuiBase` proxy (set up in
  `forge_bridge.py`); we pass an `adjustPrefs` that disables the slow
  deck-generation matrices, so the whole thing takes ~2 seconds.

## No AI fallback: validate → reject → re-ask

Every answer from the orchestrator is **validated** (index bounds, counts,
per-pair combat legality via `canAttack`/`canBlock` plus whole-declaration
validation, target-number validity, number ranges, card-name lookups). An
invalid answer never falls through to the AI: the engine does not advance, and
the **same** `DecisionRequest` is re-surfaced with `getRejectionReason()` and
`getAttempt()` set. This loops indefinitely — deciding what to do with a
repeated rejection (re-prompt the model, log, escalate, abandon) is explicitly
the **orchestrator's** job, which can watch `attempt` climb.

Two answer conventions are *valid* rather than rejected:

- an empty answer on an **optional** decision = pass / decline;
- an empty answer on a cast's mandatory targeting or a `cost_*` payment =
  **cancel the spell** — it is rolled back, and the explanation arrives as the
  `rejection_reason` of the next `priority` decision (the client's Cancel
  button, surfaced programmatically).

The inherited `PlayerControllerAi` is used in exactly two places:

1. **AI seats** — `python_controls=(True, False)` gives that seat a `null`
   channel, so it plays as a plain AI; and
2. **auto-mana completion** — the "auto" half of the manual/auto mana toggle
   (`setManaAsk`), mirroring the client's auto-tap button.

## File map

**Java** — [`forge-gui/src/main/java/forge/python/`](../../forge-gui/src/main/java/forge/python)

| File | Role |
|---|---|
| `GameBridge.java` | Top-level facade: build the `Match`, run it on a thread, `awaitDecision`/`submit`. |
| `PlayerControllerBridge.java` | `extends PlayerControllerAi`; overrides the decisions routed to Python. |
| `LobbyPlayerBridge.java` | `LobbyPlayer`/`IGameEntitiesFactory` that creates bridge controllers. |
| `DecisionChannel.java` | Thread-safe game-thread ↔ Python hand-off. |
| `DecisionRequest.java` / `DecisionResponse.java` / `Option.java` | The decision protocol. |

**Python** — [`python_wrapper/`](..)

| File | Role |
|---|---|
| `forge_bridge.py` | JVM startup, classpath, headless `IGuiBase`, `FModel.initialize`, card lookup. |
| `game_interface.py` | `ForgeGame` (the driver) and `DeckBuilder`. |
| `decisions.py` | `Decision`, `DecisionOption`, `DecisionType`, Java→Python conversion. |
| `actions.py` | `Action` (a single-select option). |
| `game_state.py` | Observation dataclasses (`GameState`, `PlayerState`, `CardState`, …). |
