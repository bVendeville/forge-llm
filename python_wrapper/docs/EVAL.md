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

## 6. Running an LLM against the Forge AI

`python_wrapper/eval/llm_eval.py` plays the **same cells** as the baseline
(same rotation, deck pairs, both seat assignments, both starting seats, same
seeds) with an LLM in one seat and the Forge AI in the other. The LLM is any
model behind an OpenAI-compatible server (vLLM, LM Studio, llama.cpp-server).

### Serving the model

vLLM has its own virtual environment (it pins its own PyTorch). On the lab
workstation that is `python_3.10_pastis`:

```bash
V=/home/benjamin/work/vens/python_3.10_pastis/bin
CUDA_VISIBLE_DEVICES=0 $V/vllm serve google/gemma-4-E4B-it --served-model-name gemma-4-e4b \
    --port 8000 --max-model-len 16384 --gpu-memory-utilization 0.90 \
    --limit-mm-per-prompt '{"image":0,"audio":0}'
```

Model-specific flags we use:

| Model family | Extra `vllm serve` flags |
| --- | --- |
| Gemma 4 (E2B, E4B) | `--limit-mm-per-prompt '{"image":0,"audio":0}'` |
| Ministral 3 (3B, 8B) | `--tokenizer-mode mistral --config-format mistral --load-format mistral --limit-mm-per-prompt '{"image":0}'` |
| Qwen3.5 (4B, 9B) | `--limit-mm-per-prompt '{"image":0,"video":0}' --default-chat-template-kwargs '{"enable_thinking":false}'` (thinking off); Qwen3.5-9B also needs `--quantization fp8` to fit a 24 GB card |

Check that `curl localhost:8000/health` answers before starting a run.

### Running

From the repository root, with the JPype environment:

```bash
PY=/home/benjamin/work/vens/llamagic_venv/bin/python
$PY -m python_wrapper.eval.llm_eval --rotation m19-welcome --seeds 2 \
    --base-url http://localhost:8000/v1 --model gemma-4-e4b \
    --action-space constrained --workers 16 \
    --out eval_runs/llm_gemma-4-e4b_m19-welcome_constrained
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--rotation`, `--seeds`, `--first-seed` | required, 1, 1 | Which cells, exactly as for the baseline (section 4). |
| `--llm-seat` | `0` | Seat the LLM pilots. The cells already put every deck in seat 0, on the play and on the draw, so seat 0 covers every deck and matchup; `both` doubles the games. |
| `--limit` | none | Play only this many games, for a quick test. |
| `--base-url`, `--model` | `http://localhost:8000/v1`, required | The server and the served model name. |
| `--temperature`, `--max-tokens` | `0.0`, `1024` | Sampling settings. |
| `--action-space` | `constrained` | `constrained`: the legal moves are listed in every prompt. `unconstrained`: they are hidden; the model proposes a move by card id or name and is corrected if it is illegal. |
| `--mana` | `auto` | `ask` makes the model also choose which lands to tap. |
| `--workers` | 8 | Games played at the same time (see below). |
| `--time-limit` | 3600 | Seconds before a game is stopped (`status: "timeout"`). |
| `--max-calls` | 3000 | LLM requests per game before it is stopped (`status: "call_cap"`). |
| `--max-attempts` | 20 | Rejected answers on one decision before the orchestrator's stuck-guard answers it (pass where legal, otherwise the first legal option; all damage to the first blocker). `0` turns the guard off, so a looping model ends the game at `--max-calls`. |
| `--no-log`, `--no-oracle` | off | Leave the recent game log or the oracle-text appendix out of the prompts (shorter prompts for small context windows). |
| `--no-prompts` | off | Do not store full prompts in the decision logs. |
| `--no-resume` | off | Start over instead of skipping finished games. |

The run is **resumable** in the same way as the baseline: games already in
`results.jsonl` are skipped. It refuses to resume into a folder whose games
used another model, action space or mana mode. Use one `--out` folder per
(model, action space).

### Outputs

```
<out>/run.json                     the command-line settings, git commit, Forge jars
<out>/results.jsonl                one line per game
<out>/decisions/<game>.jsonl       one line per agent call of the LLM seat
```

A `results.jsonl` line:

