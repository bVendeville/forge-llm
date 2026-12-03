"""
MCP server - lets an LLM play Forge MTG through Model Context Protocol tools.

Run (stdio transport)::

    /path/to/venv/python -m python_wrapper.mcp_server

Claude Code:  claude mcp add forge-mtg -- /path/to/venv/python -m python_wrapper.mcp_server
Claude Desktop (claude_desktop_config.json)::

    { "mcpServers": { "forge-mtg": {
        "command": "/path/to/venv/python",
        "args": ["-m", "python_wrapper.mcp_server"] } } }

The tool surface is deliberately player-shaped: `new_game` seats the LLM,
`get_decision` shows the current decision **from the deciding player's legal
viewpoint** (hidden information stays hidden; there is no omniscient tool), and
the `answer_*` tools act. Invalid answers are never auto-resolved: the tool
result carries the rejection reason and the same decision is asked again.
Supports both action spaces: constrained (legal moves listed) and
unconstrained (legal moves hidden,
propose by card id/name — for testing the model's own rules knowledge).
"""

import sys
from typing import List, Optional

from .action_space import normalize_action_space

_GAME = None          # the single active ForgeGame
_NAMES = ("LLM", "Opponent")

PRESET_DECKS = {
    "burn": "8 Lightning Bolt\n4 Shock\n8 Goblin Guide\n20 Mountain",
    "bears": "12 Grizzly Bears\n8 Llanowar Elves\n20 Forest",
    "control": "6 Preordain\n4 Cryptic Command\n8 Snapping Drake\n22 Island",
    "xburn": "6 Fireball\n4 Fling\n8 Goblin Guide\n22 Mountain",
}


# ---------------------------------------------------------------------------
# Core (plain functions -- also unit-testable without an MCP client)
# ---------------------------------------------------------------------------

def _parse_decklist(spec: str):
    """A preset name or a decklist ('4 Lightning Bolt' per line) -> DeckBuilder."""
    from .game_interface import DeckBuilder
    spec = (spec or "").strip()
    if spec.lower() in PRESET_DECKS:
        name, spec = spec, PRESET_DECKS[spec.lower()]
    else:
        name = "Custom"
    builder = DeckBuilder(name)
    for line in spec.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if parts[0].isdigit() and len(parts) == 2:
            builder.add_card(parts[1].strip(), int(parts[0]))
        else:
            builder.add_card(line, 1)
    return builder


def _render_now(prefix: str = "") -> str:
    """The current situation: game over, or the pending decision + fair state."""
    from .render import build_prompt
    g = _GAME
    if g is None:
        return "No game in progress. Call new_game first."
    d = g.current_decision
    if d is None or g.is_game_over():
        err = g.get_error()
        out = ["=== GAME OVER ===",
               f"Winner: {g.winner_name or 'draw'}"]
        if hasattr(g, "solved"):                      # puzzle game
            out.append(f"Puzzle solved: {'yes' if g.solved else 'no'}")
        if err:
            out.append(f"(game thread error: {err})")
        return (prefix + "\n\n" if prefix else "") + "\n".join(out)
    body = build_prompt(g, d, include_log=True)
    brief = getattr(g, "briefing", "")               # puzzle statement, if any
    if brief:
        body = brief + "\n\n" + body
    return (prefix + "\n\n" if prefix else "") + body


