# Extending decision coverage

The bridge routes **every player-facing decision** to Python. There is **no AI
fallback**: an invalid answer is rejected with a reason and the same decision is
re-asked (see [ARCHITECTURE.md](ARCHITECTURE.md#no-ai-fallback-validate--reject--re-ask)).
The built-in AI acts only for seats explicitly configured as AI, and as the
"auto" half of the mana toggle. This guide shows what is covered and how to
route anything new.

- [Coverage matrix](#coverage-matrix)
- [Anatomy of a routed decision](#anatomy-of-a-routed-decision)
- [Worked example: route end-of-turn discard](#worked-example-route-end-of-turn-discard)
- [Rebuild & test](#rebuild--test)

---

## Coverage matrix

`PlayerController` declares 108 methods. The bridge overrides ~45 of them to ask
Python; the rest are either pure notifications (no choice) or belong to the
spell **execution / cost-payment** path (see below). Any routed decision that
Python can't satisfy falls back to the AI so the game stays legal.

### Routed to Python (the player's choices)

| Area | `DecisionType` | `PlayerController` methods |
|---|---|---|
| Priority | `priority` | `chooseSpellAbilityToPlay`, `getAbilityToPlay` |
| Targeting | `target` | `chooseTargetsFor`, `chooseTarget` |
| Combat | `declare_attackers` / `declare_blockers` / `assign_damage` / `order` | `declareAttackers`, `declareBlockers`, `assignCombatDamage`, `orderBlockers`, `orderAttackers`, `exertAttackers`, `enlistAttackers` |
| Mulligans | `mulligan` / `choose_cards` / `confirm` | `mulliganKeepHand`, `tuckCardsViaMulligan`, `confirmMulliganScry`, `chooseStartingHand`, `chooseSaToActivateFromOpeningHand` |
| Modes & X | `choose_mode` / `choose_number` | `chooseModeForAbility`, `announceRequirements`*, `chooseNumber` (×2), `chooseNumberForCostReduction`, `chooseNumberForKeywordCost` |
| Pick cards | `choose_cards` / `choose_entity` | `choosePermanentsToSacrifice`, `choosePermanentsToDestroy`, `chooseCardsForEffect`, `chooseEntitiesForEffect`, `chooseSingleEntityForEffect`, `chooseCardsToDiscardFrom`, `chooseCardsToDiscardToMaximumHandSize`, `chooseCardsToDelve`, `chooseCardsToRevealFromHand`, `chooseCardsForSplice`, `chooseSingleCardForZoneChange`, `chooseCardsForZoneChange`, `chooseManaFromPool` |
| Pick spells/effects | `choose_spell` / `choose_ability` | `chooseSingleSpellForEffect`, `chooseSpellAbilitiesForEffect`, `chooseSingleReplacementEffect`, `chooseSingleStaticAbility` |
| Faces / names | `choose_entity` / `choose_card_name` | `chooseSingleCardFace`, `chooseSingleCardState`, `chooseCardName` (×2) |
| Colours / types | `choose_color` / `choose_type` | `chooseColor`, `chooseColorAllowColorless`, `chooseColors`, `chooseCounterType`, `chooseSomeType`, `chooseKeywordForPump`, `chooseProtectionType` |
| Library ordering | `scry` / `surveil` / `order` / `confirm` | `arrangeForScry`, `arrangeForSurveil`, `willPutCardOnTop`, `orderMoveToZoneList`, `orderCosts`, `chooseOptionalCosts` |
| Triggers | `target` / `order` / `confirm` | `playTrigger` (ETB-style trigger **targeting**), `orderAndPlaySimultaneousSa` (stack ordering of simultaneous triggers), `confirmTrigger`, `playSaFromPlayEffect` (cascade-style "you may cast") |
| Mana | `pay_mana` | `payManaCost` + the mana cost part — only in `set_mana_mode("ask")`; Auto otherwise |
| Exotic | various | convoke/improvise (`chooseCardsForConvokeOrImprovise` — you pick the cards, shard mapping is mechanical), `payCostToPreventEffect`, `payCostDuringRoll`, `payCombatCost`, `confirmPayment`, `divideShield` (`divide_shield`), `specifyManaCombo` (`mana_combo`), assist (`helpPayForAssistSpell`, `choosePlayerToAssistPayment`), contraptions (`chooseContraptionsToCrank`, `chooseSector`, `chooseSprocket`), planar dice (`choosePDRollToIgnore`, `chooseRollToSwap`), `chooseNewTargetsFor`, `chooseCardsForEffectMultiple`, `orderBlocker`, `chooseCardsToDiscardUnlessType`, card naming by text (`chooseCardName`/`chooseSingleCardFace` with predicate — validated against the card database), `confirmBidAction`, stickers (`chooseSticker` and `chooseStickerNamePosition` as `choose_type`, `chooseCardToKeepStickers` as `choose_entity`) |
| Misc | `confirm` / `choose_pile` / `vote` / `choose_starting_player` | `confirmAction`, `confirmReplacementEffect`, `confirmStaticApplication`, `chooseBinary`, `chooseFlipResult`, `chooseCardsPile`, `vote`, `chooseStartingPlayer`, dice (`chooseRollToIgnore`, `chooseRollToModify`, `chooseDiceToReroll`, `chooseRollSwapValue`) |

\* `announceRequirements` is routed and fires for effects that call it (e.g.
"choose a number", bid life).

`chooseCardsToDiscardFrom` (Thoughtseize, Duress, ...) receives the hand the
effect revealed as a `DelayedReveal`; its cards are named in the prompt
(`revealed: ...`), including those that cannot be picked. `sideboardsByItself`
is pinned to `false`, so the Forge AI never sideboards for an LLM seat.

### No AI fallback — reject / re-ask

An invalid answer (bad index, wrong count, illegal combat pair, out-of-range
number, unknown card name, …) does **not** advance the game and does **not**
consult the AI. The same decision is re-surfaced with
`decision.rejection_reason` and `decision.attempt` set — indefinitely, until a
valid answer arrives. It is the **orchestrator's** job to react (fix the
answer, log, escalate, abandon). Two deliberate "valid answer" conventions:

- an **empty answer** on an *optional* decision means pass/decline;
- an **empty answer** on a cast's mandatory targeting or on a `cost_*` payment
  means **cancel the spell** — it is rolled back and the reason appears as the
  `rejection_reason` of the next `priority` decision (mirroring the client's
  Cancel button).

### The cost-payment path (routed via `PythonCostDecision`)

When a chosen spell/ability is put on the stack, `PlayerControllerBridge` mirrors
`ComputerUtil.handlePlayingSpellAbility` but pays via
[`PythonCostDecision`](../../forge-gui/src/main/java/forge/python/PythonCostDecision.java)
(a subclass of `AiCostDecision`). What that routes:

| Cost | `DecisionType` | Behaviour |
|---|---|---|
| **X when casting** (Fireball, Stroke of Genius, ...) | `choose_number` | You pick X, bounded to what's affordable; the mana is then paid per the mana mode. |
| **Sacrifice as a cost** (Fling, ...) | `cost_sacrifice` | You choose which permanent(s); empty answer cancels the spell. |
| **Discard as a cost** | `cost_discard` | You choose which card(s); empty answer cancels. |
| **Exile as a cost** | `cost_exile` | You choose which card(s); empty answer cancels. |
| **Mana** | `pay_mana` | **Your choice of auto or manual**, like the client: default `"auto"` taps for you; `set_mana_mode("ask")` surfaces each payment (option 0 = Auto, or pick the sources to tap now — any remainder is auto-completed, exactly like pre-tapping lands). |

### Not routed (deliberately)

| What | Why |
|---|---|
| Deterministic cost variants (pay-from-source, "All", random discard, exile from the top of the library) | no choice exists — the rules fully determine the payment |
| `sideboard` | between-games; the wrapper plays single-game matches |
| ante (`chooseCardsYouWonToAddToDeck`) | ante is disabled by default |
| notifications (`reveal`, `notifyOfValue`, …) and engine plumbing (`awaitNextInput`, …) | nothing to decide |

---

## Anatomy of a routed decision

Every routed method follows the same five steps, in
[`PlayerControllerBridge`](../../forge-gui/src/main/java/forge/python/PlayerControllerBridge.java):

```java
@Override
public <ReturnType> theDecisionMethod(... engine args ...) {
    // 1. Fall back to the AI when Python isn't driving this seat.
    if (!channelActive()) {
        return super.theDecisionMethod(... engine args ...);
    }
    // 2. Enumerate the legal options as Option objects (index → real object).
    List<Option> options = new ArrayList<>();
    // ... build from the engine args ...

    // 3. Build a DecisionRequest and block until Python answers.
    DecisionRequest req = new DecisionRequest("my_type", player.getId(),
            "prompt", min, max, optional, options, extraOptions, sourceId, sourceName);
    DecisionResponse resp = ask(req);

    // 4. Map the response (indices / pairs / number / flag) back to a return value.
    // ... use resp.getIndices() etc. ...

    // 5. Return something legal; if Python's answer is unusable, fall back to super.
}
```

On the Python side, add the matching `type` string to
[`DecisionType`](../decisions.py) (or it surfaces as `DecisionType.UNKNOWN`) and
handle it in your policy.

---

## Worked example: route end-of-turn discard

Goal: let Python choose which cards to discard when a player ends the turn with
more than `max_hand_size` cards. The engine method is
`CardCollection chooseCardsToDiscardToMaximumHandSize(int numDiscard)`.

### 1. Java — override the method

Add to `PlayerControllerBridge.java`:

```java
@Override
public CardCollection chooseCardsToDiscardToMaximumHandSize(final int numDiscard) {
    if (!channelActive() || numDiscard <= 0) {
        return super.chooseCardsToDiscardToMaximumHandSize(numDiscard);
    }
    final CardCollection hand = new CardCollection(player.getCardsIn(ZoneType.Hand));
    final List<Option> options = new ArrayList<>();
    for (int i = 0; i < hand.size(); i++) {
        final Card c = hand.get(i);
        options.add(new Option(i, c.toString(), "card", c.getId(), "Hand"));
    }
    final DecisionRequest req = new DecisionRequest("choose_cards", player.getId(),
            "Discard down to maximum hand size: choose " + numDiscard + " card(s).",
            numDiscard, numDiscard, false, options, null, -1, "");
    final DecisionResponse resp = ask(req);

    final CardCollection chosen = new CardCollection();
    for (final int idx : resp.getIndices()) {
        if (idx >= 0 && idx < hand.size() && chosen.size() < numDiscard) {
            chosen.add(hand.get(idx));
        }
    }
    // Top up with AI defaults if Python under-selected, so the result is legal.
    if (chosen.size() < numDiscard) {
        return super.chooseCardsToDiscardToMaximumHandSize(numDiscard);
    }
    return chosen;
}
```

`Card`, `ZoneType`, `Option`, `DecisionRequest` and `DecisionResponse` are
already available in that file; add one import at the top for the return type:

```java
import forge.game.card.CardCollection;
```

### 2. Python — recognise the type

`DecisionType` already declares `CHOOSE_CARDS = "choose_cards"`, so no change is
needed there. Handle it in your policy (a multi-select):

```python
elif decision.type == DecisionType.CHOOSE_CARDS:
    # discard the first `min` cards, say
    idxs = [decision.options[i].index for i in range(decision.min)]
    game.respond_select(*idxs)
```

### 3. Done

Rebuild (below) and your policy now controls end-of-turn discards; if it returns
too few, the AI completes the discard so the game stays legal.

---

## Rebuild & test

After editing Java, rebuild `forge-gui` with **Java 17** from the repo root:

```bash
cd /home2/benjamin/github_repos/MTG_forge/forge
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    mvn -pl forge-gui -am install -DskipTests -Dcheckstyle.skip=true
```

> Build from the **repo root with `-am`**. Building `forge-gui` alone fails to
> resolve the parent version (`${revision}`); see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

Then exercise it (start a fresh Python process — the JVM loads the jar once):

```bash
/home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/test_play.py
```

To force your new decision to fire, build a scenario that triggers it (for the
discard example, a deck that floods the hand), and assert that your policy's
choice was applied via `game.get_state()`.
