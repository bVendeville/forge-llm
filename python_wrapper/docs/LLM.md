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
blind mode hides the legal-move list entirely.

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
  in blind mode), and a per-type answer hint;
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
# game.set_blind_mode(True)   # to test the model's own rules knowledge
winner = game.play(LLMAgent(complete, on_exchange=lambda p, r: print(r)))
```

`LLMAgent(complete, include_log=..., oracle=..., on_exchange=...)`. The agent is
stateless per decision; rejections carry the context the model needs to
self-correct.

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
| `new_game(deck, opponent_deck, opponent="ai", blind=False, mana_mode="auto", ...)` | Start a game. Decks: a preset (`burn`, `bears`, `control`, `xburn`) or a decklist, one `4 Lightning Bolt` per line. `opponent="ai"` = Forge AI; `"self"` = you answer both seats. |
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

### Fairness & modes

- Hidden information: enforced by the engine's visibility rules (Phase D).
- Illegal answers: blocked + explained + re-asked, never auto-resolved (Phase C).
- `blind=True`: the options disappear from `get_decision`; the model must
  propose plays by id/name from the state alone, and learns the rules from the
  rejections (Phase E).
- `mana_mode="ask"`: manual mana — `pay_mana` decisions appear (choose `Auto`
  or specific sources).

## Notes

- One game per server process at a time; `new_game` replaces the previous game.
- The first `new_game` boots the JVM and card database (~2 s).
- The venv needs `JPype1` and `mcp` installed; the Forge jars must be built
  (see the [README](../README.md)).
