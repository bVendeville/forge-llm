# Playing with an LLM

The end goal of this wrapper: **a language model in the player's seat**. Three
pieces make that work, layered on the engine bridge:

1. a **prose renderer** — the game and the pending decision as text the model
   can reason over (fair by construction: the deciding player's legal view);
2. a **reference agent** (`LLMAgent`) — plugs any completion function into
   `game.play(...)`;
3. an **MCP server** — exposes the game as tools, so MCP clients (Claude Code,
   Claude Desktop, ...) can play without writing any Python.

All three respect the core guarantees: hidden information stays hidden, illegal
answers are rejected with an explanation and re-asked (never AI-resolved), and
the unconstrained action space hides the legal-move list entirely.

### Terminology: action space

We use the standard RL terms for how much the agent is told about its legal
moves:

| Term | What the agent sees | How it answers | Old name |
|---|---|---|---|
| **constrained action space** (default) | every decision lists the legal moves (with card ids) | picks one of them | "assisted mode" |
| **unconstrained action space** | the legal moves are hidden (reveal-type lists such as scry or ordering stay visible) | proposes a move by card id or name; an illegal proposal is rejected with a reason and re-asked | "blind mode" |

Everywhere a setting exists it is called `action_space` (`"constrained"` /
`"unconstrained"`): `ForgeGame.set_action_space(...)`, the MCP tools
`new_game`/`new_puzzle`, the remote protocol's `new_game`, and
`eval_puzzles --action-space`. The old names keep working as deprecated
aliases: `set_blind_mode(True)`, `.is_blind`, `blind=True`, `"blind": true` on
the wire, `--blind`, and the strings `"assisted"` / `"blind"`.

---

## 1. The renderer

```python
from python_wrapper import build_prompt, render_state, render_decision, render_log

prompt = build_prompt(game, game.current_decision)   # fair, complete, one string
```

`build_prompt` combines, from the deciding player's viewpoint:

- the **state**: life/hands/battlefields/graveyards with card ids, mana costs,
  P/T, tap state, counters, the stack, combat — plus a **card reference
  appendix** with each visible card's oracle text (so the model knows what the
  cards do);
- the **recent game log** (public events);
- the **decision**: prompt, min/max, a prominent `!! YOUR PREVIOUS ANSWER WAS
  REJECTED (attempt N): <reason>` line when applicable, the options (when not
  in the unconstrained action space), and a per-type answer hint;
- the **ACTION grammar** (below).

## 2. The ACTION grammar and `LLMAgent`

The model replies with one line:

```
ACTION: play <card id or name>        ACTION: choose <ref>[; <ref>...]
ACTION: pairs <a> -> <b>[; <c> -> <d>...]
ACTION: number <n>                    ACTION: text <words>
ACTION: yes | ACTION: no | ACTION: pass
```

`LLMAgent` builds the prompt, calls **your** completion function, parses the
ACTION line and answers the game. Unparsable replies become rejections (the
model sees why and is re-asked); illegal answers flow through the engine's
normal reject/re-ask loop.

```python
from python_wrapper import boot, ForgeGame, DeckBuilder, LLMAgent

def complete(prompt: str) -> str:          # any provider — this is the whole contract
    import anthropic
    msg = anthropic.Anthropic().messages.create(
        model="claude-sonnet-4-5", max_tokens=300,
        messages=[{"role": "user", "content": prompt}])
    return msg.content[0].text

boot()
game = ForgeGame().create_game(deck1, deck2, "Claude", "Forge AI",
                               python_controls=(True, False))
# game.set_action_space("unconstrained")   # to test the model's own rules knowledge
winner = game.play(LLMAgent(complete, on_exchange=lambda p, r: print(r)))
```

`LLMAgent(complete, include_log=..., oracle=..., on_exchange=...)`. The agent is
stateless per decision; rejections carry the context the model needs to
self-correct.

## 2b. Local models (Gemma, Llama, Qwen, ... on your own GPU)

`complete()` is the whole contract, so a local model plugs in the same way.
Two ready-made backends live in `python_wrapper/local_llm.py`:

**Ollama (recommended for Gemma-style models)** — serving, quantisation and
GPU placement handled for you; our side is standard-library only:

```bash
# one-time, on the GPU machine
curl -fsSL https://ollama.com/install.sh | sh
ollama pull gemma3            # pick your tag: gemma3:12b, gemma3:27b, ...
```

```python
from python_wrapper.local_llm import ollama_complete
complete = ollama_complete(model="gemma3:12b")     # any tag from `ollama list`
winner = game.play(LLMAgent(complete))
```

**HuggingFace `transformers` (in-process)** — uses your GPUs directly
(`device_map="auto"` spreads across cards):

```python
from python_wrapper.local_llm import transformers_complete
complete = transformers_complete("google/gemma-2-9b-it")
# Gemma repos are licence-gated on the Hub: accept the licence on the model
# page once + `huggingface-cli login`. Non-gated stand-ins for quick tests:
# "Qwen/Qwen2.5-1.5B-Instruct", etc. Newest model families may need
# `pip install -U transformers`.
```

