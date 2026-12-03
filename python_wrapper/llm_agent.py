"""
LLM Agent - a provider-agnostic reference agent that lets a language model play.

The agent builds a fair prompt (:func:`python_wrapper.render.build_prompt`),
sends it to *any* completion function ``complete(prompt) -> str`` you supply
(Claude, a local model, a script, ...), parses the model's ``ACTION:`` line and
answers the game. Invalid or unparsable replies are rejected with a reason and
the model is re-prompted with that reason included — the engine's normal
no-AI-fallback loop.

Usage::

    from python_wrapper import boot, ForgeGame, DeckBuilder, LLMAgent

    def complete(prompt: str) -> str:
        ...call your LLM here...
        return "ACTION: play Lightning Bolt"

    game = ForgeGame().create_game(d1, d2)          # add .set_action_space("unconstrained") to test rules knowledge
    winner = game.play(LLMAgent(complete))

Example with the Anthropic SDK::

    import anthropic
    client = anthropic.Anthropic()
    def complete(prompt):
        msg = client.messages.create(model="claude-sonnet-4-5", max_tokens=300,
                                     messages=[{"role": "user", "content": prompt}])
        return msg.content[0].text
"""

import dataclasses
import re
from typing import Callable, Optional, Tuple, List, Union

from .decisions import Decision, DecisionType
from .render import build_prompt

Ref = Union[int, str]

_ACTION_RE = re.compile(r"ACTION\s*:\s*(.+)", re.IGNORECASE)


#: Forgiving verb aliases → (canonical verb, rest override or None to keep).
#: Pure parsing ergonomics — the model still makes every decision; these just
#: accept the obvious human phrasings ("keep" on a mulligan, "cast X", ...).
_ALIASES = {
    "keep": ("yes", ""),
    "mulligan": ("no", ""),
    "redraw": ("no", ""),
    "cast": ("play", None),
    "activate": ("play", None),
    "select": ("choose", None),
    "pick": ("choose", None),
    "target": ("choose", None),
    "attack": ("pairs", None),
    "block": ("pairs", None),
    "skip": ("pass", ""),
    "decline": ("pass", ""),
    "none": ("pass", ""),
    "auto": ("choose", "Auto"),
}


def parse_action(reply: str) -> Optional[Tuple[str, str]]:
    """
    Extract the last ``ACTION: <verb> <rest>`` line from a model reply.

    Returns ``(verb, rest)`` lower-cased verb, or ``None`` if no ACTION line.
    Common synonyms are normalised (see ``_ALIASES``).
    """
    if not reply:
        return None
    matches = _ACTION_RE.findall(reply)
    if not matches:
        return None
    line = matches[-1].strip()
    if not line:
        return None
    parts = line.split(None, 1)
    verb = parts[0].strip().lower().rstrip(":.,")
    rest = parts[1].strip() if len(parts) > 1 else ""
    if verb in _ALIASES:
        canonical, rest_override = _ALIASES[verb]
        verb = canonical
        if rest_override is not None:
            rest = rest_override or rest
    return verb, rest