def core_new_game(deck: str, opponent_deck: str, opponent: str = "ai",
                  action_space: Optional[str] = None, mana_mode: str = "auto",
                  your_name: str = "LLM", opponent_name: str = "Opponent",
                  blind: Optional[bool] = None) -> str:
    """Start a new game. Decks: a preset name (burn/bears/control/xburn) or a
    decklist, one '4 Lightning Bolt' entry per line. opponent: 'ai' (Forge AI)
    or 'self' (you answer both seats). action_space: 'constrained' (legal
    moves listed, default) or 'unconstrained' (legal moves hidden; propose
    moves by card id/name). mana_mode: 'auto' or 'ask'. blind: deprecated
    alias (true = unconstrained)."""
    global _GAME, _NAMES
    from .forge_bridge import boot
    from .game_interface import ForgeGame
    boot()
    d1 = _parse_decklist(deck)
    d2 = _parse_decklist(opponent_deck)
    controls = (True, opponent.strip().lower() != "ai")
    space = normalize_action_space(action_space, blind)
    g = ForgeGame().create_game(d1, d2, your_name, opponent_name,
                                python_controls=controls)
    if mana_mode == "ask":
        g.set_mana_mode("ask")
    g.set_action_space(space)
    _GAME = g
    _NAMES = (your_name, opponent_name)
    mode = f"{space} action space, mana={mana_mode}, vs {opponent}"
    return _render_now(f"New game started ({mode}).")


def core_list_puzzles(preset: str = "win-this-turn", difficulty: str = "",
                      limit: int = 50, offset: int = 0) -> str:
    """List Forge's bundled puzzles (fixed positions, no randomness). preset:
    'win-this-turn' (default), 'win' or 'all'. difficulty: optional, e.g.
    'Common' or 'Rare'. Returns one line per puzzle: id, difficulty, name."""
    from .puzzles import list_puzzles
    pz = list_puzzles(preset=preset, difficulty=difficulty or None)
    page = pz[offset:offset + limit]
    lines = [f"{len(pz)} puzzles (showing {offset}..{offset + len(page) - 1}):"]
    lines += [f"{p.id} | {p.difficulty or '?'} | {p.name}" for p in page]
    return "\n".join(lines)


def core_new_puzzle(puzzle_id: str, action_space: Optional[str] = None,
                    mana_mode: str = "auto",
                    blind: Optional[bool] = None) -> str:
    """Start one of Forge's puzzles (see list_puzzles) with you as the
    solver against the Forge AI. The goal and turn limit are shown with every
    decision; the engine declares you the winner when the goal is met and you
    lose when the turn limit runs out. action_space/mana_mode (and the
    deprecated blind) as in new_game."""
    global _GAME, _NAMES
    from .forge_bridge import boot
    from .puzzles import PuzzleGame, get_puzzle
    boot()
    space = normalize_action_space(action_space, blind)
    g = PuzzleGame().start_puzzle(get_puzzle(puzzle_id.strip()),
                                  solver_name="LLM", opponent_name="Opponent")
    if mana_mode == "ask":
        g.set_mana_mode("ask")
    g.set_action_space(space)
    _GAME = g
    _NAMES = ("LLM", "Opponent")
    mode = f"{space} action space, mana={mana_mode}"
    return _render_now(f"Puzzle {g.puzzle.id} started ({mode}).")


def _answered() -> str:
    return _render_now()


def _need_game() -> Optional[str]:
    if _GAME is None:
        return "No game in progress. Call new_game first."
    if _GAME.current_decision is None:
        return _render_now()
    return None


def core_get_decision() -> str:
    """The pending decision plus your legal view of the game (hidden
    information stays hidden). Answer with one of the answer tools."""
    return _render_now()


def core_play_card(ref: str) -> str:
    """Answer a 'priority' decision: play/cast by card id or name
    (e.g. '42' or 'Lightning Bolt'). Use pass_or_decline to pass."""
    err = _need_game()
    if err:
        return err
    _GAME.respond_play(_coerce(ref))
    return _answered()


def core_choose_options(refs: List[str]) -> str:
    """Answer a selection decision (targets, cards, modes, colours, scry order,
    ...) with card/player ids or names, in order."""
    err = _need_game()
    if err:
        return err
    if not refs:
        _GAME.respond_pass()
    else:
        _GAME.respond_choice(*[_coerce(r) for r in refs])
    return _answered()


def core_assign_pairs(pairs: List[List[str]]) -> str:
    """Answer a paired decision. Combat: [attacker_or_blocker, its target] by
    id/name. Damage/shield/mana amounts: [option, amount]."""
    err = _need_game()
    if err:
        return err
    if not pairs:
        _GAME.respond_pass()
    else:
        _GAME.respond_pairs_ref([(_coerce(a), _coerce(b)) for a, b in pairs])
    return _answered()


