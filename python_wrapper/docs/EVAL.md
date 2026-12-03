# Evaluation harness: decks, seeds and the Forge AI baseline

This guide explains how to measure an LLM's play against the Forge AI in a way
that gives meaningful, low-variance numbers. It covers the deck sets, the
seeded deals that make LLM games and AI games comparable, and the Forge AI vs
Forge AI baseline run that every LLM result is compared against.

The design rationale (why these decks, how many games, related work) is in the
design document *Deck and format design for the LLM eval harness*.

## 1. The idea in one paragraph

Card games are noisy: the shuffle and the deck matchup decide many games. So we
never report an LLM's raw win rate alone. Every game is defined by a **cell**:
the deck in seat 0, the deck in seat 1, a **seed**, and which seat plays first.
The seed fixes both libraries. The Forge AI plays every cell against itself
(this guide), and later the LLM plays the same cells with the LLM in one seat.
The headline number is the difference between the two win rates on identical
deals. Deck strength, matchup and card luck cancel out; what remains is the
difference between the pilots. Bridge and poker tournaments use the same trick
("duplicate").

## 2. What a seed guarantees

`ForgeGame.create_game(..., seed=S, starting_seat=F)` (or `GameBridge.setSeed`
and `setStartingSeat` from Java) gives these guarantees:

| Same seed, same decks, same seats... | Guaranteed? |
| --- | --- |
| ...same opening hand and library order in each seat, whoever pilots it (Python, LLM or Forge AI) | Yes |
| ...the seat's deal does not depend on the opponent's deck | Yes |
| ...same library order after each later shuffle (mulligan, fetch, tutor), as long as both games have shuffled that library the same number of times | Yes, each seat has its own generator |
| ...a Forge AI vs Forge AI game replays exactly (same winner, same length), even with several games running at once | Yes, verified on M14 games |
| ...an LLM game and its AI replay stay identical after the pilots make different choices | No, and that is the point: from then on the game reflects the pilot's choices |

How it works: each seat's library shuffle uses its own random generator seeded
from `(seed, seat index)`, after sorting the library into a canonical order, so
the result depends only on the seed, the seat and the library contents. The
game thread's shared random stream (coin flips, random card effects, the AI's
own random choices) is seeded too. Bridge games never let the Forge AI "cheat"
on shuffles (a Forge AI profile option), seeded or not.

`starting_seat=0` or `1` decides who takes the first turn, so a run can balance
play and draw exactly. Leave it as `None` for a normal game, where the coin
flip winner chooses.

## 3. The deck sets (rotations)

All decks are preconstructed decks shipped with Forge in
`forge-gui/res/quest/precons/`. A rotation is a group of decks released
together, which Wizards of the Coast designed to be played against each other.
They are listed in `python_wrapper/eval/decksets.py`:

| Rotation key | Decks | Role |
| --- | --- | --- |
| `m19-welcome` | 10 Core Set 2019 Welcome Decks (two-colour) | Simplest. Pilot runs and small models. |
| `m14` | 5 Magic 2014 intro packs | Headline rotation 1 |
| `ktk` | 6 Khans of Tarkir intro packs | Headline rotation 2 (three colours, morph) |
| `rtr-gtc` | 10 Return to Ravnica + Gatecrash guild packs | Headline rotation 3 |

To add a rotation, add an entry with the deck file names (without `.dck`).

## 4. Running the Forge AI baseline

Build Forge first (see the main README), then from the repository root:

```bash
python -m python_wrapper.eval.ai_baseline --rotation m14 --seeds 25 \
    --out eval_runs/ai_baseline_m14.jsonl --workers 4
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--rotation` | required | One of the keys above. |
| `--seeds` | 50 | Number of seeds. Each seed plays every deck pair 4 times: both seat assignments, each with seat 0 and seat 1 starting. |
| `--first-seed` | 1 | First seed. Seeds are consecutive integers, so the seed list is easy to publish. |
| `--out` | required | JSON Lines output, one game per line. |
| `--workers` | CPUs - 1 | Games played at the same time in one JVM. Results do not depend on this number. |
| `--time-limit` | 300 | Seconds before a game is stopped and recorded as a draw (`timed_out: true`). |
| `--limit` | none | Play only this many games, for a quick test. |

The run is **resumable**: games already in the output file are skipped, so you
can stop it with Ctrl+C and restart the same command, or raise `--seeds` later
to add games.

Games per run = seeds × pairs × 4, where pairs = n(n-1)/2:

| Rotation | Decks | Pairs | Games per seed |
| --- | --- | --- | --- |
| `m14` | 5 | 10 | 40 |
| `ktk` | 6 | 15 | 60 |
| `m19-welcome` | 10 | 45 | 180 |
| `rtr-gtc` | 10 | 45 | 180 |

Speed: about 35 games per minute on a 4-core cloud machine.

### Output format

Each line is one game:

```json
{"rotation": "m14", "seat0": "Fire Surge", "seat1": "Bestial Strength",
 "seed": 1, "starting_seat": 0, "winner_seat": 1, "winner": "Bestial Strength",
 "turns": 36, "seconds": 5.37, "timed_out": false, "error": null}
```

`winner` is `null` for a draw. `turns` counts both players' turns (Forge's turn
counter), so 14 means each player had about 7 turns.

## 5. Reading the results

```bash
python -m python_wrapper.eval.summarize eval_runs/ai_baseline_m14.jsonl
```

prints, per rotation:

- the on-the-play win rate, draws, timeouts, errors and median game length;
- each deck's overall win rate with a 95% Wilson interval, and a **Keep**
  column: decks outside 35-65% (change with `--band 0.3 0.7`) are marked
  `drop?`, because games involving a very strong or very weak deck are nearly
  decided before they start and add little information;
- the pairwise matrix: the row deck's win rate against the column deck.

Draws count as half a win.

## 6. What comes next

The LLM runs will reuse the same cells: for each cell, the LLM pilots one seat
and the Forge AI the other, with the same seed and starting seat. The LLM's
result in that cell is compared with the Forge AI's result in the same seat of
the same cell from this baseline.
