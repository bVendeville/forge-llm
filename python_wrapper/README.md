# Forge MTG — Python Interface

> Play a **real, fully-refereed** game of *Magic: The Gathering* from Python —
> and make every decision yourself.

This package turns the [Forge](https://github.com/Card-Forge/forge) rules engine
into a Python-controllable environment. Forge does the hard part — legal moves,
the stack, triggers, replacement effects, state-based actions, the layer system,
combat, and ~30,000 real cards — while **your code makes every decision**: what
to play, what to target, who attacks and blocks, mulligans, and so on.

The end goal is to let **LLMs play Magic** through an interface such as an MCP
server. This wrapper is the foundation, and the LLM layers are built on it: an
LLM agent and a fair prompt renderer ([docs/LLM.md](docs/LLM.md)), an MCP server
(`python -m python_wrapper.mcp_server`), remote play over HTTP
([docs/REMOTE.md](docs/REMOTE.md)) and human-vs-LLM games in the desktop client
([docs/HUMAN_VS_LLM.md](docs/HUMAN_VS_LLM.md)).

**Status:** ✅ full games end-to-end · ✅ Python-vs-Python, Python-vs-AI, AI-vs-AI
· ✅ state observation · ✅ LLM agent · ✅ MCP server · ✅ remote play
· ✅ human vs LLM in the desktop client

```python
from python_wrapper import boot, ForgeGame, DeckBuilder

boot()                                    # start the JVM + load cards (~2s)

red   = DeckBuilder("Red").add_card("Lightning Bolt", 4).add_basic_lands(mountains=20)
green = DeckBuilder("Green").add_card("Grizzly Bears", 20).add_basic_lands(forests=20)

game = ForgeGame().create_game(red, green, "Red", "Green")
while not game.is_game_over():
    actions = game.get_legal_actions()
    game.take_action(actions[0])          # ← plug in your own policy / LLM here
print("winner:", game.winner_name)
```

---

## Features

- **The player's full decision surface** — priority, casting, targeting (spells
  *and* triggers), combat (attack/block/damage assignment/ordering), mulligans,
  modes, X, scry/surveil, all costs (sacrifice/discard/exile), votes, dice, and
  the long tail. Mana is **auto or manual, your choice** (`set_mana_mode`),
  like the client's toggle.
- **The engine enforces all the rules** — you cannot make an illegal move; the
  legal-action list is exactly what you can do right now.
- **No AI fallback** — an invalid answer is rejected with a reason
  (`decision.rejection_reason`) and the same decision is re-asked; the built-in
  AI never decides for a Python seat. Reacting to rejections is the
  orchestrator's job.
- **Constrained or unconstrained action space** (`set_action_space(...)`) —
  constrained (default): the legal moves are listed. Unconstrained, for testing
  an agent's rules knowledge: the legal-move list is hidden; the agent
  *proposes* plays by card
  id/name (`respond_play`, `respond_choice`, `respond_pairs_ref`) and illegal
  proposals are blocked with a visible explanation.
- **Three game modes** — Python vs Python, Python vs the built-in Forge AI, or
  AI vs AI, all from one class.
- **Rich observations, fair by default** — a `GameState` snapshot with life,
  every zone, card types/P-T/loyalty/counters/tap state, the stack, and combat.
  `get_state(viewpoint=player_id)` gives **that player's legal view** (opponent
  hand/libraries/face-down hidden via the engine's own visibility rules —
  revealed-hand effects included); `get_state()` stays omniscient for debugging.
- **LLMs in the seat** — a fair prose renderer (`build_prompt`, with oracle-text
  card reference), a provider-agnostic `LLMAgent`, and an **MCP server**
  (`python -m python_wrapper.mcp_server`) so Claude Code/Desktop can play
  directly — in either action space. See [docs/LLM.md](docs/LLM.md).
- **Puzzle evaluation track** — Forge's 345 bundled "win this turn" puzzles
  (fixed boards, no randomness) as a benchmark: `PuzzleGame` loads one into a
  refereed game, `python -m python_wrapper.eval_puzzles` scores a model on all
  of them with per-decision JSONL logs. See [docs/PUZZLES.md](docs/PUZZLES.md).

## Documentation

| Doc | What's in it |
|---|---|
| **[Architecture & Design](docs/ARCHITECTURE.md)** | How it works and *why*: the Java bridge, the controller choice, threading/GIL, the decision protocol, diagrams. |
| **[API Reference](docs/API.md)** | Every function, method, decision type, and state dataclass field. |
| **[Playing with an LLM](docs/LLM.md)** | The prose renderer, the `LLMAgent`, and the **MCP server** (setup for Claude Code / Claude Desktop). |
| **[Remote play](docs/REMOTE.md)** | Host a game on one machine, play it from another: MCP-over-HTTP for Claude, or the plain HTTP protocol + `RemoteForgeGame` (no JVM needed on the player machine). |
| **[Human vs LLM](docs/HUMAN_VS_LLM.md)** | **You on the real desktop client, the LLM as your opponent**: launch the GUI with `-Dllm.port=...` and the "AI" seat is served to a remote `LLMAgent`. |
| **[Evaluation harness](docs/EVAL.md)** | Seeded, reproducible deals; the precon deck sets; the Forge AI vs Forge AI baseline; LLM vs Forge AI runs on the same deals, many games in parallel against one vLLM server. |
| **[Puzzle evaluation](docs/PUZZLES.md)** | Forge's "win this turn" puzzles as an LLM benchmark: how they are run and refereed, the `eval_puzzles` CLI, output files and metrics, baselines. |
| **[Extending](docs/EXTENDING.md)** | Decision-coverage matrix and a worked example of routing a new decision to Python. |
| **[Troubleshooting](docs/TROUBLESHOOTING.md)** | Common errors and fixes. |
| **[demo.ipynb](demo.ipynb)** | A runnable, 22-cell tutorial notebook. |
| **[example.py](example.py)** · **[test_play.py](test_play.py)** | Runnable examples and an end-to-end test. |

