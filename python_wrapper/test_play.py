#!/usr/bin/env python3
"""
End-to-end test of the Forge Python wrapper driving real games.

Run with the venv that has JPype:
    /home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/test_play.py
"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from python_wrapper import boot, ForgeGame, DeckBuilder, DecisionType


def simple_policy(game: ForgeGame, decision):
    """A small rules-of-thumb policy that answers *every* decision type.

    Invalid answers are never delegated to the AI: the engine re-asks with
    ``decision.rejection_reason`` set, so a complete policy must cover all
    types (unknown ones fall through to a safe pass/decline).
    """
    t = decision.type
    D = DecisionType
    if t == D.MULLIGAN:
        game.respond_select(1)                       # keep
    elif t == D.PRIORITY:
        for a in game.get_legal_actions():           # play a land/spell if we can
            if a.kind in ("land", "spell"):
                game.take_action(a)
                return
        game.respond_pass()
    elif t == D.DECLARE_ATTACKERS:
        face = next((o.index for o in decision.extra_options if o.kind == "player"), 0)
        pairs = [(o.index, face) for o in decision.options]
        game.declare_attackers(pairs) if pairs else game.respond_pass()
    elif t == D.DECLARE_BLOCKERS:
        game.respond_pass()                          # never block
    elif t == D.ASSIGN_DAMAGE:                        # min == max == total damage
        game.respond_assign([(decision.options[0].index, decision.min)]) \
            if decision.options else game.respond_pass()
    elif t == D.TARGET:
        idxs = [decision.options[i].index for i in range(min(decision.min, len(decision.options)))]
        game.respond_select(*idxs) if idxs else game.respond_pass()
    elif t == D.CHOOSE_NUMBER:
        game.respond_number(decision.min)
    elif t in (D.ORDER, D.SCRY, D.SURVEIL):
        game.respond_order([o.index for o in decision.options])
    elif t == D.CHOOSE_MODE:
        need = max(decision.min, 1)
        game.respond_select(*[o.index for o in decision.options[:need]])
    elif t in (D.CHOOSE_CARDS, D.COST_SACRIFICE, D.COST_DISCARD, D.COST_EXILE):
        game.respond_select(*[o.index for o in decision.options[:decision.min]])
    elif t == D.PAY_MANA:
        game.respond_select(0)                       # Auto
    elif t in (D.DIVIDE_SHIELD, D.MANA_COMBO):
        game.respond_pairs([(decision.options[0].index, decision.min)])
    elif t == D.CHOOSE_CARD_NAME:
        game.respond_select(decision.options[0].index) if decision.options \
            else game.respond_text("Forest")
    elif decision.is_single_select:                  # entity/spell/colour/type/pile/vote/...
        game.respond_select(decision.options[0].index) if decision.options else game.respond_pass()
    elif t == DecisionType.CONFIRM:
        game.respond_select(1)
    else:
        game.respond_pass()


def make_decks():
    burn = (DeckBuilder("Mono-Red")
            .add_card("Lightning Bolt", 4)
            .add_card("Monastery Swiftspear", 4)
            .add_card("Goblin Guide", 4)
            .add_card("Grizzly Bears", 4)
            .add_basic_lands(mountains=24))
    bears = (DeckBuilder("Mono-Green")
             .add_card("Grizzly Bears", 16)
             .add_card("Llanowar Elves", 8)
             .add_basic_lands(forests=24))
    return burn, bears


def test_state_inspection():
    print("\n=== Test: state inspection ===")
    d1, d2 = make_decks()
    game = ForgeGame().create_game(d1, d2, "Burn", "Bears")
    st = game.get_state()
    print(f"Turn {st.turn}, phase {st.phase.name}, active player {st.active_player_id}")
    for p in st.players:
        print(f"  {p.name}: life={p.life} hand={p.hand.size} library={p.library.size}")
    d = game.current_decision
    print(f"First decision: {d.type.value} for player {d.player_id} "
          f"with {len(d.options)} option(s)")
    assert d is not None
    assert len(st.players) == 2
    print("OK")


def test_full_game(python_controls, label):
    print(f"\n=== Test: full game ({label}) ===")
    d1, d2 = make_decks()
    game = ForgeGame().create_game(d1, d2, "Burn", "Bears",
                                   python_controls=python_controls)
    t0 = time.time()
    winner = game.play(simple_policy, max_decisions=200000)
    dt = time.time() - t0
    st = game.get_state()
    print(f"Finished in {dt:.1f}s | turns={st.turn} | over={game.is_game_over()}")
    print(f"winner: {winner}")
    err = game.get_error()
    if err:
        print("GAME THREAD ERROR:", err)
    assert game.is_game_over(), "game did not finish"
    assert game.get_error() is None, f"game thread errored: {game.get_error()}"
    print("OK")


def main():
    t0 = time.time()
    boot()
    print(f"[boot {time.time()-t0:.1f}s]")
    test_state_inspection()
    test_full_game((True, True), "Python vs Python")
    test_full_game((True, False), "Python vs Forge AI")
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