**vLLM (or any OpenAI-compatible server: LM Studio, llama.cpp-server, ...)** —
the high-throughput option; vLLM speaks the OpenAI chat API, so one adapter
covers the whole family:

```bash
# vLLM pins its own torch build — use a SEPARATE venv, not your ML venv
python -m venv ~/vllm_venv && ~/vllm_venv/bin/pip install vllm
~/vllm_venv/bin/vllm serve google/gemma-2-9b-it --tensor-parallel-size 2
#                                               ^ split the model across two GPUs
```

```python
from python_wrapper.local_llm import openai_compat_complete
complete = openai_compat_complete(model="google/gemma-2-9b-it")
# base_url defaults to http://localhost:8000/v1; api_key optional for local
```

**Which backend when?**

| Backend | Pick it for |
|---|---|
| Ollama | easiest setup; single interactive games (your human-vs-LLM match) |
| `transformers` in-process | no extra server, uses the venv you already have |
| vLLM (OpenAI-compat) | throughput: many concurrent games (evals, tournaments), continuous batching, tensor-parallel across GPUs for bigger models |

The same `complete` works in **all three modes** — local `ForgeGame`, remote
play (`RemoteForgeGame`), and the human-vs-LLM GUI seat — because in every
case the agent script (and therefore the model) runs wherever you launch it,
e.g. the workstation with the GPUs.

Practical tips for small local models:

- Stay in the **constrained action space**; the unconstrained one is for strong models.
- Low temperature (≈0.2–0.4) and modest max tokens improve grammar discipline.
- Invalid replies are safe — the engine rejects with a reason and re-asks.
  Small models sometimes loop on the same wrong phrasing; enable the
  orchestrator-side stuck-guard: `LLMAgent(complete, max_attempts=8)` resolves
  a decision deterministically (pass, or the first legal option) after that
  many rejections. The fallback reads the engine's full option list even in
  the unconstrained action space (it is the orchestrator, not the player). If
  five fallbacks in a row are still rejected it raises `StuckDecisionError`
  rather than looping. Common synonyms (`keep`, `cast`, `attack`, `select`, ...)
  are already accepted by the parser. Still cap games with
  `play(agent, max_decisions=...)`.
- Tight context windows: `LLMAgent(complete, include_log=False, oracle=False)`
  shrinks the prompt substantially.

## 3. The MCP server

```bash
# stdio server (uses the venv that has jpype + mcp)
/home/benjamin/work/vens/llamagic_venv/bin/python -m python_wrapper.mcp_server
```

> For playing a game hosted on **another machine** (`--transport http`, or the
> plain HTTP protocol with `RemoteForgeGame`), see **[REMOTE.md](REMOTE.md)**.

Register with Claude Code:

```bash
claude mcp add forge-mtg -- \
  /home/benjamin/work/vens/llamagic_venv/bin/python -m python_wrapper.mcp_server
```

or Claude Desktop (`claude_desktop_config.json`):

```json
{ "mcpServers": { "forge-mtg": {
    "command": "/home/benjamin/work/vens/llamagic_venv/bin/python",
    "args": ["-m", "python_wrapper.mcp_server"],
    "cwd": "/home2/benjamin/github_repos/MTG_forge/forge" } } }
```

> The server imports `python_wrapper`, so its working directory (or
> `PYTHONPATH`) must include the repo root.

### Tools

| Tool | Purpose |
|---|---|
| `new_game(deck, opponent_deck, opponent="ai", action_space="constrained", mana_mode="auto", ...)` | Start a game. Decks: a preset (`burn`, `bears`, `control`, `xburn`) or a decklist, one `4 Lightning Bolt` per line. `opponent="ai"` = Forge AI; `"self"` = you answer both seats. |
| `get_decision()` | The pending decision + your legal view of the game (this is also what every answer tool returns). |
| `play_card(ref)` | Priority: play/cast by card id or name. |
| `choose_options(refs)` | Targets / cards / modes / colours / scry order, by ids or names, in order. |
| `assign_pairs(pairs)` | Combat (`[attacker, defender]`) and amount decisions (`[option, amount]`). |
| `answer_number(n)` / `answer_yes_no(b)` / `answer_text(s)` | Numbers (X), confirms & mulligans, card naming. |
| `pass_or_decline()` | Pass priority / decline / cancel a cast. |
| `game_status()` | One-line summary. |

Every answer tool returns the outcome: the next decision (with any rejection
reason inline) or `GAME OVER` with the winner. There is deliberately **no
omniscient state tool** — the server only ever shows the deciding player's
legal view.

### Fairness & action space

- Hidden information: enforced by the engine's visibility rules (Phase D).
- Illegal answers: blocked + explained + re-asked, never auto-resolved (Phase C).
- `action_space="unconstrained"` (deprecated: `blind=True`): the options disappear from `get_decision`; the model must
  propose plays by id/name from the state alone, and learns the rules from the
  rejections (Phase E).
- `mana_mode="ask"`: manual mana — `pay_mana` decisions appear (choose `Auto`
  or specific sources).

## Notes

- One game per server process at a time; `new_game` replaces the previous game.
- The first `new_game` boots the JVM and card database (~2 s).
- The venv needs `JPype1` and `mcp` installed; the Forge jars must be built
  (see the [README](../README.md)).