## Install & build

You need **Python with JPype** and the engine **built with Java 17** (the bridge
classes are compiled into `forge-gui`).

```bash
# 1. Python deps
pip install JPype1            # or use the provided venv: /home/benjamin/work/vens/llamagic_venv

# 2. Build Forge + the bridge (from the repo root, Java 17)
cd /home2/benjamin/github_repos/MTG_forge/forge
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    mvn -pl forge-gui -am install -DskipTests -Dcheckstyle.skip=true

# 3. Run
/home/benjamin/work/vens/llamagic_venv/bin/python python_wrapper/example.py
```

`boot()` auto-detects a Java 17/21 JVM at runtime (pass `boot(java_home=...)` to
override). Rebuild step 2 whenever you change Java under `forge/python/`. If the
build complains about `${revision}`, see
[Troubleshooting](docs/TROUBLESHOOTING.md#build-fails-could-not-find-artifact-forgeforgepomrevision).

## How it works (in one paragraph)

Forge asks each player's `PlayerController` for decisions. The GUI's controller
is interactive (and would deadlock head-less); the AI's is in-process. We add a
third — **`PlayerControllerBridge` (extends `PlayerControllerAi`)** — that
forwards the decisions we care about to Python and lets the AI handle the rest.
The game runs on a background Java thread and parks at each decision; Python
pulls the request, inspects the (frozen) state, and answers. JPype keeps it all
in one process with shared objects. Full details and diagrams in
[ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Project layout

```
python_wrapper/
├── README.md            ← you are here
├── docs/
│   ├── ARCHITECTURE.md  design & internals (+ diagrams)
│   ├── API.md           full API reference
│   ├── EXTENDING.md     coverage matrix + how to route more decisions
│   └── TROUBLESHOOTING.md
├── forge_bridge.py      JVM startup, headless bootstrap, card lookup
├── game_interface.py    ForgeGame (the driver) + DeckBuilder
├── decisions.py         Decision / DecisionOption / DecisionType
├── actions.py           Action
├── game_state.py        observation dataclasses
├── puzzles.py           Forge puzzles: list/parse .pzl files, PuzzleGame
├── eval_puzzles.py      puzzle benchmark runner (CLI) + JSONL logging
├── eval/                seeded-deal evaluation: decksets, ai_baseline, llm_eval (parallel LLM vs AI), summarize
├── test_puzzles.py      puzzle-track tests (fake models)
├── test_action_space.py action-space setting + deprecated aliases
├── action_space.py      "constrained"/"unconstrained" names + normalize_action_space
├── example.py           runnable examples
├── test_play.py         end-to-end test
└── demo.ipynb           tutorial notebook

forge-gui/src/main/java/forge/python/    ← the Java bridge
├── GameBridge.java               PlayerControllerBridge.java
├── LobbyPlayerBridge.java        DecisionChannel.java
└── DecisionRequest/Response/Option.java
```

## Roadmap

- [x] Java bridge + Python driver; full games end-to-end
- [x] Python vs Python / Python vs AI / AI vs AI
- [x] State observation; targeting, combat, mulligans
- [x] **Full decision coverage, no AI fallback** — modes, X, damage assignment,
      ordering, scry/surveil, mulligan bottoming, trigger targeting, costs,
      convoke, dice, and the exotic tail all routed to Python; invalid answers
      are rejected with a reason and re-asked (see [EXTENDING.md](docs/EXTENDING.md))
- [x] **Manual/auto mana toggle** (`set_mana_mode`) mirroring the client
- [x] **Hidden information** — `get_state(viewpoint=...)` per-player legal
      views using the engine's visibility rules (no id leaks)
- [x] **Unconstrained action space** — `set_action_space("unconstrained")`
      (formerly "blind mode"): legal moves hidden,
      proposals by card id/name, illegal attempts blocked + explained
- [x] **LLM-ready** — prose renderer with oracle text, `LLMAgent` (any
      provider), and the **MCP server** (both action spaces) —
      [docs/LLM.md](docs/LLM.md)
- [x] **Remote play** — host on one machine, play from another:
      MCP-over-HTTP and a stdlib HTTP protocol with `RemoteForgeGame`
      (LLMAgent runs unchanged) — [docs/REMOTE.md](docs/REMOTE.md)
- [x] **Human vs LLM on the real client** — desktop GUI with
      `-Dllm.port=...`: the lobby's AI seat is played by a remote LLM —
      [docs/HUMAN_VS_LLM.md](docs/HUMAN_VS_LLM.md)
- [x] **Puzzle evaluation track** — Forge's "win this turn" puzzles as a
      deterministic benchmark with solve rate / illegal-answer logging —
      [docs/PUZZLES.md](docs/PUZZLES.md)

## License

Forge is licensed under the **GNU General Public License v3.0** (see
[`LICENSE`](../LICENSE) at the repo root). Because this wrapper is built on and
links against Forge's code, it is a combined work governed by the **GPL-3.0** —
anything you distribute that includes it must comply with the GPL-3.0.

## Acknowledgements

All the Magic rules, cards, and the engine are the work of the
[Forge project](https://github.com/Card-Forge/forge) and its contributors. This
wrapper only adds a thin bridge so Python can sit in the player's seat.
