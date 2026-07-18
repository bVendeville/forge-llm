# Remote play

One machine **hosts** the game (runs Forge + this wrapper); another machine
**plays** it (runs the LLM/orchestrator). Two transports are provided — both
are thin wrappers over *our own* decision protocol, so they add **zero**
coupling to Forge and inherit every guarantee unchanged: engine-refereed rules,
no AI fallback (rejections cross the wire with their reasons), fair hidden
information, assisted or blind mode, auto/ask mana.

```
   HOST machine                        PLAYER machine
 ┌─────────────────────┐   HTTP    ┌──────────────────────────┐
 │ Forge engine (JVM)  │◄─────────►│ LLM / orchestrator        │
 │ python_wrapper      │           │ (no JVM, no Forge needed) │
 │ remote_server  :8736│           │ RemoteForgeGame + LLMAgent│
 │ mcp_server     :8735│           │   …or any MCP client      │
 └─────────────────────┘           └──────────────────────────┘
```

## Option 1 — MCP over HTTP (for Claude and other MCP clients)

**Host:**

```bash
/path/to/venv/python -m python_wrapper.mcp_server --transport http \
    --host 0.0.0.0 --port 8735
```

**Player machine** (Claude Code):

```bash
claude mcp add --transport http forge-mtg http://HOST:8735/mcp
```

Claude then plays exactly as it would locally: `new_game`, read the decision,
answer with the tools. **MCP HTTP has no authentication** — bind to
`127.0.0.1` and reach it through an SSH tunnel
(`ssh -L 8735:127.0.0.1:8735 host`), or keep it on a trusted network.

## Option 2 — the plain HTTP protocol (for Python orchestrators)

**Host:**

```bash
/path/to/venv/python -m python_wrapper.remote_server --host 0.0.0.0 \
    --port 8736 --token S3CRET
```

**Player machine** — only the Python standard library is needed (no JVM, no
jpype, no Forge checkout; just the `python_wrapper` package on the path):

```python
from python_wrapper.remote_client import RemoteForgeGame
from python_wrapper.llm_agent import LLMAgent

game = RemoteForgeGame("http://HOST:8736", token="S3CRET")
game.new_game("burn", "bears", opponent="ai")        # presets or decklist text
# game.new_game(deck, opp_deck, blind=True, mana_mode="ask", opponent="self")
winner = game.play(LLMAgent(my_complete_fn))
```

`RemoteForgeGame` mirrors the local answering surface (`respond_select/pairs/
number/text/flag/pass`, `respond_play/choice/pairs_ref`, `declare_*`,
`reject`, `play(agent)`, `current_decision`, `get_state(viewpoint)` as a dict,
`status()`), and every payload ships a **server-built fair prompt** — which
`build_prompt` uses verbatim — so an `LLMAgent` runs **unchanged** against
local and remote games.

### Wire protocol (if you want to write your own client)

JSON over HTTP; `Authorization: Bearer <token>` when the host sets one.

| Endpoint | Body → Result |
|---|---|
| `POST /new_game` | `{deck, opponent_deck, opponent: "ai"\|"self", blind, mana_mode, your_name, opponent_name}` → decision payload |
| `GET /decision` | → decision payload (re-fetch after reconnect) |
| `POST /answer` | `{kind: select\|pairs\|number\|text\|flag\|pass\|play\|choice\|pairs_ref\|reject, ...}` → **next** decision payload |
| `GET /state?viewpoint=N` | that player's legal view (omit for omniscient debug) |
| `GET /status` | one-line summary |

Decision payload: `{game_over, winner, engine_error, decision: {type, player_id,
prompt, min, max, optional, options[], extra_options[], rejection_reason,
attempt, ...}, prompt: "<full fair prompt>"}`. In blind mode `options` arrive
empty (reveal-type decisions excepted) — propose by card id/name with
`play`/`choice`/`pairs_ref`; illegal proposals return the same decision with
`rejection_reason` set.

## Notes & limits

- **Security**: plain HTTP. Use `--token`, bind narrowly, prefer SSH tunnels.
- One hosted game at a time per server; `new_game` replaces it.
- A single client answers **all** Python-driven seats (`opponent="self"` =
  self-play through one connection). Per-seat sessions (LLM-vs-LLM across two
  machines) are a possible later addition.
- The maintenance profile is unchanged: these modules touch only our own
  protocol, so Forge updates affect remote play exactly as much as local play
  (i.e. through the same `PlayerControllerBridge` seam).
