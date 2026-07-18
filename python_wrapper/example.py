#!/usr/bin/env python3
"""
Examples for the Forge MTG Python wrapper.

These show how to run a *real* Forge game from Python: build decks, inspect the
game state, enumerate legal actions, and play a full game with your own policy
(here a tiny rules-of-thumb one -- swap in an LLM for the end goal).

Run with the venv that has JPype:
    /home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/example.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from python_wrapper import boot, ForgeGame, DeckBuilder, GameState, DecisionType


# --------------------------------------------------------------------------
# A small example policy. It receives the game and the pending decision and
# must answer exactly once. Replace this with an LLM / search / RL agent.
# --------------------------------------------------------------------------
def simple_policy(game: ForgeGame, decision):
    """A small policy that can answer *every* decision type the engine asks."""
    t = decision.type
    D = DecisionType
    if t == D.MULLIGAN:
        game.respond_select(1)                       # keep the hand
    elif t == D.PRIORITY:
        for action in game.get_legal_actions():      # play a land/spell if we can
            if action.kind in ("land", "spell"):
                game.take_action(action)
                return
        game.respond_pass()
    elif t == D.DECLARE_ATTACKERS:
        face = next((o.index for o in decision.extra_options if o.kind == "player"), 0)
        pairs = [(o.index, face) for o in decision.options]
        game.declare_attackers(pairs) if pairs else game.respond_pass()
    elif t == D.DECLARE_BLOCKERS:
        game.respond_pass()                          # never block
    elif t == D.ASSIGN_DAMAGE:                        # min == max == total to assign
        game.respond_assign([(decision.options[0].index, decision.min)]) \
            if decision.options else game.respond_pass()
    elif t == D.TARGET:
        face = next((o.index for o in decision.options if o.kind == "player"), None)
        if decision.min >= 1:
            game.respond_select(face if face is not None else decision.options[0].index)
        else:
            game.respond_pass()
    elif t == D.CHOOSE_NUMBER:                        # e.g. X — respond_number(max) to go big
        game.respond_number(decision.min)
    elif t in (D.ORDER, D.SCRY, D.SURVEIL):
        game.respond_order([o.index for o in decision.options])   # keep all, given order
    elif t == D.CHOOSE_MODE:                          # modal spells: pick the minimum needed
        need = max(decision.min, 1)
        game.respond_select(*[o.index for o in decision.options[:need]])
    elif t in (D.CHOOSE_CARDS, D.COST_SACRIFICE, D.COST_DISCARD, D.COST_EXILE):
        game.respond_select(*[o.index for o in decision.options[:decision.min]])
    elif t == D.CHOOSE_CARD_NAME:
        game.respond_select(decision.options[0].index) if decision.options \
            else game.respond_text("Forest")
    elif decision.is_single_select:                  # entity / spell / colour / type / pile / vote / ...
        game.respond_select(decision.options[0].index) if decision.options else game.respond_pass()
    elif t == D.CONFIRM:
        game.respond_select(1)
    else:
        game.respond_pass()


def print_state(state: GameState):
    print(f"\nTurn {state.turn} | phase {state.phase.name} | "
          f"active player {state.active_player_id}")
    for p in state.players:
        print(f"  {p.name}: life={p.life}  hand={p.hand.size}  "
              f"battlefield={p.battlefield.size}  graveyard={p.graveyard.size}")
        for c in p.battlefield.cards:
            pt = f" {c.power}/{c.toughness}" if c.power is not None else ""
            tap = " (tapped)" if c.is_tapped else ""
            print(f"      - {c.name}{pt}{tap}")
    if state.stack:
        print("  stack:")
        for item in state.stack:
            print(f"      * {item.ability_name}")


def example_decks():
    burn = (DeckBuilder("Mono-Red Aggro")
            .add_card("Lightning Bolt", 4)
            .add_card("Monastery Swiftspear", 4)
            .add_card("Goblin Guide", 4)
            .add_card("Grizzly Bears", 8)
            .add_basic_lands(mountains=20))
    green = (DeckBuilder("Mono-Green Beats")
             .add_card("Grizzly Bears", 12)
             .add_card("Llanowar Elves", 8)
             .add_basic_lands(forests=20))
    return burn, green


def example_inspect():
    print("\n" + "#" * 60)
    print("# 1. Create a game and inspect the state")
    print("#" * 60)
    d1, d2 = example_decks()
    game = ForgeGame().create_game(d1, d2, "Red", "Green")
    print_state(game.get_state())

    d = game.current_decision
    print(f"\nFirst decision: {d.type.value} (player {d.player_id})")
    for action in game.get_legal_actions():
        print(f"   {action!r}")


def example_full_game():
    print("\n" + "#" * 60)
    print("# 2. Play a full game with a policy (Python vs Python)")
    print("#" * 60)
    d1, d2 = example_decks()
    game = ForgeGame().create_game(d1, d2, "Red", "Green")
    t0 = time.time()
    winner = game.play(simple_policy)
    print_state(game.get_state())
    print(f"\nWinner: {winner}  (in {time.time() - t0:.1f}s, "
          f"turn {game.get_state().turn})")


def example_vs_ai():
    print("\n" + "#" * 60)
    print("# 3. Play against the built-in Forge AI")
    print("#" * 60)
    d1, d2 = example_decks()
    # seat 2 is the Forge AI; we only drive seat 1
    game = ForgeGame().create_game(d1, d2, "You", "Forge AI",
                                   python_controls=(True, False))
    winner = game.play(simple_policy)
    print(f"Winner: {winner}")


def main():
    boot()
    example_inspect()
    example_full_game()
    example_vs_ai()
    print("\nDone.")


if __name__ == "__main__":
    main()
