"""
Summarise a Forge AI vs Forge AI baseline run (JSON Lines from ``ai_baseline``).

Prints, per rotation: each deck's overall win rate with a 95% Wilson interval,
the pairwise matrix (row deck's win rate against the column deck), the
on-the-play advantage, draws/timeouts, and the decks whose overall win rate is
outside the keep band (default 35-65%), which are candidates to drop.

Usage::

    python -m python_wrapper.eval.summarize eval_runs/ai_baseline_m14.jsonl [--band 0.35 0.65]
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path


def wilson(k: float, n: int, z: float = 1.96):
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def summarize(records, band=(0.35, 0.65)) -> str:
    by_rot = defaultdict(list)
    for r in records:
        by_rot[r.get("rotation", "?")].append(r)
    out = []
    for rot, recs in sorted(by_rot.items()):
        decks = sorted({r["seat0"] for r in recs} | {r["seat1"] for r in recs})
        games = defaultdict(int)
        wins = defaultdict(float)          # draws count half
        pg = defaultdict(int)
        pw = defaultdict(float)
        draws = timeouts = errors = 0
        play_first_wins = 0.0
        turns = []
        for r in recs:
            a, b = r["seat0"], r["seat1"]
            w = r.get("winner")
            if r.get("timed_out"):
                timeouts += 1
            if r.get("error"):
                errors += 1
            if r.get("turns"):
                turns.append(r["turns"])
            for d, o in ((a, b), (b, a)):
                games[d] += 1
                pg[(d, o)] += 1
                s = 0.5 if w is None else (1.0 if w == d else 0.0)
                wins[d] += s
                pw[(d, o)] += s
            if w is None:
                draws += 1
                play_first_wins += 0.5
            elif r.get("winner_seat") == r["starting_seat"]:
                play_first_wins += 1
        n = len(recs)
        out.append(f"## {rot}: {n} games, {len(decks)} decks")
        out.append("")
        out.append(f"On the play wins {play_first_wins / n:.1%} of games. "
                   f"Draws {draws}, of which timeouts {timeouts}; errors {errors}. "
                   f"Median length {sorted(turns)[len(turns) // 2] if turns else '-'} turns (both players' turns counted).")
        out.append("")
        out.append("| Deck | Games | Win rate | 95% interval | Keep |")
        out.append("| --- | --- | --- | --- | --- |")
        for d in sorted(decks, key=lambda d: -wins[d] / max(games[d], 1)):
            p = wins[d] / games[d]
            lo, hi = wilson(wins[d], games[d])
            keep = "yes" if band[0] <= p <= band[1] else "drop?"
            out.append(f"| {d} | {games[d]} | {p:.1%} | {lo:.1%} to {hi:.1%} | {keep} |")
        out.append("")
        short = {d: d if len(d) <= 14 else d[:13] + "." for d in decks}
        out.append("Row deck's win rate against column deck:")
        out.append("")
        out.append("| | " + " | ".join(short[d] for d in decks) + " |")
        out.append("| --- " * (len(decks) + 1) + "|")
        for d in decks:
            cells = []
            for o in decks:
                cells.append("" if d == o or pg[(d, o)] == 0 else f"{pw[(d, o)] / pg[(d, o)]:.0%}")
            out.append(f"| {short[d]} | " + " | ".join(cells) + " |")
        out.append("")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Summarise Forge AI baseline runs")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--band", nargs=2, type=float, default=(0.35, 0.65))
    args = ap.parse_args(argv)
    recs = []
    for p in args.files:
        with p.open() as f:
            recs.extend(json.loads(l) for l in f if l.strip())
    print(summarize(recs, tuple(args.band)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
