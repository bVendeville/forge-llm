"""
Render - LLM-friendly text views of the game.

Turns :class:`~python_wrapper.game_state.GameState` snapshots and
:class:`~python_wrapper.decisions.Decision` objects into compact prose an LLM
can reason over, plus a ready-to-use prompt builder with a small ``ACTION:``
answer grammar (parsed by :mod:`python_wrapper.llm_agent`).

All rendering is **fair by default**: :func:`build_prompt` renders the state
from the deciding player's viewpoint (hidden information stays hidden).
"""

from typing import Dict, List, Optional

from .game_state import GameState, PlayerState, CardState
from .decisions import Decision, DecisionType

# ---------------------------------------------------------------------------
# Oracle text lookup (cached; game cards only carry names)
# ---------------------------------------------------------------------------

_ORACLE_CACHE: Dict[str, str] = {}

_BASIC_LANDS = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}


def oracle_text(card_name: str) -> str:
    """Oracle rules text for a card name ('' if unknown/hidden)."""
    if not card_name or card_name.startswith("["):
        return ""
    if card_name in _ORACLE_CACHE:
        return _ORACLE_CACHE[card_name]
    text = ""
    try:
        from .forge_bridge import ForgeBridge
        rules = ForgeBridge.get_card(card_name).getRules()
        text = str(rules.getOracleText() or "").strip()
        mc = str(rules.getManaCost() or "").strip()
        tp = str(rules.getType() or "").strip()
        head = f"{tp}" + (f" — {mc}" if mc and mc != "no cost" else "")
        text = (head + "\n" + text).strip()
    except Exception:
        text = ""
    _ORACLE_CACHE[card_name] = text
    return text


# ---------------------------------------------------------------------------
# Cards / zones / players
# ---------------------------------------------------------------------------

def _card_line(c: CardState) -> str:
    bits = [c.name]
    if c.mana_cost and c.mana_cost != "no cost":
        bits.append(c.mana_cost)
    if c.power is not None:
        bits.append(f"{c.power}/{c.toughness}")
    if c.loyalty is not None:
        bits.append(f"loyalty {c.loyalty}")
    if c.id >= 0:
        bits.append(f"[id {c.id}]")
    flags = []
    if c.is_tapped:
        flags.append("tapped")
    if c.damage:
        flags.append(f"{c.damage} damage marked")
    for name, n in (c.counters or {}).items():
        flags.append(f"{n}x {name}")
    if flags:
        bits.append("(" + ", ".join(flags) + ")")
    return " ".join(bits)


def _zone_inline(cards: List[CardState], empty: str = "(empty)") -> str:
    if not cards:
        return empty
    return "; ".join(_card_line(c) for c in cards)


def _player_block(p: PlayerState, you: bool) -> str:
    who = f"{'You' if you else 'Opponent'}: {p.name} (player {p.id})"
    lines = [f"{who} — {p.life} life"
             + (f", {p.poison_counters} poison" if p.poison_counters else "")
             + (" — ACTIVE TURN" if p.is_active else "")]
    hidden_hand = p.hand.cards and all(c.name == "[Hidden]" for c in p.hand.cards)
    if hidden_hand:
        lines.append(f"  Hand: {p.hand.size} card(s), hidden")
    else:
        lines.append(f"  Hand ({p.hand.size}): {_zone_inline(p.hand.cards)}")
    lines.append(f"  Library: {p.library.size} card(s)")
    lines.append(f"  Battlefield ({p.battlefield.size}): {_zone_inline(p.battlefield.cards)}")
    if p.graveyard.size:
        lines.append(f"  Graveyard ({p.graveyard.size}): {_zone_inline(p.graveyard.cards)}")
    if p.exile.size:
        lines.append(f"  Exile ({p.exile.size}): {_zone_inline(p.exile.cards)}")
    if not p.mana_pool.is_empty():
        mp = p.mana_pool
        pool = ", ".join(f"{n} {c}" for c, n in
                         (("W", mp.white), ("U", mp.blue), ("B", mp.black),
                          ("R", mp.red), ("G", mp.green), ("C", mp.colorless)) if n)
        lines.append(f"  Floating mana: {pool}")
    return "\n".join(lines)


def render_state(state: GameState, viewpoint: Optional[int] = None,
                 oracle: bool = True) -> str:
    """
    Render a game state as text. Pass the snapshot already taken from the right
    viewpoint (``game.get_state(viewpoint=...)``); ``viewpoint`` here only says
    which player to present as "You".
    """
    lines = [f"=== Turn {state.turn} — {state.phase.name} — "
             f"active player: {state.active_player_id} ==="]
    me = state.get_player(viewpoint) if viewpoint is not None else None
    ordered = ([me] + [p for p in state.players if me is None or p.id != me.id]) \
        if me is not None else list(state.players)
    for p in ordered:
        if p is None:
            continue
        lines.append(_player_block(p, you=(me is not None and p.id == me.id)))
    if state.stack:
        lines.append("Stack (top resolves first):")
        for item in reversed(state.stack):
            lines.append(f"  * {item.ability_name} (controller: player {item.controller_id})")
    else:
        lines.append("Stack: (empty)")
    cmb = state.combat
    if cmb.is_combat_phase and cmb.attackers:
        lines.append(f"Combat: attackers {cmb.attackers}"
                     + (f", blocks {cmb.blockers}" if cmb.blockers else ""))
    if oracle:
        ref = _oracle_appendix(state)
        if ref:
            lines.append(ref)
    return "\n".join(lines)