```json
{"rotation": "m19-welcome", "seat0": "Core Set 2019 Welcome Deck WU",
 "seat1": "Core Set 2019 Welcome Deck BR", "seed": 1, "starting_seat": 1,
 "llm_seat": 0, "model": "ministral-3-3b", "action_space": "unconstrained", "mana": "auto",
 "llm_deck": "Core Set 2019 Welcome Deck WU", "opp_deck": "Core Set 2019 Welcome Deck BR",
 "status": "finished", "error": null, "timed_out": false,
 "winner_seat": 1, "winner": "Core Set 2019 Welcome Deck BR", "llm_won": false, "turns": 9,
 "seconds": 21.26, "n_calls": 145, "n_agent_calls": 151, "n_decisions": 151,
 "n_rejections": 139, "n_stuck_guard": 6, "max_attempts_on_one_decision": 20,
 "prompt_tokens": 151264, "completion_tokens": 1296, "llm_seconds": 18.73}
```

| Field | Meaning |
| --- | --- |
| `status` | `finished` (the engine ended the game), `timeout`, `call_cap`, `decision_cap`, `stuck` (even the stuck-guard's answers were rejected five times in a row), or `error` (with `error` and `traceback`). Only `finished` games have a winner. |
| `winner_seat`, `winner`, `llm_won` | `null` for a draw and for every non-`finished` status. |
| `n_calls` | LLM requests. `n_agent_calls` also counts the stuck-guard's answers (`n_stuck_guard`). |
| `n_decisions` | Distinct engine decisions the LLM seat answered. |
| `n_rejections` | Answers rejected as illegal or unparsable (each one re-asked). |
| `prompt_tokens`, `completion_tokens` | Token totals reported by the server. |
| `llm_seconds` | Time spent waiting for the server. `seconds - llm_seconds` is the engine, the Forge AI and the prompt rendering. |

Each `decisions/<game>.jsonl` line holds the call number, game time, turn,
decision type and prompt, the attempt number and the previous rejection
reason, whether the stuck-guard answered, the full prompt sent to the model
(unless `--no-prompts`) and its reply, the latency, and whether the engine
advanced.

How to score the non-`finished` statuses (as losses for the LLM, or excluded)
is an analysis choice; whichever is used, report how many games had each
status alongside the win rate.

### Parallel games

All games run in **one JVM**, one Python thread per game, and all threads send
their requests to the same server. The threads spend most of their time
waiting for HTTP replies (which releases Python's GIL), and vLLM batches the
requests it receives at the same time, so the GPU does several games' work for
little more than the price of one. The same design powers the Forge AI
baseline, which runs many `GameBridge` games side by side.

Measured on one RTX 4090 with Ministral 3 3B:

| Run | Games | Workers | Wall time | Games per hour |
| --- | --- | --- | --- | --- |
| constrained, seed 2, first 8 cells | 8 | 1 | 176 s | 164 |
| same 8 cells | 8 | 8 | 57 s | 505 |
| unconstrained, seed 3, first 32 cells | 32 | 16 | 273 s | 422 |

In the 32-game run the games themselves add up to 2,356 s (74 s each on
average), so 16 workers ran them about 8.6 times faster than one at a time; all
32 finished normally. With few games, wall time is bounded by the longest game
(here 267 s, a game where the model needed 1,998 calls); the speed-up grows
with the number of games. Choose `--workers` so that the server's batch stays
full: 16 is a good start for 3B to 9B models on a 24 GB card with a 16k
context. Watch the server log's `Running: N reqs` line; if `Waiting` grows,
the KV cache is full and more workers will not help.

### Parallel runs are not move-for-move replays

At temperature 0 a model answers each prompt with its greedy choice. With one
game at a time that choice is nearly reproducible. With several games, vLLM
puts requests from different games in the same batch, and a different batch
shape changes the order of floating-point operations. Near-ties between two
tokens then flip now and then, so a rerun of the same cell can take a
different action at some decision and the rest of the game diverges from
there. In our check (the 8 cells above, run with 1 and with 8 workers) the
prompts were identical up to the first different reply, and the first
different reply came within the first five calls in 7 of 8 games.

This does not bias the results: each answer is still the model's greedy answer
to the prompt it was shown. It means a single game is a sample, not a fixed
outcome, which is already true of the Forge AI opponent (its choices use the
seeded random stream, but once the LLM plays differently, the AI faces a
different game). Report win rates over many cells, not single games, and keep
`run.json` with the results.

## 7. Comparing with the baseline

For each cell, the LLM's result (`llm_won` in seat `llm_seat`) is compared
with the Forge AI's result in the same seat of the same cell from the
baseline file (section 4). Matching key: `rotation`, `seat0`, `seat1`, `seed`,
`starting_seat`.
