"""
Remote game client - play a game hosted on another machine.

:class:`RemoteForgeGame` mirrors the answering surface of
:class:`~python_wrapper.game_interface.ForgeGame` (``respond_*``,
``current_decision``, ``play(agent)``, ``reject``), talking to
:mod:`python_wrapper.remote_server` over HTTP. Because the server ships a
fair, fully-rendered prompt with every decision (and ``build_prompt`` honours
it), an :class:`~python_wrapper.llm_agent.LLMAgent` runs **unchanged** against
local and remote games::

    from python_wrapper.remote_client import RemoteForgeGame
    from python_wrapper.llm_agent import LLMAgent

    game = RemoteForgeGame("http://gamehost:8736", token="SECRET")
    game.new_game("burn", "bears", opponent="ai")      # or action_space="unconstrained", ...
    winner = game.play(LLMAgent(my_complete_fn))

No JVM, no jpype and no Forge checkout are needed on this machine — only the
Python standard library.
"""

import json
import urllib.request
from typing import Any, Callable, List, Optional, Sequence, Tuple, Union

from .decisions import Decision, DecisionOption, DecisionType

Ref = Union[int, str]


class RemoteGameError(RuntimeError):
    pass


class RemoteForgeGame:
    """A hosted game, driven from this machine over HTTP."""

    def __init__(self, base_url: str, token: Optional[str] = None,
                 timeout: float = 120.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._decision: Optional[Decision] = None
        self._decision_seq = 0
        self._winner: Optional[str] = None
        self._over = False
        self._engine_error: Optional[str] = None
        #: server-built fair prompt for the current decision;
        #: consumed by render.build_prompt so LLMAgent works unchanged
        self.prompt_override: Optional[str] = None

    # -- transport -------------------------------------------------------

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode())
            except Exception:
                payload = {"error": str(e)}
            raise RemoteGameError(payload.get("error", str(e))) from None
        if "error" in payload and payload["error"]:
            raise RemoteGameError(payload["error"])
        return payload

    def _refresh(self, payload: dict) -> 'RemoteForgeGame':
        self._over = bool(payload.get("game_over", False))
        self._winner = payload.get("winner")
        self._engine_error = payload.get("engine_error")
        dd = payload.get("decision")
        if dd is None:
            self._decision = None
            self.prompt_override = None
        else:
            self._decision = Decision(
                type=DecisionType(dd["type"]),
                player_id=int(dd["player_id"]),
                prompt=str(dd["prompt"]),
                min=int(dd["min"]),
                max=int(dd["max"]),
                optional=bool(dd["optional"]),
                options=[DecisionOption(**o) for o in dd.get("options", [])],
                extra_options=[DecisionOption(**o) for o in dd.get("extra_options", [])],
                source_card_id=int(dd.get("source_card_id", -1)),
                source_name=str(dd.get("source_name", "")),
                rejection_reason=str(dd.get("rejection_reason", "")),
                attempt=int(dd.get("attempt", 0)),
            )
            self.prompt_override = payload.get("prompt")
        self._decision_seq += 1
        return self

    # -- lifecycle -------------------------------------------------------

    def new_game(self, deck: str, opponent_deck: str, opponent: str = "ai",
                 action_space: Optional[str] = None, mana_mode: str = "auto",
                 your_name: str = "Remote", opponent_name: str = "Opponent",
                 blind: Optional[bool] = None) -> 'RemoteForgeGame':
        """Start a game on the host. Decks: preset names or decklist text.
        ``action_space``: "constrained" (legal moves listed) or
        "unconstrained" (moves hidden, proposed by id/name). ``blind`` is the
        deprecated boolean alias."""
        from .action_space import normalize_action_space
        space = normalize_action_space(action_space, blind)
        return self._refresh(self._request("POST", "/new_game", {
            "deck": deck, "opponent_deck": opponent_deck, "opponent": opponent,
            "action_space": space,
            # also sent for servers older than the action-space rename
            "blind": space == "unconstrained",
            "mana_mode": mana_mode,
            "your_name": your_name, "opponent_name": opponent_name,
        }))

    def refresh(self) -> 'RemoteForgeGame':
        """Re-fetch the current decision (e.g. after reconnecting)."""
        return self._refresh(self._request("GET", "/decision"))

    def wait_until_ready(self, timeout: float = 600.0,
                         poll_every: float = 2.0) -> 'RemoteForgeGame':
        """
        Keep retrying :meth:`refresh` until a decision (or a finished game) is
        available. Use with the GUI seat server, where the game starts when the
        human clicks Start in the lobby — connect first, then wait here.
        """
        import time
        deadline = time.time() + timeout
        while True:
            try:
                self.refresh()
                if self._decision is not None or self._over:
                    return self
            except RemoteGameError as e:
                if "unauthorized" in str(e):
                    raise
            except OSError:
                pass  # server not up yet / connection refused
            if time.time() > deadline:
                raise RemoteGameError(
                    f"no game became available within {timeout:.0f}s — is the "
                    "host running and a match started?")
            time.sleep(poll_every)

    # -- observation -----------------------------------------------------

    @property
    def current_decision(self) -> Optional[Decision]:
        return self._decision

    def is_game_over(self) -> bool:
        return self._over

    @property
    def winner_name(self) -> Optional[str]:
        return self._winner

    def get_error(self) -> Optional[str]:
        return self._engine_error

    def get_state(self, viewpoint: Optional[int] = None) -> dict:
        """The game state as a plain dict (that player's legal view when
        ``viewpoint`` is given). Note: a dict, not a GameState object."""
        path = "/state" + (f"?viewpoint={int(viewpoint)}" if viewpoint is not None else "")
        return self._request("GET", path)

    def status(self) -> dict:
        return self._request("GET", "/status")

    # -- answering (mirrors ForgeGame) -----------------------------------

    def _answer(self, body: dict) -> 'RemoteForgeGame':
        return self._refresh(self._request("POST", "/answer", body))

    def respond_select(self, *indices: int) -> 'RemoteForgeGame':
        return self._answer({"kind": "select", "indices": list(indices)})

    def respond_pairs(self, pairs: Sequence[Sequence[int]]) -> 'RemoteForgeGame':
        return self._answer({"kind": "pairs", "pairs": [list(p) for p in pairs]})

    def respond_number(self, n: int) -> 'RemoteForgeGame':
        return self._answer({"kind": "number", "n": int(n)})

    def respond_text(self, text: str) -> 'RemoteForgeGame':
        return self._answer({"kind": "text", "text": text})

    def respond_flag(self, value: bool) -> 'RemoteForgeGame':
        return self._answer({"kind": "flag", "value": bool(value)})

    def respond_pass(self) -> 'RemoteForgeGame':
        return self._answer({"kind": "pass"})

    def respond_play(self, ref: Optional[Ref] = None) -> 'RemoteForgeGame':
        return self._answer({"kind": "play", "ref": ref})

    def respond_choice(self, *refs: Ref) -> 'RemoteForgeGame':
        return self._answer({"kind": "choice", "refs": list(refs)})

    def respond_pairs_ref(self, pairs: Sequence[Tuple[Ref, Ref]]) -> 'RemoteForgeGame':
        return self._answer({"kind": "pairs_ref", "pairs": [list(p) for p in pairs]})

    def respond_order(self, order: Sequence[int]) -> 'RemoteForgeGame':
        return self.respond_select(*order)

    def respond_assign(self, assignments: Sequence[Tuple[int, int]]) -> 'RemoteForgeGame':
        return self.respond_pairs(assignments)

    def declare_attackers(self, assignments: Sequence[Tuple[int, int]]) -> 'RemoteForgeGame':
        return self.respond_pairs(assignments)

    def declare_blockers(self, assignments: Sequence[Tuple[int, int]]) -> 'RemoteForgeGame':
        return self.respond_pairs(assignments)

    def reject(self, reason: str) -> 'RemoteForgeGame':
        """Orchestrator-side rejection (e.g. unparsable LLM reply): the same
        decision is re-presented with the reason attached."""
        return self._answer({"kind": "reject", "reason": reason})

    # -- agent loop ------------------------------------------------------

    def play(self, agent: Callable[['RemoteForgeGame', Decision], Any],
             max_decisions: int = 1_000_000) -> Optional[str]:
        """Run to completion, calling ``agent(game, decision)`` per decision —
        the same contract as :meth:`ForgeGame.play`, over the network."""
        steps = 0
        while self._decision is not None and steps < max_decisions:
            before = self._decision_seq
            agent(self, self._decision)
            if self._decision_seq == before:
                raise RuntimeError(
                    "Agent returned without answering the decision -- call a "
                    "respond_*/declare_*/reject method exactly once.")
            steps += 1
        return self.winner_name
