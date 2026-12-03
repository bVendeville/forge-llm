# Puzzle evaluation track

Forge ships with **380 puzzles** (`forge-gui/res/puzzle/*.pzl`), most of them
*Possibility Storm*-style **"win this turn"** problems: a fixed board, a fixed
hand, an empty or fixed library, and one turn to win. There is **no randomness
in the starting position**, so a puzzle measures play skill (reading cards,
sequencing, combat maths, rules knowledge) without the luck of the draw that
makes full games noisy.

This track loads a puzzle into a real, fully refereed Forge game, puts the LLM
in the solver's seat through the same bridge used for full games, and records
whether the engine declared it the winner, how many illegal answers it gave, and
every decision it made.

| What you want | Use |
|---|---|
| Score a model on many puzzles, with logs | `python -m python_wrapper.eval_puzzles` (section 3) |
| Play one puzzle from Python / a notebook | `PuzzleGame` (section 4) |
| Let an MCP client (Claude Code, ...) solve a puzzle | MCP tools `list_puzzles` / `new_puzzle` (section 5) |

---

## 1. The puzzle set

Each `.pzl` file has two sections:

```
[metadata]
Name:Possibility Storm - Guilds of Ravnica #01
Goal:Win
Turns:1
Difficulty:Rare
Description:Win this turn.
[state]
humanlife=20
ailife=5
turn=1
activeplayer=human
activephase=MAIN1
humanhand=Heroic Reinforcements;Aurelia, Exemplar of Justice;...
humanbattlefield=Blade Instructor;Goblin Banneret;...
aibattlefield=Josu Vess, Lich Knight;t:Zombie Knight,P:2,T:2,...
```

`human...` keys describe the **solver** (seat 0, the LLM), `ai...` keys the
**opponent** (seat 1, the Forge AI).

Composition of the bundled set (Forge 2.0.17-SNAPSHOT, December 2026):

| | count |
|---|---|
| all puzzles | 380 |
| goal `Win` | 370 |
| goal `Win` **and** 1-turn limit (preset `win-this-turn`) | **345** |
| other goals (Survive, Play the Specified Permanent, Destroy Specified Creatures, Gain Control..., Win before opponent's next turn) | 10 |

Difficulty labels of the 345 "win this turn" puzzles (as given by the puzzle
authors): Common 13, Uncommon 94, Rare 157, Mythic 72, Special 4, unlabelled 5.

Named sets (`--preset` / `list_puzzles(preset=...)`):

| preset | definition |
|---|---|
| `win-this-turn` (default) | goal `Win`, turn limit 1 |
| `win` | goal `Win`, any turn limit |
| `all` | every bundled puzzle |

## 2. How a puzzle game is run (and refereed)

The setup reproduces the desktop client's **Puzzle Mode → Solve** screen
(`CSubmenuPuzzleSolve`) exactly; only the seat controllers differ:

1. Two players with **empty decks** and a **starting hand of 0**; game type
   `Puzzle` (Forge then skips mulligans and gives seat 0 the first turn).
2. Right before the first turn, Forge's own `Puzzle.applyToGame` puts the board
   in place (life totals, zones, counters, tokens, phase, ...).
3. That call also adds Forge's **"Puzzle Goal"** effect to the solver's command
   zone. It is what referees the puzzle: for goal `Win` the solver **loses at
   the beginning of the cleanup step of the last allowed turn**; the solver
   wins in the normal way (opponent at 0 life, poison, decking, an
   "you win the game" card, ...). Other goals (`Survive`, `Destroy Specified
   Creatures`, ...) are handled by the same Forge code.
4. **Solved = the engine declared the solver the winner.** Nothing in our code
   judges the line of play.

**One correction to Forge's puzzle data.** Forge reads `Turns:` as the
*absolute* number of the last allowed turn. Seven bundled puzzles say
`Turns:1` but start on turn 2 or 3 (`turn=2` in `[state]`; e.g. `PS_DOM4`,
`PS_STX2`, `PS_WAR9`). In the stock client their limit never fires (the cleanup
step of turn 1 is already past), so a solver who fails simply plays on and often
"wins" a turn later when the opponent draws from an empty library. We read these
files as "one turn": last allowed turn = `start turn + Turns - 1`
(`PuzzleBridge.effectiveTurnLimit`, mirrored by `puzzles.effective_turn_limit`).
All other puzzles are loaded exactly as Forge loads them. `PuzzleInfo` exposes
`turns` (as written), `start_turn` and `turn_limit` (as enforced).

Seat controllers:

- **Solver (seat 0)**: our `PlayerControllerBridge`. Every decision a human
  would face goes to the agent (priority, targets, modes, X, attackers,
  blockers, damage assignment, sacrifice/discard/exile costs, ...). No decision
  is ever made by the Forge AI on its behalf. Mana is paid automatically by
  default, as with the client's auto-pay; `--mana ask` makes it manual.
- **Opponent (seat 1)**: the stock Forge AI, as in the client. A few puzzles
  are marked `HumanControl:true` in Forge; for those the solver also makes the
  opponent's decisions (Forge's own rule). Two bundled puzzles use it:
  `MTGP_08` (in `win-this-turn`) and `PS_GRNS` (a `Survive` puzzle).