def _oracle_appendix(state: GameState) -> str:
    names: List[str] = []
    seen = set()
    for p in state.players:
        for zone in (p.hand, p.battlefield, p.graveyard, p.exile, p.command):
            for c in zone.cards:
                nm = c.name
                if nm and not nm.startswith("[") and nm not in _BASIC_LANDS and nm not in seen:
                    seen.add(nm)
                    names.append(nm)
    entries = []
    for nm in names:
        tx = oracle_text(nm)
        if tx:
            entries.append(f"- {nm}: " + tx.replace("\n", " | "))
    if not entries:
        return ""
    return "Card reference:\n" + "\n".join(entries)


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------

_ANSWER_HINTS = {
    DecisionType.PRIORITY: 'ACTION: play <card id or name>   — or —   ACTION: pass',
    DecisionType.TARGET: 'ACTION: choose <id or name>[; <id or name>...]   (ACTION: pass cancels/declines)',
    DecisionType.DECLARE_ATTACKERS: 'ACTION: pairs <attacker id/name> -> <defender id/name>[; ...]   (ACTION: pass = no attacks)',
    DecisionType.DECLARE_BLOCKERS: 'ACTION: pairs <blocker id/name> -> <attacker id/name>[; ...]   (ACTION: pass = no blocks)',
    DecisionType.ASSIGN_DAMAGE: 'ACTION: pairs <blocker id/name> -> <amount>[; ...]',
    DecisionType.DIVIDE_SHIELD: 'ACTION: pairs <option> -> <amount>[; ...]',
    DecisionType.MANA_COMBO: 'ACTION: pairs <color> -> <amount>[; ...]',
    DecisionType.MULLIGAN: 'ACTION: yes  (keep)   — or —   ACTION: no  (mulligan)',
    DecisionType.CONFIRM: 'ACTION: yes   — or —   ACTION: no',
    DecisionType.CHOOSE_NUMBER: 'ACTION: number <n>',
    DecisionType.CHOOSE_CARD_NAME: 'ACTION: text <exact card name>   (or ACTION: choose <option> when options are listed)',
    DecisionType.PAY_MANA: 'ACTION: choose Auto   — or —   ACTION: choose <source id/name>[; ...]',
}
_DEFAULT_HINT = ('ACTION: choose <id or name>[; ...]   '
                 '(ACTION: pass declines when the choice is optional)')


def render_decision(d: Decision) -> str:
    lines = [f"DECISION ({d.type.value}) for player {d.player_id}:"]
    if d.rejection_reason:
        lines.append(f"!! YOUR PREVIOUS ANSWER WAS REJECTED (attempt {d.attempt}): "
                     f"{d.rejection_reason}")
    lines.append(d.prompt)
    if d.source_name:
        lines.append(f"Source: {d.source_name}")
    if d.min or d.max:
        lines.append(f"Select {d.min}..{d.max}" + (" (optional)" if d.optional else ""))
    if d.options:
        lines.append("Options:")
        for o in d.options:
            gid = f" [id {o.game_id}]" if o.game_id >= 0 else ""
            zone = f" ({o.zone})" if o.zone else ""
            lines.append(f"  {o.index}) {o.label}{gid}{zone}")
    else:
        lines.append("(The legal options are hidden — propose by card id or name; "
                     "illegal proposals will be rejected with an explanation.)")
    if d.extra_options:
        lines.append("Second list (defenders/attackers):")
        for o in d.extra_options:
            gid = f" [id {o.game_id}]" if o.game_id >= 0 else ""
            lines.append(f"  {o.index}) {o.label}{gid}")
    lines.append("Answer with:  " + _ANSWER_HINTS.get(d.type, _DEFAULT_HINT))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Game log + prompt
# ---------------------------------------------------------------------------

def render_log(game, last: int = 10) -> str:
    """The last few Forge game-log entries (public information)."""
    try:
        entries = [str(e) for e in game.get_java_game().getGameLog().getLogEntries(None)]
    except Exception:
        return ""
    entries = entries[:last]           # forge log is newest-first
    entries.reverse()
    if not entries:
        return ""
    return "Recent events (oldest first):\n" + "\n".join(f"  {e}" for e in entries)


GRAMMAR = """Reply with exactly ONE action on the last line, in one of these forms:
ACTION: play <card id or name>       ACTION: choose <ref>[; <ref>...]
ACTION: pairs <a> -> <b>[; <c> -> <d>...]
ACTION: number <n>                   ACTION: text <words>
ACTION: yes        ACTION: no        ACTION: pass
Refs are card/player ids (numbers) or names/text fragments. Ids are unambiguous."""


def build_prompt(game, decision: Decision, include_log: bool = True,
                 oracle: bool = True) -> str:
    """
    Build a complete, fair prompt for the deciding player: their legal view of
    the state, recent public events, the pending decision, and the answer
    grammar.

    Remote games (:class:`~python_wrapper.remote_client.RemoteForgeGame`) carry
    a server-built prompt; when present it is used verbatim, so agents work
    unchanged against local and remote games.
    """
    override = getattr(game, "prompt_override", None)
    if override is not None:
        return override
    state = game.get_state(viewpoint=decision.player_id)
    me = state.get_player(decision.player_id)
    name = me.name if me else f"player {decision.player_id}"
    parts = [
        f"You are playing Magic: The Gathering as {name} (player {decision.player_id}).",
        "",
        render_state(state, viewpoint=decision.player_id, oracle=oracle),
    ]
    if include_log:
        log = render_log(game)
        if log:
            parts += ["", log]
    parts += ["", render_decision(decision), "", GRAMMAR]
    return "\n".join(parts)
