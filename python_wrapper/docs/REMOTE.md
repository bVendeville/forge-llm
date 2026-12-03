# Remote play — explicit setup guide

This guide is deliberately step-by-step and assumes nothing. Every command is
literal; expected output is shown where it matters.

**Vocabulary used throughout:**

- **HOST** — the machine that runs the game engine (Forge + this wrapper).
  It referees the game.
- **PLAYER** — the machine that makes the decisions (your LLM / orchestrator /
  Claude). It connects to the HOST over HTTP.

```
        HOST machine                              PLAYER machine
 ┌───────────────────────────┐            ┌────────────────────────────────┐
 │ Java 17 + built Forge jars │   HTTP    │ Option 1: Claude (MCP client)  │
 │ venv with JPype1 (+ mcp)   │◄─────────►│ Option 2: any Python ≥ 3.8     │
 │ one of:                    │           │   (standard library only —     │
 │  · mcp_server    port 8735 │           │    NO Java, NO jpype, NO Forge │
 │  · remote_server port 8736 │           │    build needed)               │
 └───────────────────────────┘            └────────────────────────────────┘
```

Both transports are thin wrappers over this project's own decision protocol.
Everything you know from local play crosses the wire unchanged:

- the engine referees everything; you cannot make an illegal move;
- **no AI fallback** — an invalid answer returns the *same* decision with
  `rejection_reason` filled in and `attempt` incremented;