Java side: `forge.python.PuzzleBridge` (load + build the game, start hook),
plus two small additions — `GameBridge.wrap(...)` (start-game hook) and
`PlayerControllerBridge.setPuzzleSolver(...)` (Forge finds the puzzle's owner
through `isGuiPlayer()`; nothing else in the engine reads that flag).

### What the model is told

Every prompt is the normal fair prompt (`render.build_prompt`: the solver's
legal view of the board with card ids, oracle text of every visible card, recent
log, the decision, the ACTION grammar), **preceded by the puzzle statement**:

```
PUZZLE MODE. This is a puzzle with a fixed starting position; no cards will be drawn at random.
Goal: Win.
You must do it this turn: if the goal is not achieved by the cleanup step of this turn (turn 1), you lose.
Puzzle description: Win this turn.
```

The statement is what a human sees in Forge's puzzle dialog, **minus the
difficulty label** (left out so it cannot act as a hint). Hidden information
stays hidden exactly as in full games (the opponent's hand is shown only as a
count, libraries only as a count). Puzzle descriptions sometimes state facts a
human would be told (e.g. "your opponent has no cards in hand"); those are part
of the statement.

## 3. Batch evaluation (`eval_puzzles`)

Run from the repository root with the JPype venv:

```bash
PY=/home/benjamin/work/vens/llamagic_venv/bin/python

# 1) Forge AI as the solver: a no-LLM baseline (about 1 s per puzzle)
$PY -m python_wrapper.eval_puzzles --backend forge-ai --timeout 60 \
    --out runs/puzzles_forge_ai

# 2) A model served by vLLM (OpenAI-compatible API).
#    vLLM lives in its own venv, e.g.:
#    CUDA_VISIBLE_DEVICES=1 vllm serve google/gemma-4-E4B-it --port 8011 \
#        --max-model-len 16384 --served-model-name gemma-4-E4B-it
$PY -m python_wrapper.eval_puzzles --backend openai \
    --base-url http://localhost:8011/v1 --model gemma-4-E4B-it \
    --out runs/puzzles_gemma4_e4b

# 3) A quick look: 10 easy puzzles only
$PY -m python_wrapper.eval_puzzles --backend openai --model gemma-4-E4B-it \
    --base-url http://localhost:8011/v1 --difficulty Common Uncommon --limit 10 \
    --out runs/smoke
```

Other backends: `--backend ollama --model gemma3`, `--backend transformers
--model Qwen/Qwen2.5-7B-Instruct` (in-process, no server).

### Options

