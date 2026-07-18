# Troubleshooting

Common issues, what causes them, and how to fix them. See also
[ARCHITECTURE.md](ARCHITECTURE.md) for the underlying model.

## `ModuleNotFoundError: No module named 'jpype'`
The wrapper needs [JPype](https://jpype.readthedocs.io). Run with an interpreter
that has it:

```bash
/home/benjamin/work/vens/llamagic_venv/bin/python   # already has jpype 1.6.0
# or in your own env:
pip install JPype1
```

## `RuntimeError: Java 17+ not found`
`boot()` auto-detects common JDK locations. If yours isn't found, pass it:

```python
boot(java_home="/usr/lib/jvm/java-17-openjdk-amd64")
```

Java 17 or 21 is required at runtime. Note your system `java`/`mvn` may default
to a different JDK — that only affects the *build* (see next item); the runtime
JVM is chosen by `boot()`.

## Build fails: `Could not find artifact forge:forge:pom:${revision}`
You tried to build `forge-gui` on its own (or with `-o`/offline). The Forge build
uses a composed `${revision}` version that only resolves in a reactor build.
Build from the **repo root with `-am`**, online, using Java 17:

```bash
cd /home2/benjamin/github_repos/MTG_forge/forge
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    mvn -pl forge-gui -am install -DskipTests -Dcheckstyle.skip=true
```

`-am` ("also make") rebuilds `forge-core`, `forge-game`, `forge-ai` and
`forge-gui`. After the first such build they are installed in `~/.m2`, but keep
using `-am` to avoid the `${revision}` resolution problem.

## The build "succeeds" but my Java changes don't take effect
The wrapper loads the **jars** under each module's `target/`. Make sure the build
actually produced a new `forge-gui/target/forge-gui-*.jar` (check its
timestamp), and **start a fresh Python process** — the JVM loads the jar once at
startup and a long-lived process won't pick up a rebuild.

## `game.awaitDecision()` / the program hangs forever
The engine is parked waiting for an answer you never gave. Every
`current_decision` must be answered with exactly one `respond_*` / `take_action`
/ `declare_*` call before the game can advance.

- Using `game.play(agent)`? It raises a clear `RuntimeError` if your `agent`
  returns without answering — fix the agent to always answer.
- Hand-rolling the loop? Make sure every branch answers, including decision
  types you didn't expect (default to `respond_pass()`).

## `ValueError: Card not found: <name>`
`DeckBuilder`/`ForgeBridge.get_card` couldn't find that card. Check the exact
spelling (Forge uses the Oracle name), and for split/double-faced cards use the
full Forge name. To pin a printing, pass a set code: `get_card("Lightning Bolt",
"M10")`. Unknown names in `DeckBuilder` print a warning and are skipped.

## A game ends instantly or oddly; `get_error()` is not `None`
An exception was thrown on the Forge game thread (often an illegal action a
policy tried to force, or a not-yet-supported card interaction). Inspect it:

```python
print(game.get_error())
```

The bridge validates combat (`canAttack`/`canBlock`) and targeting
(`isTargetNumberValid`) before applying them, so most illegal answers are
ignored rather than fatal — but a genuinely unsupported card can still surface
here. Try simpler decks to isolate the card.

## Only one player shows up in `get_state().players` late in the game
Expected. Forge removes a player from the game's player list once they lose, so
near the end `players` may contain only the survivor. Use `winner_name` /
`get_winner()` for the result.

## Lots of `ComputerUtilMana: ... was not paid` / `AI failed to play` in the logs
This should not happen with the wrapper's affordability filter (only payable
plays are offered). If you see it, you're likely **executing a `SpellAbility`
yourself** outside `playChosenSpellAbility`, or you modified the enumeration.
Route plays through the normal `priority` → `take_action` flow.

## Performance / memory
- `boot()` takes ~2 s (loads ~30k card scripts once); a full 2-player game runs
  in well under a second. **Reuse the process** — the JVM **cannot be restarted**
  within a process, so run many games in one interpreter.
- Increase heap if you run very long or many concurrent games:
  `boot(jvm_args=["-Xmx4g"])`.
- Don't call `jpype.shutdownJVM()` if you intend to keep playing — it can't be
  brought back up.

## Verbose card-loading output on startup
Lines like `The card X was not assigned to any set ...` and `Upcoming set ...`
come from Forge's card loader and are harmless. Filter them in your own logging
if they're noisy.