- **hidden information** stays hidden (the shipped prompt/state is the deciding
  player's legal view);
- both **action spaces** (constrained / unconstrained) and the **auto/ask mana** toggle work remotely.

---

## What must be installed where

| | HOST | PLAYER (Option 1: Claude) | PLAYER (Option 2: Python) |
|---|---|---|---|
| Java 17 + `mvn` build of the fork | **yes** | no | no |
| Python venv with `JPype1` | **yes** | no | no |
| Python `mcp` package | only for Option 1 | (inside Claude) | no |
| This repo's `python_wrapper/` folder | **yes** (in the built fork) | no | **yes** (a plain copy or clone — no build) |
| Claude Code / Claude Desktop | no | **yes** | no |

The claim "no Java / jpype on the PLAYER" is tested: `remote_client.py` and
`llm_agent.py` import only the Python standard library.

**HOST one-time setup** (identical to local setup — skip if already done):

```bash
git clone -b remote-play git@github.com:bVendeville/forge-llm.git
cd forge-llm
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    mvn -pl forge-gui -am install -DskipTests -Dcheckstyle.skip=true
# venv: pip install JPype1        (plus:  pip install mcp   for Option 1)
```

---

## Option 1 — the PLAYER is Claude (MCP over HTTP)

### Step 1 — start the server on the HOST

```bash
cd /path/to/forge-llm
/path/to/venv/python -m python_wrapper.mcp_server --transport http \
    --host 127.0.0.1 --port 8735
```

Expected output (on stderr):

```
forge-mtg MCP server on http://127.0.0.1:8735/mcp
```

Leave it running. The JVM and card database load on the first `new_game`
(~2 s), not at startup.

### Step 2 — make it reachable, securely

**MCP HTTP has no authentication.** Anyone who can reach the port can play
(and replace) the hosted game. Pick one:

- **Recommended — SSH tunnel** (server stays bound to `127.0.0.1`). On the
  PLAYER machine:

  ```bash
  ssh -N -L 8735:127.0.0.1:8735 user@HOST &
  ```

  The server is now reachable on the PLAYER machine as
  `http://127.0.0.1:8735/mcp`.

- **Trusted LAN only** — start the server with `--host 0.0.0.0` and use
  `http://HOST_IP:8735/mcp` directly. Do **not** expose this to the internet.

### Step 3 — register the server on the PLAYER machine

Claude Code (one command):

```bash
claude mcp add --transport http forge-mtg http://127.0.0.1:8735/mcp
```

Claude Desktop — recent versions accept remote servers in
`claude_desktop_config.json`:

```json
{ "mcpServers": { "forge-mtg": { "type": "http",
    "url": "http://127.0.0.1:8735/mcp" } } }
```

(Use `http://HOST_IP:8735/mcp` if you chose the LAN route. If your Desktop
version doesn't accept `type: http` entries, use Claude Code instead — its
`claude mcp add --transport http` always works.)

### Step 4 — play

Tell Claude, for example:

> Use the forge-mtg tools. Start a game with `new_game` (deck `burn`, opponent
> deck `bears`, opponent `ai`), then read each decision and answer with the
> answer tools until the game ends.

Claude sees exactly what a seated player may legally see; every tool result
contains the next decision and, when an answer was invalid, the reason it was
rejected. Add `"action_space": "unconstrained"` to `new_game` to hide the legal options (the older `"blind": true` is still accepted).

**Stop:** Ctrl-C the server on the HOST. (`new_game` can also simply be called
again — one game exists at a time.)

---

## Option 2 — the PLAYER is your own Python code

### Step 1 — start the server on the HOST

```bash
cd /path/to/forge-llm
/path/to/venv/python -m python_wrapper.remote_server \
    --host 0.0.0.0 --port 8736 --token S3CRET
```

Expected output:

```
forge-mtg remote server on http://0.0.0.0:8736 (token required)
```

Without `--token` it prints `NO AUTH — trusted networks only`. Unlike MCP,
this server supports a shared secret — always set one when binding beyond
`127.0.0.1`.

### Step 2 — put the client code on the PLAYER machine

Only the `python_wrapper` folder is needed, and none of its Java parts run:

```bash
git clone -b remote-play git@github.com:bVendeville/forge-llm.git
cd forge-llm     # or copy just the python_wrapper/ folder somewhere on PYTHONPATH
```

Requirements on this machine: **Python ≥ 3.8. Nothing else.** No Java, no
`pip install` at all.

### Step 3 — smallest possible session (runnable as-is)

```python
import sys; sys.path.insert(0, "/path/to/forge-llm")
from python_wrapper.remote_client import RemoteForgeGame

game = RemoteForgeGame("http://HOST:8736", token="S3CRET")
game.new_game("burn", "bears", opponent="ai", your_name="Me")

d = game.current_decision
print(d.type.value)            # e.g. "choose_starting_player"
print(game.prompt_override)    # the full, fair, ready-for-an-LLM prompt

game.respond_choice("(you)")   # answer it; the NEXT decision is now loaded
print(game.current_decision.type.value)   # e.g. "mulligan"
game.respond_flag(True)                    # keep the hand
print(game.status())
```

### Step 4 — let an actual LLM play (agent code identical to local play)

```python
import sys; sys.path.insert(0, "/path/to/forge-llm")
from python_wrapper.remote_client import RemoteForgeGame
from python_wrapper.llm_agent import LLMAgent

def complete(prompt: str) -> str:                  # any provider
    import anthropic
    msg = anthropic.Anthropic().messages.create(
        model="claude-sonnet-4-5", max_tokens=300,
        messages=[{"role": "user", "content": prompt}])
    return msg.content[0].text

game = RemoteForgeGame("http://HOST:8736", token="S3CRET")
game.new_game("burn", "bears", opponent="ai")      # add action_space="unconstrained" to test rules knowledge
winner = game.play(LLMAgent(complete, on_exchange=lambda p, r: print(">>", r)))
print("winner:", winner, "| engine error:", game.get_error())
```

This works because every server payload includes a **server-built prompt**
(`game.prompt_override`) and `build_prompt()` uses it verbatim — `LLMAgent`
cannot tell local and remote games apart.

---

## `new_game` parameters (both transports)

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `deck` | string | `"burn"` | Your deck: a preset name or a decklist (format below). |
| `opponent_deck` | string | `"bears"` | The opponent's deck, same format. |
| `opponent` | `"ai"` \| `"self"` | `"ai"` | `"ai"`: Forge's AI plays seat 2. `"self"`: **you answer both seats** through the same connection (self-play). |
| `action_space` | string | `"constrained"` | `"unconstrained"` hides the legal options; propose by card id/name; illegal proposals are rejected with an explanation. |
| `blind` | bool | `false` | **Deprecated** alias: `true` = `"action_space": "unconstrained"`. |
| `mana_mode` | `"auto"` \| `"ask"` | `"auto"` | `"auto"`: engine taps mana. `"ask"`: each payment surfaces a `pay_mana` decision (option 0 = Auto). |
| `your_name` / `opponent_name` | string | `"Remote"` / `"Opponent"` | Display names (also used as refs, e.g. targeting a player by name). |

**Presets:** `burn`, `bears`, `control`, `xburn`.
**Decklist format:** one entry per line, `COUNT NAME`; blank lines and lines
starting with `#` are ignored:

```
4 Lightning Bolt
8 Goblin Guide
# any comment
20 Mountain
```

Unknown card names are skipped with a warning on the HOST console.

---

## The wire protocol (write your own client in any language)

Plain JSON over HTTP. If the server has a token, send
`Authorization: Bearer <token>` on **every** request (missing/wrong →
`401 {"error": "unauthorized"}`).

### Endpoints

| Method & path | Body | Returns |
|---|---|---|
| `POST /new_game` | the parameter object above | decision payload |
| `GET /decision` | — | decision payload (idempotent; use after reconnecting) |
| `POST /answer` | an answer object (below) | decision payload **for the next decision** |
| `GET /state?viewpoint=N` | — | player N's legal view of the game as JSON (omit `viewpoint` for the omniscient debug view — don't show that one to the model) |
| `GET /status` | — | one-line summary |

