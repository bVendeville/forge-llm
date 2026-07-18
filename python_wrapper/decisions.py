"""
Decisions - Python representation of the choices the Forge engine asks for.

When the engine reaches a decision point (priority, targeting, combat,
mulligans, ...), it hands the controlling side a :class:`Decision` describing
what is being asked and the legal options. The caller answers with a
:class:`Response` (or the convenience helpers on :class:`~python_wrapper.game_interface.ForgeGame`).
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class DecisionType(str, Enum):
    """Categories of decision the engine can ask for (all routed to Python)."""
    PRIORITY = "priority"                       # play a spell/ability or pass
    TARGET = "target"                           # choose target(s)
    DECLARE_ATTACKERS = "declare_attackers"     # combat: (attacker, defender) pairs
    DECLARE_BLOCKERS = "declare_blockers"       # combat: (blocker, attacker) pairs
    ASSIGN_DAMAGE = "assign_damage"             # combat: (blocker, amount) pairs
    ORDER = "order"                             # order a list (indices in order)
    MULLIGAN = "mulligan"                       # keep / mulligan
    CHOOSE_CARDS = "choose_cards"               # select cards (multi)
    COST_SACRIFICE = "cost_sacrifice"           # sacrifice card(s) to pay a cost
    COST_DISCARD = "cost_discard"               # discard card(s) to pay a cost
    COST_EXILE = "cost_exile"                   # exile card(s) to pay a cost
    CHOOSE_ENTITY = "choose_entity"             # choose one card/player/...
    CHOOSE_SPELL = "choose_spell"               # choose a spell/ability/effect
    CHOOSE_ABILITY = "choose_ability"           # which ability of a card to use
    CHOOSE_MODE = "choose_mode"                 # modal spells (multi)
    CHOOSE_NUMBER = "choose_number"             # a number (e.g. X)
    CHOOSE_COLOR = "choose_color"               # choose colour(s)
    CHOOSE_TYPE = "choose_type"                 # choose a type / counter / keyword
    CHOOSE_CARD_NAME = "choose_card_name"       # name a card (text or from a list)
    CHOOSE_PILE = "choose_pile"                 # pick a pile
    CHOOSE_STARTING_PLAYER = "choose_starting_player"
    SCRY = "scry"                               # keep-on-top selection (in order)
    SURVEIL = "surveil"                         # keep-on-top selection (in order)
    VOTE = "vote"                               # vote among options
    CONFIRM = "confirm"                         # yes / no
    PAY_MANA = "pay_mana"                       # manual mana: sources to tap (0 = Auto)
    DIVIDE_SHIELD = "divide_shield"             # (option, amount) pairs summing to total
    MANA_COMBO = "mana_combo"                   # (color, amount) pairs summing to total
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, value):
        return cls.UNKNOWN


@dataclass
class DecisionOption:
    """A single selectable option within a decision."""
    index: int
    label: str
    kind: str                 # pass, spell, land, ability, card, creature, planeswalker, player, ...
    game_id: int = -1         # underlying card/player id, or -1
    zone: str = ""

    def __str__(self) -> str:
        gid = f"#{self.game_id}" if self.game_id >= 0 else ""
        return f"[{self.index}] {self.label} ({self.kind}{gid})"


@dataclass
class Decision:
    """
    A decision the engine is currently waiting on.

    Selection-type decisions (priority, targeting, choose entity, mulligan,
    confirm) are answered with option indices drawn from :attr:`options`.
    Combat decisions are answered with (primary, secondary) index pairs, where
    :attr:`extra_options` holds the secondary list (defenders for attackers,
    attackers for blockers). Number decisions are answered with an int in
    ``[min, max]``.
    """
    type: DecisionType
    player_id: int
    prompt: str
    min: int
    max: int
    optional: bool
    options: List[DecisionOption] = field(default_factory=list)
    extra_options: List[DecisionOption] = field(default_factory=list)
    source_card_id: int = -1
    source_name: str = ""
    #: Non-empty when the previous answer to this same decision was invalid:
    #: the engine did NOT advance and is re-asking. The AI is never consulted;
    #: it is the orchestrator's job to decide what to do with the rejection.
    rejection_reason: str = ""
    #: How many times this decision has already been asked (0 on the first ask).
    attempt: int = 0

    # ---- Convenience views ------------------------------------------------

    @property
    def is_combat(self) -> bool:
        return self.type in (DecisionType.DECLARE_ATTACKERS, DecisionType.DECLARE_BLOCKERS)

    @property
    def is_single_select(self) -> bool:
        """True when the decision is naturally answered by picking one option."""
        return self.type in (
            DecisionType.PRIORITY, DecisionType.MULLIGAN, DecisionType.CONFIRM,
            DecisionType.CHOOSE_ENTITY, DecisionType.CHOOSE_STARTING_PLAYER,
            DecisionType.CHOOSE_SPELL, DecisionType.CHOOSE_ABILITY,
            DecisionType.CHOOSE_PILE, DecisionType.VOTE,
        ) or (self.type in (DecisionType.TARGET, DecisionType.CHOOSE_CARDS,
                            DecisionType.CHOOSE_COLOR, DecisionType.CHOOSE_TYPE,
                            DecisionType.CHOOSE_CARD_NAME) and self.max <= 1)

    def option_by_game_id(self, game_id: int) -> Optional[DecisionOption]:
        for o in self.options:
            if o.game_id == game_id:
                return o
        return None

    def __str__(self) -> str:
        lines = [f"Decision({self.type.value}) for player {self.player_id}: {self.prompt}"]
        if self.rejection_reason:
            lines.append(f"  REJECTED (attempt {self.attempt}): {self.rejection_reason}")
        lines.append(f"  choose {self.min}..{self.max}" + (" (optional)" if self.optional else ""))
        for o in self.options:
            lines.append(f"    {o}")
        if self.extra_options:
            lines.append("  targets/defenders:")
            for o in self.extra_options:
                lines.append(f"    {o}")
        return "\n".join(lines)


def _option_from_java(j) -> DecisionOption:
    return DecisionOption(
        index=int(j.getIndex()),
        label=str(j.getLabel()),
        kind=str(j.getKind()),
        game_id=int(j.getGameId()),
        zone=str(j.getZone()),
    )


def decision_from_java(j) -> Decision:
    """Convert a Java ``forge.python.DecisionRequest`` into a :class:`Decision`."""
    options = [_option_from_java(o) for o in j.getOptions()]
    extra = [_option_from_java(o) for o in j.getExtraOptions()]
    return Decision(
        type=DecisionType(str(j.getType())),
        player_id=int(j.getPlayerId()),
        prompt=str(j.getPrompt()),
        min=int(j.getMin()),
        max=int(j.getMax()),
        optional=bool(j.isOptional()),
        options=options,
        extra_options=extra,
        source_card_id=int(j.getSourceCardId()),
        source_name=str(j.getSourceName()),
        rejection_reason=str(j.getRejectionReason()),
        attempt=int(j.getAttempt()),
    )
