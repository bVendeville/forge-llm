# API Reference

Complete reference for the Python wrapper. For the design behind it see
[ARCHITECTURE.md](ARCHITECTURE.md); to route more decisions to Python see
[EXTENDING.md](EXTENDING.md).

- [Top-level functions](#top-level-functions)
- [`ForgeBridge`](#forgebridge)
- [`DeckBuilder`](#deckbuilder)
- [`ForgeGame`](#forgegame)
- [Decisions](#decisions) — `Decision`, `DecisionOption`, `DecisionType`, `Action`
- [Decision protocol reference](#decision-protocol-reference)
- [Game state](#game-state) — `GameState`, `PlayerState`, `CardState`, `ZoneState`, `ManaPool`, `StackItem`, `CombatState`, `Phase`, `Zone`
- [Java API (for extenders)](#java-api)

For the LLM-facing layer — the prose renderer (`render_state`,
`render_decision`, `render_log`, `build_prompt`), the `LLMAgent`, and the MCP
server — see **[LLM.md](LLM.md)**.

Everything in the table below is importable from the package root:

```python
from python_wrapper import (
    boot, ForgeBridge, ForgeGame, DeckBuilder,
    Decision, DecisionOption, DecisionType, Action,
    GameState, PlayerState, CardState, ZoneState, Phase, Zone,
)
```

---

## Top-level functions

### `boot(java_home=None, jvm_args=None) -> ForgeBridge`
Start the JVM and run Forge's headless bootstrap (card database, preferences, AI
profiles). **Call once per process** before creating games. ~2 seconds.

| Param | Type | Default | Notes |
|---|---|---|---|
| `java_home` | `str` | auto | Path to a Java 17+ install. Auto-detects common locations. |
| `jvm_args` | `list[str]` | `["-Xmx1g"]` | Extra JVM flags, e.g. `["-Xmx4g"]`. |

### `init_forge(java_home=None, jvm_args=None) -> ForgeBridge`
Start the JVM **only** (no card database). Useful if you just want to inspect
Java classes. Most users want `boot()`.

---

## `ForgeBridge`

A singleton managing the JVM and card database. Most methods are classmethods;
you rarely construct it directly.

| Member | Description |
|---|---|
| `ForgeBridge.start_jvm(java_home=None, jvm_args=None)` | Start the JVM with Forge on the classpath. Idempotent. |
| `ForgeBridge.init_forge_model(disable_deckgen=True)` | Run `FModel.initialize` (cards, prefs, AI profiles). Idempotent. |
| `ForgeBridge.get_card(name, set_code=None)` | Look up a Forge `PaperCard` by name (optionally a specific set). Raises `ValueError` if not found. |
| `ForgeBridge.is_initialized() -> bool` | Whether the JVM has started. |
| `ForgeBridge.find_forge_jars()` / `find_dependency_jars()` / `build_classpath()` | Classpath discovery (advanced). |

```python
card = ForgeBridge.get_card("Lightning Bolt")
print(card.getRules().getType(), card.getRules().getManaCost())   # Instant  R
```

### `load_deck(path) -> Deck`
Load a Forge `.dck` file, for example one of the precons in
`forge-gui/res/quest/precons/`, as a Forge `Deck`. Raises `FileNotFoundError`
if the file does not exist.

---

## `DeckBuilder`

Fluent builder for a Forge `Deck` from real cards.

```python
deck = (DeckBuilder("Mono-Red")
        .add_card("Lightning Bolt", 4)
        .add_card("Monastery Swiftspear", 4)
        .add_basic_lands(mountains=20)
        .build())
```

| Method | Description |
|---|---|
| `DeckBuilder(name="Python Deck")` | New builder. |
| `.add_card(name, count=1, set_code=None) -> self` | Add `count` copies to the main deck. |
| `.add_basic_lands(plains=0, islands=0, swamps=0, mountains=0, forests=0) -> self` | Add basic lands. |
| `.add_sideboard(name, count=1, set_code=None) -> self` | Add to the sideboard. |
| `.build() -> Deck` | Build the Forge `Deck`. |

You can pass a `DeckBuilder` directly to `ForgeGame.create_game` — it is built
for you. Unknown card names print a warning and are skipped.

---

## `ForgeGame`

The driver. A game progresses as a sequence of decisions: you read
`current_decision`, answer it, and the engine advances to the next one.

### Setup

#### `ForgeGame(auto_boot=True)`
Construct. With `auto_boot=True`, ensures the JVM and card database are ready.

#### `.create_game(deck1, deck2, player1_name="Player 1", player2_name="Player 2", starting_life=20, python_controls=(True, True), game_type="Constructed", seed=None, starting_seat=None) -> self`
Build and start a two-player game, then fetch the first decision.

| Param | Type | Notes |
|---|---|---|
| `deck1`, `deck2` | `Deck` or `DeckBuilder` | The two decks. |
| `player1_name`, `player2_name` | `str` | Display names. |
| `starting_life` | `int` | Both players. |
| `python_controls` | `(bool, bool)` | Per seat: `True` = driven from Python, `False` = Forge AI. `(True, False)` = you vs AI. |
| `game_type` | `str` | A Forge `GameType`, e.g. `"Constructed"`, `"Commander"`. |
| `seed` | `int \| None` | Reproducible deal. Each seat's library is shuffled, at game start and at every later shuffle, from its own generator seeded by `(seed, seat)`; the game thread's shared random stream is seeded too. Same decks, same seats and same seed give the same opening hands whoever pilots each seat. `None` = unseeded. See [EVAL.md](EVAL.md). |
| `starting_seat` | `int \| None` | `0` or `1` forces who takes the first turn, skipping the coin flip and the play/draw choice. `None` = normal procedure (the choice is then a decision like any other). |

### Decision flow

| Member | Returns | Description |
|---|---|---|
| `.current_decision` | `Decision \| None` | The pending decision, or `None` when the game is over. |
| `.get_legal_actions()` | `list[Action]` | The current decision's options as `Action`s (best for single-select decisions). |
| `.take_action(action_or_index)` | `self` | Answer a single-select decision by choosing one option (an `Action` or its index). Raises on combat decisions (use `declare_*`). |

### Raw responses (cover every decision type)

| Member | For | Description |
|---|---|---|
| `.respond_select(*indices)` | selection | Choose option index(es). Empty = pass / choose none. |
| `.respond_pairs(pairs)` | combat | `pairs` is a list of `(primary, secondary)` index tuples. |
| `.respond_number(n)` | `choose_number` | Answer with an integer in `[min, max]`. |
| `.respond_text(s)` | `choose_card_name` | Free-text answer (e.g. naming a card). |
| `.respond_order(indices)` | `order` / `scry` / `surveil` | Option indices in the desired order (scry/surveil: cards to keep on top, top-first). |
| `.respond_assign(pairs)` | `assign_damage` | `(option_index, amount)` pairs; `min==max==total` damage. |
| `.respond_flag(bool)` | yes/no | Boolean answer. |
| `.respond_pass()` | any optional | Pass priority / decline. |
| `.declare_attackers(pairs)` | `declare_attackers` | `pairs` = `[(attacker_index, defender_index), …]`. |
| `.declare_blockers(pairs)` | `declare_blockers` | `pairs` = `[(blocker_index, attacker_index), …]`. |

Each response method **submits and advances** to the next decision.

### Action space: constrained / unconstrained ("propose and be corrected")

By default the agent plays in the **constrained action space**: every decision
lists the legal moves. The **unconstrained action space** is for testing an
agent's own rules knowledge: the legal-move list is hidden and the agent
*proposes* moves freely; illegal proposals are **blocked with a reason** and
re-asked (never auto-resolved, never delegated to the AI). (Formerly "assisted"
and "blind" mode; the old names still work, see below.)

| Member | Description |
|---|---|
| `.set_action_space("constrained" \| "unconstrained")` / `.action_space` / `.is_unconstrained` | Choose the action space (default `"constrained"`). In the unconstrained space `current_decision` is redacted: `options`/`extra_options` empty, affordability hints stripped. `get_legal_actions()` and the index-based answers (`respond_select`, `respond_pairs`, `take_action`, `declare_*`) raise. |
| `.set_blind_mode(b)` / `.is_blind` | **Deprecated** aliases: `set_blind_mode(True)` = `set_action_space("unconstrained")`. |
| `normalize_action_space(action_space=None, blind=None)` | Module-level helper (`python_wrapper.action_space`): maps `"constrained"`/`"unconstrained"`, the old `"assisted"`/`"blind"`, or the old boolean `blind` to the canonical name. |
| `.respond_play(ref)` | Priority: propose a play by **card id or name/text** ("Lightning Bolt", a land name, an ability text). `None`/`"pass"` passes. Unknown/ambiguous/illegal → rejection with reason. |
| `.respond_choice(*refs)` | Any selection (targets, cards, modes, colours, costs, …) by id or name. Empty = decline. Order is preserved (scry order etc.). |
| `.respond_pairs_ref(pairs)` | Combat by refs: `(your creature, defender/attacker)`; for amount decisions: `(option ref, amount)`. |
| `respond_number` / `respond_text` / `respond_flag` / `respond_pass` | Work unchanged (`respond_flag` answers mulligans/confirms — Yes/No). |

Notes:
- **Rejections come from two layers**, indistinguishable to the agent (by
  design): unmatched/ambiguous refs are rejected locally; well-formed but
  illegal answers are rejected by the engine. Both re-surface the same decision
  with `rejection_reason` + incremented `attempt`.
- **Reveals stay visible**: `scry`/`surveil`/`order`/`divide_shield` keep their
  options — those lists are the *subject* of the question (cards you are
  looking at), not legal-move hints; you cannot order a list you cannot see.
- The ref-based methods also work in the constrained action space.
- Combine with `get_state(viewpoint=decision.player_id)` for a fully fair
  agent in the unconstrained action space.

### Agent loop

#### `.play(agent, max_decisions=1_000_000) -> str | None`
Run to completion, calling `agent(game, decision)` at each decision. The agent
**must** answer exactly once per call (via any `respond_*` / `take_action` /
`declare_*`); if it returns without answering, a `RuntimeError` is raised.
Returns the winner's name, or `None` for a draw **or** when `max_decisions` ran
out with the game still running; `game.decision_cap_reached` is `True` in the
second case, so a capped game is never mistaken for a draw.

```python
def agent(game, decision):
    if decision.type == DecisionType.PRIORITY:
        for a in game.get_legal_actions():
            if a.kind in ("land", "spell"):
                return game.take_action(a)
        game.respond_pass()
    else:
        game.respond_pass()      # naive: pass / decline everything else

winner = ForgeGame().create_game(d1, d2).play(agent)
```

### Status & state

| Member | Returns | Description |
|---|---|---|
| `.is_game_over()` | `bool` | Whether the game has ended. |
| `.winner_name` | `str \| None` | Winning player's name (`None` if not over / a draw). |
| `.get_winner()` | `int \| None` | Forge player id of the winner. |
| `.get_error()` | `str \| None` | Description of any exception that ended the game thread. |
| `.get_state(viewpoint=None)` | `GameState` | Snapshot of the game (see [Game state](#game-state)). `viewpoint=None` = omniscient (both hands visible; for debugging/replays). `viewpoint=<player_id>` = **that player's legal view**: opponent's hand, libraries and face-down cards hidden per the engine's visibility rules (revealed-hand effects, exile-face-down, own morphs all respected); hidden cards carry `id=-1` / `"[Hidden]"`. For a fair agent use `get_state(viewpoint=decision.player_id)`. |
| `.get_java_game()` | Forge `Game` | The raw Java game object (advanced; only read while paused at a decision). |
| `.set_mana_mode("auto"\|"ask")` | `self` | `"auto"` (default): the engine taps sources. `"ask"`: each payment surfaces a `pay_mana` decision (0 = Auto, or pick sources; the rest is auto-completed) — the client's manual/auto toggle. |
| `.set_auto_pass_when_no_plays(bool)` | `self` | Default `True`: priorities whose only action is Pass are skipped. `False`: every priority is surfaced. |

---

## Decisions

### `DecisionType` (enum of `str`)

All of these are **live** — emitted by the bridge and answered from Python.

| Member | Value | Answer with |
|---|---|---|
| `PRIORITY` | `"priority"` | `take_action` / `respond_pass` |
| `TARGET` | `"target"` | `respond_select` |
| `DECLARE_ATTACKERS` | `"declare_attackers"` | `declare_attackers` |
| `DECLARE_BLOCKERS` | `"declare_blockers"` | `declare_blockers` |
| `ASSIGN_DAMAGE` | `"assign_damage"` | `respond_assign` ((blocker, amount); `min==max==total`) |
| `ORDER` | `"order"` | `respond_order` (indices in order) |
| `MULLIGAN` | `"mulligan"` | `respond_select(1)` keep / `(0)` mull |
| `CHOOSE_CARDS` | `"choose_cards"` | `respond_select(*idx)` |
| `COST_SACRIFICE` | `"cost_sacrifice"` | `respond_select(*idx)` (sacrifice as a cost) |
| `COST_DISCARD` | `"cost_discard"` | `respond_select(*idx)` (discard as a cost) |
| `COST_EXILE` | `"cost_exile"` | `respond_select(*idx)` (exile as a cost) |
| `CHOOSE_ENTITY` | `"choose_entity"` | `respond_select(idx)` |
| `CHOOSE_SPELL` | `"choose_spell"` | `respond_select(idx)` |
| `CHOOSE_ABILITY` | `"choose_ability"` | `respond_select(idx)` |
| `CHOOSE_MODE` | `"choose_mode"` | `respond_select(*idx)` (modal spells) |
| `CHOOSE_NUMBER` | `"choose_number"` | `respond_number(n)` |
| `CHOOSE_COLOR` | `"choose_color"` | `respond_select(*idx)` |
| `CHOOSE_TYPE` | `"choose_type"` | `respond_select(idx)` (type/counter/keyword) |
| `CHOOSE_CARD_NAME` | `"choose_card_name"` | `respond_select(idx)` or `respond_text(name)` |
| `CHOOSE_PILE` | `"choose_pile"` | `respond_select(idx)` |
| `CHOOSE_STARTING_PLAYER` | `"choose_starting_player"` | `respond_select(idx)` |
| `SCRY` | `"scry"` | `respond_order(keep_on_top)` |
| `SURVEIL` | `"surveil"` | `respond_order(keep_on_top)` |
| `VOTE` | `"vote"` | `respond_select(idx)` |
| `CONFIRM` | `"confirm"` | `respond_select(1)` yes / `(0)` no |
| `PAY_MANA` | `"pay_mana"` | `respond_select(0)` = Auto, or source indices to tap now (manual mana mode only) |
| `DIVIDE_SHIELD` | `"divide_shield"` | `respond_pairs([(option, amount), …])` summing to `min` |
| `MANA_COMBO` | `"mana_combo"` | `respond_pairs([(color, amount), …])` summing to `min` |
| `UNKNOWN` | `"unknown"` | fallback for unrecognised types |

> **No AI fallback.** An invalid answer never falls through to the AI: the same
> decision is re-surfaced with `rejection_reason`/`attempt` set, indefinitely —
> handling that is the orchestrator's job. Mana is auto-tapped by default,
> exactly like the client's "auto" button; switch to per-payment source
> selection with `set_mana_mode("ask")`. See
> [EXTENDING.md](EXTENDING.md#the-cost-payment-path-routed-via-pythoncostdecision).

### `Decision`

| Field | Type | Description |
|---|---|---|
| `type` | `DecisionType` | The decision category. |
| `player_id` | `int` | Forge id of the player who must decide. |
| `prompt` | `str` | Human-readable prompt. |
| `min`, `max` | `int` | How many options to select (`min=0` ⇒ may select none). |
| `optional` | `bool` | Whether the decision may be declined. |
| `options` | `list[DecisionOption]` | The primary choices. |
| `extra_options` | `list[DecisionOption]` | Combat only: defenders (attackers step) / attackers (blockers step). |
| `source_card_id` | `int` | Card that triggered the decision, or `-1`. |
| `source_name` | `str` | Name of the source card/effect, or `""`. |
| `rejection_reason` | `str` | Non-empty when your previous answer to **this same decision** was invalid: the engine did not advance and is re-asking. The AI is never consulted — reacting is the orchestrator's job. |
| `attempt` | `int` | How many times this decision has been asked (0 on the first ask). |

Helpers: `.is_combat`, `.is_single_select`, `.option_by_game_id(id)`, and a
readable `str(decision)`.

### `DecisionOption`

| Field | Type | Description |
|---|---|---|
| `index` | `int` | Index used when answering. |
| `label` | `str` | Description (card name, ability text, "Pass", …). |
| `kind` | `str` | `pass`, `spell`, `land`, `ability`, `card`, `creature`, `planeswalker`, `player`, `attacker`, `defender`, `blocker`, `yes`, `no`. |
| `game_id` | `int` | Underlying card/player id, or `-1`. |
| `zone` | `str` | Zone of the option's card, when relevant. |

### `Action`
A thin view of one `DecisionOption` for single-select decisions, returned by
`get_legal_actions()`. Fields: `index`, `label`, `kind`, `decision_type`,
`game_id`; property `is_pass`.

---

## Decision protocol reference

How to answer each live decision type:

| `type` | `options` are | `extra_options` are | Answer with |
|---|---|---|---|
| `priority` | pass (index 0) + each legal, affordable play | — | `take_action(action)` or `respond_select(i)` / `respond_pass()` |
| `target` | legal targets | — | `respond_select(*idx)` (length in `min..max`) |
| `declare_attackers` | possible attackers | possible defenders | `declare_attackers([(atk_i, def_i), …])` |
| `declare_blockers` | possible blockers | the attackers | `declare_blockers([(blk_i, atk_i), …])` |
| `mulligan` | `[mulligan, keep]` | — | `respond_select(1)` keep / `respond_select(0)` mulligan |
| `choose_entity` | candidate cards/players | — | `respond_select(i)` |
| `choose_number` | (none) | — | `respond_number(n)` |
| `confirm` | `[no, yes]` | — | `respond_select(1)` yes / `respond_select(0)` no |

---

## Game state

`ForgeGame.get_state()` returns an immutable-ish snapshot of plain dataclasses
(safe to serialize, e.g. `dataclasses.asdict(state)`).

### `GameState`

| Field | Type | Description |
|---|---|---|
| `game_id` | `int` | Forge game id. |
| `turn` | `int` | Turn number. |
| `phase` | `Phase` | Current phase/step. |
| `active_player_id` | `int` | Whose turn it is. |
| `priority_player_id` | `int \| None` | Who currently has priority. |
| `players` | `list[PlayerState]` | Players still in the game. |
| `stack` | `list[StackItem]` | The stack, bottom-first. |
| `combat` | `CombatState` | Current combat, if any. |
| `is_game_over` | `bool` | — |
| `winner_id` | `int \| None` | Forge id of the winner. |

Helpers: `.get_player(id)`, `.get_active_player()`, `.get_priority_player()`,
`.get_battlefield()`, `.to_dict()`.

> **Note:** once a player loses, Forge removes them from the game's player list,
> so `players` may contain only the survivor near the end.

### `PlayerState`

| Field | Type | Description |
|---|---|---|
| `id` | `int` | Forge player id. |
| `name` | `str` | Display name. |
| `life` | `int` | Life total. |
| `poison_counters` | `int` | Poison. |
| `is_active` | `bool` | Whether it is this player's turn. |
| `has_lost` / `has_won` | `bool` | Outcome flags. |
| `mana_pool` | `ManaPool` | Floating mana. |
| `hand`, `library`, `battlefield`, `graveyard`, `exile`, `command` | `ZoneState` | The player's zones. `library` cards are hidden (counted only). |
| `lands_played_this_turn` | `int` | — |
| `max_hand_size` | `int` | Usually 7. |

> `has_priority` exists on the dataclass but is not populated by `get_state()`;
> use `GameState.priority_player_id` instead.

### `CardState`

| Field | Type | Description |
|---|---|---|
| `id` | `int` | Forge card id (stable within a game). |
| `name` | `str` | Card name (`"[Hidden]"` for library cards). |
| `zone` | `Zone` | Where it is. |
| `owner_id` / `controller_id` | `int` | Owner vs current controller. |
| `is_tapped` / `is_face_down` | `bool` | — |
| `power` / `toughness` | `int \| None` | For creatures (net values). |
| `loyalty` | `int \| None` | For planeswalkers. |
| `counters` | `dict[str, int]` | Counter name → count. |
| `attached_to_id` | `int \| None` | What this aura/equipment is attached to. |
| `attached_cards` | `list[int]` | Cards attached to this one. |
| `types` / `subtypes` | `list[str]` | Card types / subtypes. |
| `colors` | `list[str]` | Subset of `W U B R G`. |
| `mana_cost` | `str` | e.g. `"{1}{G}"`. |
| `damage` | `int` | Marked damage (creatures). |

Predicates: `.is_creature()`, `.is_land()`, `.is_instant()`, `.is_sorcery()`,
`.is_enchantment()`, `.is_artifact()`, `.is_planeswalker()`.

> `supertypes` and `abilities` fields exist but are not populated by the current
> converter.

### `ZoneState`
`zone_type: Zone`, `cards: list[CardState]`, `size: int`.

### `ManaPool`
`white, blue, black, red, green, colorless: int`; helpers `.total()`, `.is_empty()`.

### `StackItem`
`id: int`, `card_id: int | None`, `ability_name: str`, `controller_id: int`, `targets: list[int]`.

### `CombatState`
`is_combat_phase: bool`, `attacking_player_id`, `defending_player_id`,
`attackers: list[int]` (card ids), `blockers: dict[int, list[int]]`
(attacker id → blocker ids).

### `Phase` (enum)
`UNTAP, UPKEEP, DRAW, MAIN1, COMBAT_BEGIN, COMBAT_ATTACKERS, COMBAT_BLOCKERS,
COMBAT_FIRST_STRIKE, COMBAT_DAMAGE, COMBAT_END, MAIN2, END_OF_TURN, CLEANUP`.

### `Zone` (enum)
`HAND, LIBRARY, BATTLEFIELD, GRAVEYARD, EXILE, STACK, COMMAND`.

---

## Java API

For building other front-ends (e.g. an MCP server in another language) or
extending coverage. Package `forge.python` in `forge-gui`.

### `GameBridge`
```java
static GameBridge create(Deck d1, String n1, int life1, boolean python1,
                         Deck d2, String n2, int life2, boolean python2,
                         String gameTypeName);
void            start();                 // run the game on a daemon thread
DecisionRequest awaitDecision();         // block until a decision (or null when over)
void            submit(DecisionResponse r);
void            submitPass();
boolean         isGameOver();
boolean         isStarted();
Game            getGame();               // the Forge game (read while paused)
Match           getMatch();
DecisionChannel getChannel();
Throwable       getError();              // game-thread exception, or null
void            setAutoPassWhenNoPlays(boolean v);  // default true
void            setSeed(long seed);      // before start(): reproducible per-seat deals
void            setStartingSeat(int s);  // before start(): 0 or 1 plays first, -1 = normal
void            abortAsDraw();           // stop a runaway game, recorded as a draw
boolean         wasAborted();
```

### `DecisionChannel`
The hand-off. Game thread calls `ask(request)`; the consumer calls
`takeRequest()` then `submit(response)`. `markGameOver()` releases a waiting
consumer.

### `DecisionRequest`
Getters: `getType()`, `getPlayerId()`, `getPrompt()`, `getMin()`, `getMax()`,
`isOptional()`, `getOptions()`, `getExtraOptions()`, `getSourceCardId()`,
`getSourceName()`.

### `DecisionResponse`
Setters/getters for `indices` (`int[]`), `pairs` (`int[]`), `number` (`int`),
`flag` (`boolean`); factories `pass()`, `select(int...)`, `ofNumber(int)`,
`ofFlag(boolean)`, `ofPairs(int...)`.

### `Option`
Getters: `getIndex()`, `getLabel()`, `getKind()`, `getGameId()`, `getZone()`.