### The decision payload (real captured output)

`POST /new_game` with `{"deck":"burn","opponent_deck":"bears","opponent":"ai","your_name":"Me"}`
actually returns:

```json
{
 "game_over": false,
 "winner": null,
 "engine_error": null,
 "decision": {
  "type": "choose_starting_player",
  "player_id": 0,
  "prompt": "Who takes the first turn?",
  "min": 1, "max": 1, "optional": false,
  "options": [
   {"index": 0, "label": "Me (you)",  "kind": "player", "game_id": 0, "zone": ""},
   {"index": 1, "label": "Opponent",  "kind": "player", "game_id": 1, "zone": ""}
  ],
  "extra_options": [],
  "source_card_id": -1, "source_name": "",
  "rejection_reason": "", "attempt": 0
 },
 "prompt": "You are playing Magic: The Gathering as Me (player 0).\n\n=== Turn 0 — ..."
}
```

Field meanings:

- `game_over` / `winner` / `engine_error` — when `game_over` is `true`,
  `decision` and `prompt` are `null` and `winner` holds the winner's name
  (`null` = draw).
- `decision.type` — one of the `DecisionType` values documented in
  [API.md](API.md) (`priority`, `target`, `declare_attackers`, ...).
- `decision.options` — the legal choices. **Empty in the unconstrained action space** (except
  reveal-type decisions like scry, whose cards you are entitled to see).
- `decision.rejection_reason` / `attempt` — non-empty when your previous
  answer to this same decision was invalid. The engine did not advance.
  **This is the only failure mode: nothing is ever auto-answered for you.**
- `prompt` — a complete, fair, LLM-ready rendering (state from the deciding
  player's viewpoint + oracle text + recent log + the decision + the ACTION
  grammar). You may ignore it and use `decision` + `/state` instead.

### Answer objects — one per decision style