| option | default | meaning |
|---|---|---|
| `--preset` | `win-this-turn` | puzzle set (see section 1) |
| `--ids PS_GRN1 PP29 ...` | all | only these puzzles |
| `--difficulty Common Rare ...` | all | filter on the author's label |
| `--limit N` | all | first N puzzles (sorted by id) after filtering |
| `--backend` | `forge-ai` | `forge-ai`, `openai`, `ollama`, `transformers` |
| `--model`, `--base-url`, `--api-key` | | backend settings |
| `--temperature` | `0.0` | sampling temperature (0 = greedy, reproducible) |
| `--max-tokens` | `1024` | reply length; raise it for reasoning models |
| `--action-space` | `constrained` | `unconstrained` hides the legal moves (propose and be corrected); `--blind` is the deprecated alias |
| `--mana` | `auto` | `ask` = the model also chooses which lands to tap |
| `--max-rejections` | `20` | rejected answers on **one** decision before the puzzle is scored `stuck` |
| `--max-calls` | `300` | model calls per puzzle before `decision_cap` |
| `--timeout` | `1800` | seconds per puzzle before `timeout` |
| `--no-prompts` | off | don't store the full prompts in the decision logs (smaller files) |
| `--no-resume` | off | start over instead of skipping finished puzzles |
| `--workers` | `1` | puzzles played at the same time, one thread each in one JVM. With vLLM, 8 to 16 keeps the GPU busy; `results.jsonl` is then written in completion order |

The run **resumes**: re-running with the same `--out` skips puzzles already in
`results.jsonl`, so an interrupted run (or a crashed server) costs nothing.

### Output files

```
<out>/
  run.json              configuration: all arguments, git commit, Forge jar versions,
                        start time, the exact list of puzzle ids
  results.jsonl         one JSON object per puzzle (below)
  summary.json          solve rate overall / per difficulty / per status, rejection rate
  decisions/<id>.jsonl  one JSON object per model call (below); not for forge-ai
```

**`results.jsonl` fields**

| field | meaning |
|---|---|
| `puzzle_id`, `name`, `goal`, `turns`, `difficulty`, `human_control` | puzzle metadata |
| `action_space` | `constrained` or `unconstrained` (LLM runs only; also in `run.json` → `config`, next to the deprecated `blind` boolean) |
| `status` | `solved`, `failed` (game over, solver did not win), `stuck`, `decision_cap`, `timeout`, `error` |
| `solved` | `status == "solved"` |
| `n_calls` | model calls, including re-asks after a rejection |
| `n_decisions` | distinct engine decisions answered |
| `n_rejections` | answers rejected (illegal or unparsable); each was re-asked |
| `max_attempts_on_one_decision` | worst re-ask streak |
| `end_turn`, `end_reason` | turn and Forge's `GameEndReason` when the game ended |
| `solver_life`, `opponent_life` | life totals at the end (how close a failed attempt came) |
| `wall_s` | wall-clock seconds |
| `error` | detail for `stuck` / `decision_cap` / `timeout` / `error` |

**`decisions/<id>.jsonl` fields** (one line per model call, in order)

| field | meaning |
|---|---|
| `call` | 0-based call number |
| `decision_seq` | engine decision counter (the same value on re-asks of one decision) |
| `t` | seconds since the puzzle started |
| `type` | decision type (`priority`, `target`, `declare_attackers`, ...) |
| `player_id`, `source`, `n_options` | who decides, the card asking, how many legal options |
| `attempt` | 0 for a fresh decision, n for the n-th re-ask |
| `previous_rejection` | why the previous answer to this decision was rejected |
| `decision_prompt` | the engine's one-line question |
| `prompt` | the full prompt sent to the model (unless `--no-prompts`) |
| `reply` | the model's full reply |
| `advanced` | whether the answer was accepted (the engine moved on) |
| `latency_s` | model + engine time for this call |

### Answer format

