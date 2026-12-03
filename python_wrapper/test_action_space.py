#!/usr/bin/env python3
"""
Tests for the action-space setting (constrained / unconstrained) and its
deprecated aliases (assisted / blind).

Run from the repository root with the JPype venv:
    /home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/test_action_space.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from python_wrapper import boot, ForgeGame, DeckBuilder, normalize_action_space
from python_wrapper.decisions import DecisionType


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def test_normalize():
    print("normalize_action_space")
    check(normalize_action_space() == "constrained", "default is constrained")
    check(normalize_action_space("unconstrained") == "unconstrained", "canonical name")
    check(normalize_action_space("assisted") == "constrained", "old name 'assisted'")
    check(normalize_action_space("blind") == "unconstrained", "old name 'blind'")
    check(normalize_action_space(None, True) == "unconstrained", "old flag blind=True")
    check(normalize_action_space("constrained", False) == "constrained", "consistent pair")
    for bad in (("unconstrained", False), ("nonsense", None)):
        try:
            normalize_action_space(*bad)
            check(False, f"{bad} should raise")
        except ValueError:
            check(True, f"{bad} raises ValueError")


def _game():
    d = lambda: DeckBuilder("Bears").add_card("Grizzly Bears", 24).add_basic_lands(forests=16)
    g = ForgeGame().create_game(d(), d(), "A", "B")
    for _ in range(50):                       # starting player, mulligans, ...
        d = g.current_decision
        if d is None or d.type == DecisionType.PRIORITY:
            break
        if d.type == DecisionType.MULLIGAN:
            g.respond_flag(True)
        elif d.options:
            g.respond_select(*range(max(d.min, 1)))
        else:
            g.respond_pass()
    check(g.current_decision is not None and g.current_decision.type == DecisionType.PRIORITY,
          "reached a priority decision")
    return g


def test_game_api():
    print("ForgeGame.set_action_space and the deprecated aliases")
    g = _game()
    check(g.action_space == "constrained" and not g.is_unconstrained and not g.is_blind,
          "a new game is constrained")
    check(len(g.current_decision.options) > 0, "constrained: legal moves listed")
    g.set_action_space("unconstrained")
    check(g.is_unconstrained and g.is_blind, "unconstrained (is_blind alias agrees)")
    check(len(g.current_decision.options) == 0, "unconstrained: legal moves hidden")
    try:
        g.get_legal_actions()
        check(False, "get_legal_actions should raise")
    except RuntimeError as e:
        check("unconstrained action space" in str(e), "get_legal_actions raises, new wording")
    g.set_blind_mode(False)
    check(g.action_space == "constrained", "set_blind_mode(False) -> constrained")
    g.set_blind_mode(True)
    check(g.action_space == "unconstrained", "set_blind_mode(True) -> unconstrained")
    g.set_action_space("assisted")
    check(g.action_space == "constrained", "old string 'assisted' accepted")


def test_mcp_and_remote():
    print("MCP tools and the remote host accept action_space (and the old blind)")
    from python_wrapper import mcp_server
    out = mcp_server.core_new_game("bears", "bears", action_space="unconstrained")
    check("unconstrained action space" in out and mcp_server._GAME.is_unconstrained, "new_game(action_space=...)")
    out = mcp_server.core_new_game("bears", "bears", blind=True)
    check(mcp_server._GAME.is_unconstrained, "new_game(blind=True) still works")
    out = mcp_server.core_new_game("bears", "bears")
    check("constrained action space" in out and not mcp_server._GAME.is_unconstrained, "default constrained")
    out = mcp_server.core_new_puzzle("PS_GRN1", action_space="unconstrained")
    check(mcp_server._GAME.is_unconstrained and "PUZZLE MODE" in out, "new_puzzle(action_space=...)")

    from python_wrapper.remote_server import RemoteGameHost
    host = RemoteGameHost()
    host.new_game({"deck": "bears", "opponent_deck": "bears", "action_space": "unconstrained"})
    check(host.game.is_unconstrained, "remote new_game {action_space}")
    host.new_game({"deck": "bears", "opponent_deck": "bears", "blind": True})
    check(host.game.is_unconstrained, "remote new_game {blind: true} (old clients)")
    host.new_game({"deck": "bears", "opponent_deck": "bears"})
    check(not host.game.is_unconstrained, "remote default constrained")


def test_eval_config():
    print("eval_puzzles config")
    from python_wrapper.eval_puzzles import PuzzleRunConfig, main  # noqa: F401
    check(PuzzleRunConfig().action_space == "constrained", "default constrained")
    c = PuzzleRunConfig(blind=True)
    check(c.action_space == "unconstrained" and c.blind is True, "old blind=True maps and stays in sync")
    c = PuzzleRunConfig(action_space="unconstrained")
    check(c.blind is True, "blind field kept in sync for old log readers")


def test_stuck_guard_unconstrained():
    """The stuck-guard must pick from the engine's real options even when the
    agent-facing decision is redacted (regression: discard-to-hand-size in the
    unconstrained space looped pass -> reject until play() gave up, which was
    then logged as a draw)."""
    print("stuck-guard in the unconstrained action space")
    import dataclasses
    from python_wrapper.decisions import Decision, DecisionOption
    from python_wrapper.llm_agent import LLMAgent, StuckDecisionError, _ref

    opts = [DecisionOption(0, "Mountain", "card", 36, "Hand"),
            DecisionOption(1, "Shock", "card", 50, "Hand")]
    raw = Decision(DecisionType.CHOOSE_CARDS, 0, "Discard down to maximum hand size",
                   1, 1, False, options=opts)

    class FakeGame:
        is_unconstrained = True
        _decision = raw

        def __init__(self):
            self.calls = []

        def respond_choice(self, *refs):
            self.calls.append(("choice", refs))

        def respond_pass(self):
            self.calls.append(("pass", ()))

    g = FakeGame()
    agent = LLMAgent(lambda p: "ACTION: pass", max_attempts=3)
    agent(g, dataclasses.replace(raw, options=[], attempt=3))
    check(g.calls == [("choice", (36,))], f"fallback discards a real card, got {g.calls}")
    try:
        agent(g, dataclasses.replace(raw, options=[], attempt=3 + 5))
        check(False, "endless fallback should raise")
    except StuckDecisionError:
        check(True, "gives up with StuckDecisionError instead of looping")
    dmg = Decision(DecisionType.ASSIGN_DAMAGE, 0, "Assign 2 combat damage", 2, 2, False,
                   options=[DecisionOption(0, "Grizzly Bears", "card", 55, "Battlefield")])
    g2 = FakeGame()
    g2._decision = dmg
    g2.respond_pairs_ref = lambda pairs: g2.calls.append(("pairs", tuple(pairs)))
    agent(g2, dataclasses.replace(dmg, options=[], attempt=3))
    check(g2.calls == [("pairs", ((55, 2),))], f"damage fallback assigns it all, got {g2.calls}")
    check(_ref("Mountain[id 36]") == 36 and _ref("Shock [ID 50]") == 50,
          "echoed '<name> [id N]' labels parse as the id")


if __name__ == "__main__":
    test_normalize()
    test_stuck_guard_unconstrained()
    boot()
    test_game_api()
    test_mcp_and_remote()
    test_eval_config()
    print("ALL ACTION-SPACE TESTS PASSED")