| `kind` | JSON body (literal examples) | Use for |
|---|---|---|
| `select` | `{"kind":"select","indices":[1]}` | choosing options **by index** (constrained action space) |
| `pairs` | `{"kind":"pairs","pairs":[[0,1],[2,1]]}` | combat / amounts by index pairs |
| `number` | `{"kind":"number","n":3}` | `choose_number` (e.g. X) |
| `text` | `{"kind":"text","text":"Forest"}` | naming a card |
| `flag` | `{"kind":"flag","value":true}` | yes/no, keep/mulligan |
| `pass` | `{"kind":"pass"}` | pass priority / decline / cancel a cast |
| `play` | `{"kind":"play","ref":"Lightning Bolt"}` or `{"kind":"play","ref":42}` | priority, **by card name or id** (required in the unconstrained action space) |
| `choice` | `{"kind":"choice","refs":["Opponent"]}` | any selection **by name/id** |
| `pairs_ref` | `{"kind":"pairs_ref","pairs":[[42,"Opponent"]]}` | combat by name/id (`[attacker, defender]`); amounts: `[option, amount]` |
| `reject` | `{"kind":"reject","reason":"could not parse the model reply"}` | orchestrator-side rejection: re-presents the same decision with your reason attached |

A complete `curl` exchange:

```bash
curl -s -X POST http://HOST:8736/answer \
  -H "Authorization: Bearer S3CRET" -H "Content-Type: application/json" \
  -d '{"kind":"choice","refs":["(you)"]}'
# → the full payload for the NEXT decision (e.g. the mulligan)
```

---

## What works / what doesn't (explicit)

| Capability | Status |
|---|---|
| Full games, HOST-refereed, PLAYER-decided | ✅ tested end-to-end over real sockets |
| Constrained and unconstrained action space remotely | ✅ (unconstrained: options stripped on the wire) |
| Rejections with reasons crossing the wire | ✅ (incl. orchestrator `reject`) |
| `LLMAgent` unchanged between local and remote | ✅ |
| Hidden information (fair prompts/states) | ✅ |
| Auto / ask mana | ✅ |
| Client on a machine with no Java/Forge | ✅ (stdlib-only, verified) |
| Reconnect after a client crash | ✅ `GET /decision` re-fetches the pending decision |
| Several **spectators** reading `/state` | ✅ (read-only calls are safe) |
| Two PLAYER machines each controlling **one seat** | ❌ not yet — one client answers all Python seats (`opponent:"self"` = self-play on one connection) |
| More than one hosted game per server | ❌ `new_game` replaces the current game |
| TLS / encryption | ❌ plain HTTP — use SSH tunnels |
| Joining a **vanilla** Forge host (playing humans on the stock client) | ❌ different project (deliberately not built — see the maintainability note below) |

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Connection refused` | Server not running, wrong port, or bound to `127.0.0.1` while you connect from outside — use the SSH tunnel or `--host 0.0.0.0`. Check firewall (`ufw status`). |
| `401 unauthorized` | Missing/wrong token. The client must send `Authorization: Bearer <token>` (pass `token=` to `RemoteForgeGame`). |
| `RemoteGameError: no game in progress` | Call `new_game` first (also happens after the server restarts — the game lives in server memory). |
| Client timeout while the model thinks | Harmless — the *game* waits forever for an answer. Raise the client timeout: `RemoteForgeGame(url, token, timeout=600)`. |
| `Address already in use` | Another server on that port: pick another `--port` or kill the old process. |
| Answers seem ignored / weird field errors | **Version skew**: HOST and PLAYER run different copies of `python_wrapper`. Keep both on the same branch commit. |
| First `new_game` is slow (~2 s) | Normal: the JVM and the ~30k-card database load once per server process. |
| Server prints card-loader noise at startup | Harmless Forge data warnings ("was not assigned to any set", ...). |

## Why this design (maintainability)

Both transports wrap **our own** protocol and never touch Forge's network
code. Consequence: upstream Forge updates affect remote play *exactly* as much
as local play — through the single `PlayerControllerBridge` seam — and nothing
else. The alternative (speaking Forge's native netplay protocol to join stock
hosts) was deliberately not built: it couples to serialized Java internals that
break silently between Forge versions.