Answers use the normal ACTION grammar of [LLM.md](LLM.md) (`ACTION: play 12`,
`ACTION: choose Shock`, `ACTION: pairs 7 -> 2`, ...). Numbers are card/player
ids. One addition made for this track: when **none** of the listed options has
an id (colours, modes, piles, "Select Mana to Produce"...), a number is read as
the option's list number (`ACTION: choose 0` = the option listed as `0)`). Small
models answer that way naturally, and rejecting it measured formatting rather
than play. The same rule is in the Java remote seat (`RemoteSeat`).

### Metrics

- **Solve rate** = solved / puzzles (overall and per difficulty label). This is
  the headline number. Report it with a binomial confidence interval (Wilson):
  on 345 puzzles the 95 % half-width is up to about ±5 points.
- **Rejection rate** = rejections / calls: how often the model proposes an
  illegal or unparsable move. In the constrained action space this mostly
  measures format and affordability errors; in the unconstrained one it
  measures rules knowledge.
- `stuck` / `decision_cap` / `timeout` count as **not solved**. They are kept
  apart in `by_status` so that "could not follow the protocol" is not confused
  with "played legally but lost".

To compare two models on the same puzzles, use a paired test on the per-puzzle
`solved` column (McNemar), since every model sees the same 345 positions.

### Determinism and reproducibility

- The starting position is fixed and no card is drawn at random.
- With `--temperature 0`, a model served by vLLM is close to deterministic
  when requests are sent one at a time. With `--workers > 1` the server
  batches requests from different puzzles together, and the batch shape
  changes the floating-point arithmetic, so a replay is **not** answer-for-answer
  identical: ties flip more often and a puzzle's decision log can diverge from
  an earlier run. Results stay valid (each answer is still the model's greedy
  answer to that prompt); treat parallel runs as samples, like the Forge AI's
  own randomness below.
- The opponent is the Forge AI, which uses some randomness in its own choices
  (blocks, responses). On most "win this turn" puzzles the opponent has few or
  no decisions, but a line that only works if the AI blocks badly can succeed
  on one run and fail on another. For the strictest protocol, run each puzzle
  several times (different `--out` folders) and report the mean.
- `run.json` records the git commit and Forge jar versions. Puzzles change
  with Forge updates (new ones added, rare fixes), so always report the commit.

### Python API for batch runs

```python
from pathlib import Path
from python_wrapper import boot
from python_wrapper.puzzles import list_puzzles
from python_wrapper.eval_puzzles import run_batch, run_puzzle, PuzzleRunConfig

boot()
puzzles = list_puzzles(preset="win-this-turn", difficulty=["Common", "Uncommon"])

def complete(prompt: str) -> str:          # any LLM call
    ...

summary = run_batch(puzzles, complete, Path("runs/my_model"),
                    PuzzleRunConfig(max_rejections=20, action_space="constrained"))
print(summary["overall"])

# One puzzle, with its decision log
r = run_puzzle(puzzles[0], complete, decisions_path=Path("runs/one.jsonl"))
```

`run_puzzle(..., agent_factory=lambda game, briefing: my_agent)` evaluates a
custom agent (anything callable as `agent(game, decision)`, like the agents of
`ForgeGame.play`) instead of the reference `LLMAgent`.

## 4. One puzzle by hand (`PuzzleGame`)

`PuzzleGame` is a `ForgeGame`, so everything from the main guide works
(`current_decision`, `respond_*`, `get_state(viewpoint=...)`, action space, mana
mode, `play(agent)`).

```python
from python_wrapper import boot, LLMAgent, build_prompt
from python_wrapper.puzzles import list_puzzles, get_puzzle, PuzzleGame

boot()
print(len(list_puzzles(preset="win-this-turn")))     # 345

game = PuzzleGame().start_puzzle("PS_GRN1")          # id = file name without .pzl
print(game.briefing)                                 # the puzzle statement
print(build_prompt(game, game.current_decision))     # what the model sees after it

agent = LLMAgent(lambda p: my_llm(game.briefing + "\n\n" + p))
game.play(agent)
print(game.solved, game.outcome())
```

