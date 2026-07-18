# Human vs LLM — you on the real game client, the LLM across the table

This is the setup where **you play a normal game in the Forge desktop app**
(your fork's build — same app, same UI) and the **"AI" opponent is actually an
LLM** running on another machine (or the same one).

How it works: launching the desktop app with `-Dllm.port=<port>` turns every
AI opponent created in the lobby into a **bridge seat**. That seat's decisions
are served over HTTP in the exact wire format of
[remote play](REMOTE.md), so the standard client (`RemoteForgeGame` +
`LLMAgent`) plays it — with the same fair prompts, the same no-AI rejection
loop, and hidden information enforced by the engine.

```
      LAPTOP (you)                                WORKSTATION (the LLM)
 ┌───────────────────────────────┐   HTTP   ┌───────────────────────────────┐
 │ Forge desktop app (your fork) │◄────────►│ RemoteForgeGame + LLMAgent    │
 │  -Dllm.port=8737              │          │ (Python; may call any model)  │
 │  you play seat 1 in the GUI   │          │ plays the "AI" seat           │
 └───────────────────────────────┘          └───────────────────────────────┘
```

Either machine can host — two ready-made deployments below.

---

## Deployment 1 — you play on the laptop (recommended)

### One-time, on the laptop

Build the fork's desktop app (needs Java 17 + Maven):

```bash
git clone -b human-vs-llm git@github.com:bVendeville/forge-llm.git
cd forge-llm
JAVA_HOME=/path/to/java-17 mvn -pl forge-gui-desktop -am install \
    -DskipTests -Dcheckstyle.skip=true
```

### Every session

**1. Laptop — start the app with the LLM seat enabled:**

```bash
java -Dllm.port=8737 -Dllm.token=S3CRET \
     -jar forge-gui-desktop/target/forge-gui-desktop-*-jar-with-dependencies.jar
```

Console shows: `[forge.python] remote LLM seat server on http://127.0.0.1:8737 (token required)`.

**2. Laptop — expose the seat to the workstation** (you already SSH to it):

```bash
ssh -N -R 8737:127.0.0.1:8737 user@WORKSTATION &
```

(`-R` = reverse tunnel: the WS can now reach the laptop's seat server at its
own `127.0.0.1:8737`.)

**3. Workstation — start the LLM player** (it waits for you):

```python
import sys; sys.path.insert(0, "/path/to/forge-llm")
from python_wrapper.remote_client import RemoteForgeGame
from python_wrapper.llm_agent import LLMAgent

def complete(prompt):                      # plug in any model
    import anthropic
    return anthropic.Anthropic().messages.create(
        model="claude-sonnet-4-5", max_tokens=300,
        messages=[{"role": "user", "content": prompt}]).content[0].text

game = RemoteForgeGame("http://127.0.0.1:8737", token="S3CRET")
game.wait_until_ready(timeout=3600)        # blocks until you start a match
print("Game on!")
winner = game.play(LLMAgent(complete, on_exchange=lambda p, r: print(">>", r)))
print("winner:", winner)
```

**4. Laptop — play normally:** *Constructed → pick your deck → leave the
opponent as an AI player → Start*. The console prints
`[forge.python] seat '<name>' will be played remotely`. Every decision of that
seat now goes to the workstation; you just play your side in the GUI.

When the match ends the workstation script prints the winner. Start another
match in the GUI and re-run (or loop) the script — the seat server keeps
serving.

## Deployment 2 — everything on the workstation, displayed on the laptop

If you'd rather not build anything on the laptop: run the desktop app **on the
WS** and display it remotely, with the LLM script also on the WS.

```bash
# laptop
ssh -X user@WORKSTATION           # or xpra for a much smoother experience
# workstation (over that session)
cd forge-llm
java -Dllm.port=8737 -jar forge-gui-desktop/target/forge-gui-desktop-*-jar-with-dependencies.jar &
# workstation (second shell): same Python script as above, no tunnel needed
```

Same flow; the GUI just renders across the SSH connection.

---

## Details worth knowing

- **Which seats become the LLM:** with `-Dllm.port` set, *every* AI opponent
  created in the lobby is bridged (multiplayer lobbies: all AI seats share one
  connection — your script answers each seat's decisions as they come).
  Without the property, the app behaves 100% stock.
- **Fail-safe:** if the seat server can't start (port taken), the app falls
  back to the normal AI and says so on the console.
- **Fairness:** the LLM's prompts are rendered from *its* seat's legal view
  (engine visibility rules) — it does not see your hand.
- **Rejections:** illegal/unsupported proposals are never auto-resolved; the
  same decision returns with `rejection_reason`, exactly as in local play.
- **System properties:** `llm.port` (required), `llm.token` (recommended),
  `llm.bind` (default `127.0.0.1`; prefer tunnels over `0.0.0.0`).
- **Endpoints served:** `GET /decision`, `POST /answer`, `GET /status` — same
  payloads as [REMOTE.md](REMOTE.md). (No `/new_game` — games start from the
  GUI; no `/state` — the shipped prompt carries the legal view.)
- **Timing:** the seat waits indefinitely for the LLM; you'll see the game
  pause on its turns while the model thinks. `wait_until_ready` handles the
  time before you click Start.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Script says `no game became available` | Start a match in the GUI (with an AI opponent) — the seat only exists once a match begins. Check the tunnel is up. |
| `unauthorized` | Token mismatch between `-Dllm.token` and `RemoteForgeGame(..., token=)`. |
| Console: `seat server failed to start` | Port in use — change `-Dllm.port` on both sides. |
| The "AI" plays instantly/normally | The property wasn't set on the *java* command line, or the fallback fired (see console). |
| GUI freezes on the opponent's turn | Not a freeze — the seat is waiting for the LLM script; make sure it's running and connected. |
