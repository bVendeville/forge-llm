#!/usr/bin/env python3
"""
Tests for the puzzle evaluation track (no real LLM needed).

Run from the repository root with the JPype venv:
    /home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/test_puzzles.py

The fake "LLMs" below only ever see the prompt text, like a real model.
"""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from python_wrapper import boot
from python_wrapper.puzzles import list_puzzles, get_puzzle, PuzzleGame, briefing
from python_wrapper.eval_puzzles import run_puzzle, run_batch, PuzzleRunConfig


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def test_listing():
    print("listing")
    allp = list_puzzles()
    wtt = list_puzzles(preset="win-this-turn")
    check(len(allp) >= 370, f"{len(allp)} puzzles bundled")
    check(300 <= len(wtt) < len(allp), f"{len(wtt)} win-this-turn puzzles")
    check(all(p.goal.lower() == "win" and p.turns == 1 for p in wtt), "preset filter is goal=Win, turns=1")
    pz = get_puzzle("PS_GRN1")
    check(pz.name.startswith("Possibility Storm") and pz.turns == 1, "metadata parsed")
    check("Difficulty" not in briefing(pz) and "Win" in briefing(pz), "briefing hides difficulty")


def test_board_and_referee():
    print("board is applied before the first decision; engine referees the turn limit")
    g = PuzzleGame().start_puzzle("PS_GRN1")
    d = g.current_decision
    st = g.get_state(viewpoint=d.player_id)
    me = st.get_player(g.solver_id)
    opp = [p for p in st.players if p.id != g.solver_id][0]
    check(d.type.value == "priority" and st.turn == 1, "first decision: priority on turn 1")
    check(me.hand.size == 5 and opp.life == 5, "hand of 5, opponent at 5 life (from the .pzl)")
    n = 0
    while not g.is_game_over() and n < 100:
        g.respond_pass()
        n += 1
    out = g.outcome()
    check(out["game_over"] and not out["solved"] and out["turn"] == 1,
          "passing every decision loses at the end of turn 1")


def test_turn_limit_fix():
    print("puzzles starting after their 'Turns:' value still get a 1-turn limit")
    pz = get_puzzle("PS_DOM4")                      # Turns:1 but turn=2 in the file
    check(pz.turns == 1 and pz.start_turn == 2 and pz.turn_limit == 2, "limit 2 for PS_DOM4")
    g = PuzzleGame().start_puzzle(pz)
    n = 0
    while not g.is_game_over() and n < 200:
        g.respond_pass()
        n += 1
    out = g.outcome()
    check(out["turn"] == 2 and not out["solved"], f"passing loses on turn 2 (ended turn {out['turn']})")


def test_rejections_logged():
    print("illegal answers are counted and logged")
    calls = {"n": 0}

    def fake(prompt):
        calls["n"] += 1
        check("PUZZLE MODE" in prompt, "prompt starts with the puzzle statement") if calls["n"] == 1 else None
        if calls["n"] == 1:
            return "I think I'll attack."              # no ACTION line -> rejected
        if calls["n"] == 2:
            return "ACTION: play Black Lotus"           # not a legal play -> rejected
        return "ACTION: pass"

    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "d.jsonl"
        r = run_puzzle(get_puzzle("PS_GRN1"), fake, PuzzleRunConfig(), decisions_path=log)
        lines = [json.loads(x) for x in log.read_text().splitlines()]
    check(r["status"] == "failed" and not r["solved"], f"status {r['status']}")
    check(r["n_rejections"] == 2, f"2 rejections counted (got {r['n_rejections']})")
    check(len(lines) == r["n_calls"], "one log line per call")
    check(lines[1]["previous_rejection"] and lines[1]["attempt"] == 1, "rejection reason logged")
    check(lines[0]["reply"] == "I think I'll attack." and "PUZZLE MODE" in lines[0]["prompt"],
          "prompt and reply logged")


def test_stuck():
    print("a model that never answers validly is scored 'stuck'")
    r = run_puzzle(get_puzzle("PS_GRN1"), lambda p: "hmm", PuzzleRunConfig(max_rejections=3))
    check(r["status"] == "stuck" and r["n_rejections"] == 3, f"status {r['status']}, {r.get('n_rejections')} rejections")


def test_batch_and_baseline():
    print("batch runner + Forge AI baseline + resume")
    pzs = list_puzzles(ids=["PS_GRN1", "PS_M193", "PP29"])
    with tempfile.TemporaryDirectory() as tmp:
        s = run_batch(pzs, None, Path(tmp), PuzzleRunConfig(timeout_s=60), verbose=False)
        check(s["overall"]["n"] == len(pzs), "all puzzles recorded")
        check((Path(tmp) / "run.json").exists() and (Path(tmp) / "summary.json").exists(),
              "run.json and summary.json written")
        s2 = run_batch(pzs, None, Path(tmp), PuzzleRunConfig(timeout_s=60), verbose=False)
        n_lines = len((Path(tmp) / "results.jsonl").read_text().splitlines())
        check(n_lines == len(pzs) and s2 == s, "resume skips finished puzzles")


if __name__ == "__main__":
    boot()
    test_listing()
    test_board_and_referee()
    test_turn_limit_fix()
    test_rejections_logged()
    test_stuck()
    test_batch_and_baseline()
    print("ALL PUZZLE TESTS PASSED")