Useful members:

| member | meaning |
|---|---|
| `start_puzzle(puzzle, solver="python", opponent="ai")` | `solver="ai"` lets the Forge AI solve it (baseline); `opponent="python"` drives the opponent too |
| `puzzle` | the `PuzzleInfo` (id, name, goal, turns, difficulty, description, ...) |
| `briefing` | the statement shown to the model |
| `forge_goal_description` | Forge's own dialog text (includes the difficulty) |
| `solver_id` | Forge player id of the solver |
| `solved` | game over and the solver won |
| `outcome()` | `{game_over, winner, solved, turn, end_reason, solver_life, opponent_life, error}` |
| `abandon()` | stop a game that will not be finished |

## 5. Over MCP

The MCP server (`python -m python_wrapper.mcp_server`, see [LLM.md](LLM.md))
has two extra tools:

- `list_puzzles(preset="win-this-turn", difficulty="", limit=50, offset=0)` →
  one line per puzzle: `id | difficulty | name`;
- `new_puzzle(puzzle_id, action_space="constrained", mana_mode="auto")` → starts the puzzle
  with the MCP client as the solver against the Forge AI.

Every tool result then starts with the puzzle statement, and the game-over
message says `Puzzle solved: yes/no`. Answer with the usual tools
(`play_card`, `choose_options`, `assign_pairs`, `pass_or_decline`, ...).

## 6. Baselines

First numbers (2026-12-03, Forge 2.0.17-SNAPSHOT, `win-this-turn` preset,
constrained action space, auto mana):

| solver | puzzles | solved | notes |
|---|---|---|---|
| Forge AI (`--backend forge-ai --timeout 60`) | 345 | **18 (5.2 %)** | 4 `error` (exceptions inside the Forge AI: PS_ELD4, PS_NEO4, PS_ONE2, PS_THB4), 1 `timeout` (PP30, the AI loops) |
| Gemma 4 E4B-it (vLLM, temperature 0, 1024 tokens) | 15 (the first 15 Common/Uncommon) | 0 | 9 `stuck`, 6 `failed`; 262 of 407 answers rejected (64 %) |

By difficulty, the Forge AI solved Common 1/13, Uncommon 1/94, Rare 6/157,
Mythic 8/72, Special 2/4. One of its 18 wins (MTGP_08) is a `HumanControl`
puzzle, where the solver also makes the opponent's choices. The author labels
measure difficulty for humans; the Forge AI is a heuristic player, not a
planner, so its wins do not follow them.

What the Gemma E4B logs show: the small model mostly loses the thread on
non-priority decisions. Typical stuck patterns: answering `pass` to a mandatory
mode choice, re-proposing a listed play that it cannot afford, and answering an
*ordering* or *card choice* with the list number (`choose 0`) when the options
are cards with ids (`[id 12]`), so the number is read as a card id. These are
model errors under the current grammar, but the last one is partly a format
effect; keep it in mind when comparing small models.

## 7. Tests

```bash
/home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/test_puzzles.py
```

The tests use fake "models" that only read the prompt text. They check the
puzzle listing, that the board is in place before the first decision, that the
engine ends the game at the turn limit, that rejections are counted and logged,
that a looping model is scored `stuck`, the Forge-AI baseline path, and resume.

## 8. Limitations

- Only the solver's seat is LLM-driven; the opponent is the Forge AI, as in the
  client. Its (rare) choices during the solver's turn can vary between runs.
- Some puzzles were designed for paper Magic or MTG Arena; Forge's
  implementation of a card or of the puzzle may differ in rare cases. If a
  puzzle is unsolvable in Forge for that reason, every model fails it equally,
  which lowers absolute scores but not comparisons.
- The difficulty labels come from the puzzle authors and are not calibrated
  across puzzle series.
- A model call that fails (server down, network) marks the puzzle `error`;
  delete those lines from `results.jsonl` and re-run to retry them.
