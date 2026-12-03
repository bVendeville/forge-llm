"""
Action-space terminology (standard RL terms), shared by every entry point.

* **constrained** action space: each decision lists the legal moves and the
  agent picks one of them. Formerly called "assisted mode".
* **unconstrained** action space: the legal moves are hidden; the agent
  proposes a move by card id or name, and an illegal proposal is rejected with
  a reason and re-asked ("propose and be corrected"). Formerly "blind mode".

The old names stay accepted everywhere as deprecated aliases (``"assisted"``,
``"blind"``, ``blind=True``, ``--blind``, ``set_blind_mode``) so existing
scripts and logs keep working. Standard library only (used by the JVM-free
remote client too).
"""

#: The two action-space settings (standard RL terminology).
#:
#: * ``"constrained"`` -- the legal moves are listed with every decision and the
#:   agent picks one of them (formerly "assisted mode").
#: * ``"unconstrained"`` -- the legal moves are hidden; the agent proposes a move
#:   by card id or name and illegal proposals are rejected with a reason
#:   (formerly "blind mode").
ACTION_SPACES = ("constrained", "unconstrained")

_ACTION_SPACE_ALIASES = {
    "constrained": "constrained", "assisted": "constrained",
    "unconstrained": "unconstrained", "blind": "unconstrained",
}


def normalize_action_space(action_space=None, blind=None) -> str:
    """
    Resolve an action-space setting to ``"constrained"`` or ``"unconstrained"``.

    ``action_space`` also accepts the deprecated names ``"assisted"`` and
    ``"blind"``; ``blind`` is the deprecated boolean flag (``True`` =
    unconstrained). Giving both with different meanings is an error.
    """
    resolved = None
    if action_space is not None and str(action_space).strip() != "":
        key = str(action_space).strip().lower()
        if key not in _ACTION_SPACE_ALIASES:
            raise ValueError(f"unknown action space {action_space!r}; "
                             f"use one of {ACTION_SPACES}")
        resolved = _ACTION_SPACE_ALIASES[key]
    if blind is not None:
        from_flag = "unconstrained" if bool(blind) else "constrained"
        if resolved is not None and resolved != from_flag:
            raise ValueError(f"conflicting settings: action_space={action_space!r} "
                             f"and deprecated blind={blind!r}")
        if resolved is None:
            resolved = from_flag
    return resolved or "constrained"
