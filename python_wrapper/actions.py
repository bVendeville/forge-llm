"""
Actions - a player's answer to a single-select :class:`~python_wrapper.decisions.Decision`.

For the common decisions that are answered by picking one option (priority,
mulligan, confirm, choose-an-entity, single targets), :meth:`ForgeGame.get_legal_actions`
returns a list of :class:`Action`; pass one to :meth:`ForgeGame.take_action`.

For multi-select / combat / number decisions use the ``respond_*`` helpers on
:class:`~python_wrapper.game_interface.ForgeGame` instead.
"""

from dataclasses import dataclass


@dataclass
class Action:
    """One selectable option in the current decision."""
    index: int               # option index within the decision
    label: str
    kind: str                # pass, spell, land, ability, creature, player, yes, no, ...
    decision_type: str = ""  # the decision this option belongs to
    game_id: int = -1        # underlying card/player id, or -1

    @property
    def is_pass(self) -> bool:
        return self.kind == "pass" or self.index == 0 and self.decision_type == "priority"

    def __str__(self) -> str:
        return self.label

    def __repr__(self) -> str:
        gid = f", id={self.game_id}" if self.game_id >= 0 else ""
        return f"Action(#{self.index} {self.label!r} [{self.kind}]{gid})"