def _ref(token: str) -> Ref:
    token = token.strip().strip('"\'')
    # The prompt renders objects as "Name [id 36]"; models often echo that
    # whole label back ("Mountain [id 36]", "Mountain[id 36]"): use the id.
    m = re.search(r"\[\s*id\s*(-?\d+)\s*\]", token, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return int(token) if re.fullmatch(r"-?\d+", token) else token


def _split_refs(rest: str) -> List[Ref]:
    toks = [t for t in re.split(r"[;,]", rest) if t.strip()]
    return [_ref(t) for t in toks]


def _split_pairs(rest: str) -> Optional[List[Tuple[Ref, Ref]]]:
    pairs: List[Tuple[Ref, Ref]] = []
    for chunk in re.split(r"[;,]", rest):
        chunk = chunk.strip().strip("()")
        if not chunk:
            continue
        m = re.split(r"->|=>|:", chunk, maxsplit=1)
        if len(m) != 2:
            return None
        pairs.append((_ref(m[0]), _ref(m[1])))
    return pairs or None


#: How many stuck-guard fallbacks are tried before giving up on a decision.
_RECOVERY_TRIES = 5


class StuckDecisionError(RuntimeError):
    """Raised by the stuck-guard when even its deterministic fallback answers
    are rejected, instead of looping without end."""


class LLMAgent:
    """
    A ``game.play(...)``-compatible agent driven by a text-completion function.

    Args:
        complete: ``prompt -> reply`` function calling your model.
        include_log: include recent public game-log lines in the prompt.
        oracle: include an oracle-text card reference in the prompt.
        on_exchange: optional callback ``(prompt, reply)`` for logging.
        max_attempts: orchestrator-side stuck-guard. ``None`` (default) keeps
            re-asking the model forever, per the no-AI contract. When set
            (e.g. ``8`` — recommended for small local models), a decision that
            has been rejected that many times is resolved with a deterministic
            safe answer (pass where legal, otherwise the first listed
            option(s)) so a grammar-looping model cannot stall the game. This
            is the orchestrator deciding, never the built-in game AI.
    """

    def __init__(self, complete: Callable[[str], str], include_log: bool = True,
                 oracle: bool = True,
                 on_exchange: Optional[Callable[[str, str], None]] = None,
                 max_attempts: Optional[int] = None):
        self.complete = complete
        self.include_log = include_log
        self.oracle = oracle
        self.on_exchange = on_exchange
        self.max_attempts = max_attempts

    def __call__(self, game, decision: Decision) -> None:
        if self.max_attempts is not None and decision.attempt >= self.max_attempts:
            self._recover(game, decision)
            return
        prompt = build_prompt(game, decision, include_log=self.include_log,
                              oracle=self.oracle)
        reply = self.complete(prompt)
        if self.on_exchange:
            try:
                self.on_exchange(prompt, reply)
            except Exception:
                pass
        act = parse_action(reply or "")
        if act is None:
            game.reject("your reply contained no 'ACTION: ...' line; answer with "
                        "exactly one ACTION line as instructed")
            return
        verb, rest = act
        self._dispatch(game, decision, verb, rest)

    # -- stuck-guard recovery (deterministic, orchestrator-side) ---------

    def _recover(self, game, d: Decision) -> None:
        # The stuck-guard is the orchestrator, not the player: it reads the
        # engine's unredacted decision. In the unconstrained action space the
        # agent-facing decision has its options hidden, so falling back on it
        # left mandatory choices (e.g. discard to hand size) with nothing to
        # pick and an endless pass -> reject loop.
        if d.attempt >= self.max_attempts + _RECOVERY_TRIES:
            raise StuckDecisionError(
                f"'{d.type.value}' decision still rejected after "
                f"{d.attempt} attempts, including {_RECOVERY_TRIES} stuck-guard "
                f"fallbacks (last reason: {d.rejection_reason!r})")
        raw = getattr(game, "_decision", None) or d
        d = dataclasses.replace(d, options=raw.options,
                                extra_options=raw.extra_options,
                                min=raw.min, optional=raw.optional)
        t = d.type
        try:
            if t == DecisionType.CHOOSE_NUMBER:
                game.respond_number(d.min)
                return
            if t in (DecisionType.ASSIGN_DAMAGE, DecisionType.DIVIDE_SHIELD,
                     DecisionType.MANA_COMBO) and d.options:
                # (option, amount) pairs summing to a fixed total: all to the first
                o = d.options[0]
                game.respond_pairs_ref([(o.game_id if o.game_id >= 0 else o.label,
                                         max(d.max, d.min, 1))])
                return
            if d.options and t != DecisionType.PRIORITY and not d.is_combat:
                unconstrained = bool(getattr(game, "is_unconstrained",
                                             getattr(game, "is_blind", False)))
                if t in (DecisionType.ORDER, DecisionType.SCRY, DecisionType.SURVEIL):
                    chosen = list(d.options)
                else:
                    need = d.min if d.min > 0 else (0 if d.optional else 1)
                    if need == 0:
                        game.respond_pass()
                        return
                    chosen = list(d.options[:need])
                if unconstrained:
                    game.respond_choice(*[o.game_id if o.game_id >= 0 else o.label
                                          for o in chosen])
                else:
                    game.respond_select(*[o.index for o in chosen])
                return
            game.respond_pass()
        except Exception:
            try:
                game.respond_pass()
            except Exception:
                pass

    # -- mapping the grammar onto the game API ---------------------------

    def _dispatch(self, game, d: Decision, verb: str, rest: str) -> None:
        if verb == "pass":
            game.respond_pass()
        elif verb == "play":
            if not rest:
                game.reject("ACTION: play needs a card id or name (or use ACTION: pass)")
                return
            game.respond_play(_ref(rest))
        elif verb == "choose":
            refs = _split_refs(rest)
            if not refs:
                game.reject("ACTION: choose needs at least one id or name "
                            "(use ACTION: pass to decline)")
                return
            game.respond_choice(*refs)
        elif verb == "pairs":
            pairs = _split_pairs(rest)
            if pairs is None:
                game.reject("ACTION: pairs must look like: pairs <a> -> <b>[; <c> -> <d>]")
                return
            game.respond_pairs_ref(pairs)
        elif verb == "number":
            m = re.search(r"-?\d+", rest)
            if not m:
                game.reject("ACTION: number needs an integer")
                return
            game.respond_number(int(m.group()))
        elif verb in ("yes", "no"):
            game.respond_flag(verb == "yes")
        elif verb == "text":
            if not rest:
                game.reject("ACTION: text needs the text to answer with")
                return
            game.respond_text(rest)
        else:
            game.reject(f"unknown action verb '{verb}'; use play/choose/pairs/"
                        "number/yes/no/text/pass")