def core_answer_number(n: int) -> str:
    """Answer a number decision (e.g. the value of X)."""
    err = _need_game()
    if err:
        return err
    _GAME.respond_number(int(n))
    return _answered()


def core_answer_yes_no(answer: bool) -> str:
    """Answer a yes/no decision (confirm, keep-or-mulligan: yes = keep)."""
    err = _need_game()
    if err:
        return err
    _GAME.respond_flag(bool(answer))
    return _answered()


def core_answer_text(text: str) -> str:
    """Answer a free-text decision (e.g. naming a card)."""
    err = _need_game()
    if err:
        return err
    _GAME.respond_text(text)
    return _answered()


def core_pass_or_decline() -> str:
    """Pass priority / decline an optional choice / cancel a cast during
    targeting or cost payment."""
    err = _need_game()
    if err:
        return err
    _GAME.respond_pass()
    return _answered()


def core_game_status() -> str:
    """One-line status: turn, phase, life totals, whose decision is pending."""
    g = _GAME
    if g is None:
        return "No game in progress."
    if g.is_game_over():
        return f"Game over. Winner: {g.winner_name or 'draw'}"
    st = g.get_state()
    lives = ", ".join(f"{p.name} {p.life}" for p in st.players)
    d = g.current_decision
    pending = f"{d.type.value} for player {d.player_id}" if d else "none"
    return (f"Turn {st.turn}, {st.phase.name}. Life: {lives}. "
            f"Pending decision: {pending}.")


def _coerce(ref):
    s = str(ref).strip()
    return int(s) if s.lstrip("-").isdigit() else s


# ---------------------------------------------------------------------------
# MCP wiring
# ---------------------------------------------------------------------------

def build_server():
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP(
        "forge-mtg",
        instructions=(
            "Play full games of Magic: The Gathering, refereed by the Forge "
            "rules engine. Start with new_game (or new_puzzle for a fixed "
            "'win this turn' position from list_puzzles), then loop: read the decision "
            "(returned by every tool) and answer with play_card / "
            "choose_options / assign_pairs / answer_number / answer_yes_no / "
            "answer_text / pass_or_decline. Invalid answers are rejected with "
            "an explanation and the decision is re-asked. You only ever see "
            "what your player may legally see."),
    )
    mcp.tool(name="new_game")(core_new_game)
    mcp.tool(name="list_puzzles")(core_list_puzzles)
    mcp.tool(name="new_puzzle")(core_new_puzzle)
    mcp.tool(name="get_decision")(core_get_decision)
    mcp.tool(name="play_card")(core_play_card)
    mcp.tool(name="choose_options")(core_choose_options)
    mcp.tool(name="assign_pairs")(core_assign_pairs)
    mcp.tool(name="answer_number")(core_answer_number)
    mcp.tool(name="answer_yes_no")(core_answer_yes_no)
    mcp.tool(name="answer_text")(core_answer_text)
    mcp.tool(name="pass_or_decline")(core_pass_or_decline)
    mcp.tool(name="game_status")(core_game_status)
    return mcp


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(
        description="Forge MTG MCP server (stdio for local clients, "
                    "http for remote play).")
    ap.add_argument("--transport", choices=("stdio", "http"), default="stdio",
                    help="stdio (default) or http (streamable-http, remote play)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address for http (use 0.0.0.0 to accept remote "
                         "connections — prefer an SSH tunnel; MCP has no auth)")
    ap.add_argument("--port", type=int, default=8735, help="port for http")
    args = ap.parse_args()

    server = build_server()
    if args.transport == "http":
        server.settings.host = args.host
        server.settings.port = args.port
        print(f"forge-mtg MCP server on http://{args.host}:{args.port}/mcp",
              file=sys.stderr)
        server.run(transport="streamable-http")
    else:
        server.run()  # stdio


if __name__ == "__main__":
    sys.exit(main())
