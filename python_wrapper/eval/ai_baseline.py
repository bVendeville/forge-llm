"""
Forge AI vs Forge AI round robin over a rotation of precons.

This gives the baseline for the duplicate evaluation design: for every deck
pair, both seat assignments and both play/draw orders, on a fixed list of seeds,
how often does each deck win when the Forge AI pilots both sides? The LLM runs
later replay exactly these deals (same decks, seats, seed and starting seat) with
the LLM in one seat, so ``LLM win rate - AI win rate`` is measured on identical
deals.

Usage (from the repository root, after building Forge)::

    python -m python_wrapper.eval.ai_baseline --rotation m14 --seeds 50 \\
        --out eval_runs/ai_baseline_m14.jsonl --workers 4

The output is JSON Lines, one game per line, and the run is resumable: games
already present in the output file are skipped. Summarise with
``python -m python_wrapper.eval.summarize eval_runs/ai_baseline_m14.jsonl``.
"""

import argparse
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .decksets import ROTATIONS, deck_path


def cells(decks: List[str], seeds: List[int]) -> Iterator[Dict]:
    """Every (pair, seed, seat assignment, starting seat) cell, in a stable order."""
    for seed in seeds:
        for a, b in itertools.combinations(decks, 2):
            for seat0, seat1 in ((a, b), (b, a)):
                for start in (0, 1):
                    yield {"seat0": seat0, "seat1": seat1, "seed": seed, "starting_seat": start}


def game_key(rotation: str, c: Dict) -> str:
    return f"{rotation}|{c['seat0']}|{c['seat1']}|{c['seed']}|{c['starting_seat']}"


class _Running:
    def __init__(self, cell: Dict, bridge, started: float):
        self.cell = cell
        self.bridge = bridge
        self.started = started


def _start(cell: Dict, deck_cache: Dict, life: int):
    from forge.python import GameBridge
    from ..game_interface import load_deck

    def deck(name):
        # Forge decks are mutable; load a fresh copy per game.
        return load_deck(deck_path(name))

    bridge = GameBridge.create(deck(cell["seat0"]), "P0", life, False,
                               deck(cell["seat1"]), "P1", life, False, "Constructed")
    bridge.setSeed(int(cell["seed"]))
    bridge.setStartingSeat(int(cell["starting_seat"]))
    bridge.start()
    return bridge


def _result(run: _Running, timed_out: bool) -> Dict:
    bridge = run.bridge
    game = bridge.getGame()
    rec = dict(run.cell)
    rec["seconds"] = round(time.time() - run.started, 2)
    rec["timed_out"] = timed_out
    err = bridge.getError()
    rec["error"] = None if err is None else str(err.toString())
    outcome = game.getOutcome()
    winner_seat: Optional[int] = None
    turns = None
    if outcome is not None:
        turns = int(outcome.getLastTurnNumber())
        wp = outcome.getWinningPlayer()
        if wp is not None:
            winner_seat = 0 if str(wp.getPlayer().getName()) == "P0" else 1
    rec["turns"] = turns
    rec["winner_seat"] = winner_seat
    rec["winner"] = None if winner_seat is None else rec[f"seat{winner_seat}"]
    return rec


def run(rotation: str, n_seeds: int, out: Path, workers: int, time_limit: float,
        first_seed: int = 1, life: int = 20, limit: Optional[int] = None) -> None:
    from .. import boot
    boot()

    decks = ROTATIONS[rotation]
    for d in decks:
        deck_path(d)  # fail fast on a missing file
    seeds = list(range(first_seed, first_seed + n_seeds))

    done = set()
    if out.exists():
        with out.open() as f:
            for line in f:
                line = line.strip()
                if line:
                    done.add(game_key(rotation, json.loads(line)))
    todo = [c for c in cells(decks, seeds) if game_key(rotation, c) not in done]
    if limit is not None:
        todo = todo[:limit]
    total = len(todo)
    print(f"{rotation}: {len(decks)} decks, {n_seeds} seeds, {total} games to play "
          f"({len(done)} already in {out})", flush=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    running: List[_Running] = []
    finished = 0
    t0 = time.time()
    with out.open("a") as f:
        while todo or running:
            while todo and len(running) < workers:
                c = todo.pop(0)
                running.append(_Running(c, _start(c, {}, life), time.time()))
            still = []
            for r in running:
                over = bool(r.bridge.isGameOver())
                timed_out = (not over) and (time.time() - r.started > time_limit)
                if timed_out:
                    r.bridge.abortAsDraw()
                if over or timed_out:
                    rec = _result(r, timed_out)
                    rec["rotation"] = rotation
                    f.write(json.dumps(rec) + "\n")
                    f.flush()
                    finished += 1
                    if finished % 20 == 0 or finished == total:
                        rate = finished / max(time.time() - t0, 1e-9)
                        print(f"  {finished}/{total} games, {rate * 60:.1f} games/min", flush=True)
                else:
                    still.append(r)
            running = still
            time.sleep(0.05)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rotation", required=True, choices=sorted(ROTATIONS))
    ap.add_argument("--seeds", type=int, default=50, help="number of seeds (each seed = 4 games per deck pair)")
    ap.add_argument("--first-seed", type=int, default=1)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1),
                    help="games played concurrently in the JVM")
    ap.add_argument("--time-limit", type=float, default=300.0,
                    help="seconds before a game is stopped and recorded as a draw")
    ap.add_argument("--limit", type=int, default=None, help="play at most this many games (for a quick test)")
    args = ap.parse_args(argv)
    run(args.rotation, args.seeds, args.out, args.workers, args.time_limit,
        first_seed=args.first_seed, limit=args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
