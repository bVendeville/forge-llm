"""
Game Interface - high-level Python interface to a real, fully-refereed Forge game.

The Forge rules engine runs the whole game on a background thread and pauses at
every decision point (priority, targeting, combat, mulligans, ...). From Python
you pull the pending :class:`~python_wrapper.decisions.Decision`, inspect the
legal options (and the full game state), and answer -- the engine then resolves
the stack, triggers, state-based actions and combat on its own.

Typical use::

    from python_wrapper import boot, ForgeGame, DeckBuilder

    boot()                                  # start JVM + load cards (~2s)
    d1 = DeckBuilder("Bears").add_card("Grizzly Bears", 24).add_basic_lands(forests=16)
    d2 = DeckBuilder("Bears").add_card("Grizzly Bears", 24).add_basic_lands(forests=16)

    game = ForgeGame().create_game(d1, d2)
    while not game.is_game_over():
        d = game.current_decision
        actions = game.get_legal_actions()
        game.take_action(actions[0])        # ... or your own policy / LLM
    print("winner:", game.winner_name)
"""

import dataclasses
import re
from typing import List, Optional, Tuple, Any, Callable, Sequence, Union

from .forge_bridge import ForgeBridge
from .game_state import (
    GameState, PlayerState, CardState, ZoneState,
    ManaPool, StackItem, CombatState, Phase, Zone,
    phase_from_java,
)
from .decisions import Decision, DecisionType, decision_from_java
from .actions import Action
from .action_space import ACTION_SPACES, normalize_action_space  # noqa: F401


class DeckBuilder:
    """
    Helper for building decks out of real cards.

    Usage::

        deck = (DeckBuilder("Burn")
                .add_card("Lightning Bolt", 4)
                .add_card("Monastery Swiftspear", 4)
                .add_basic_lands(mountains=20)
                .build())
    """

    def __init__(self, name: str = "Python Deck"):
        if not ForgeBridge.is_initialized():
            ForgeBridge.start_jvm()
        self.name = name
        self._cards: List[Tuple[str, int, Optional[str]]] = []
        self._sideboard: List[Tuple[str, int, Optional[str]]] = []

    def add_card(self, name: str, count: int = 1, set_code: str = None) -> 'DeckBuilder':
        self._cards.append((name, count, set_code))
        return self

    def add_sideboard(self, name: str, count: int = 1, set_code: str = None) -> 'DeckBuilder':
        self._sideboard.append((name, count, set_code))
        return self

    def add_basic_lands(self, plains: int = 0, islands: int = 0, swamps: int = 0,
                        mountains: int = 0, forests: int = 0) -> 'DeckBuilder':
        for name, n in (("Plains", plains), ("Island", islands), ("Swamp", swamps),
                        ("Mountain", mountains), ("Forest", forests)):
            if n > 0:
                self._cards.append((name, n, None))
        return self

    def build(self):
        """Build and return a Forge ``Deck``."""
        from forge import StaticData
        from forge.deck import Deck

        if StaticData.instance() is None:
            ForgeBridge.init_forge_model()
        cards_db = StaticData.instance().getCommonCards()

        deck = Deck(self.name)
        main_pool = deck.getMain()
        for name, count, set_code in self._cards:
            card = cards_db.getCard(name, set_code) if set_code else cards_db.getCard(name)
            if card is None:
                print(f"Warning: card not found: {name}")
                continue
            main_pool.add(card, count)

        if self._sideboard:
            from forge.deck import DeckSection
            sideboard = deck.getOrCreate(DeckSection.Sideboard)
            for name, count, set_code in self._sideboard:
                card = cards_db.getCard(name, set_code) if set_code else cards_db.getCard(name)
                if card is not None:
                    sideboard.add(card, count)
        return deck

    def __repr__(self):
        total = sum(c for _, c, _ in self._cards)
        return f"DeckBuilder('{self.name}', {total} cards)"


def load_deck(path) -> Any:
    """Load a Forge ``.dck`` file (for example one of the precons shipped in
    ``forge-gui/res/quest/precons/``) as a Forge ``Deck``."""
    from java.io import File
    from forge.deck.io import DeckSerializer
    f = File(str(path))
    if not f.isFile():
        raise FileNotFoundError(str(path))
    deck = DeckSerializer.fromFile(f)
    if deck is None:
        raise ValueError(f"Forge could not read deck file {path}")
    return deck


class ForgeGame:
    """
    A real Forge game driven decision-by-decision from Python.

    See the module docstring for the high-level loop. The engine does all rules
    enforcement; this class marshals decisions and exposes the game state.
    """

    def __init__(self, auto_boot: bool = True):
        if auto_boot:
            if not ForgeBridge.is_initialized():
                ForgeBridge.start_jvm()
            if not ForgeBridge._model_initialized:
                ForgeBridge.init_forge_model()

        self._bridge = None            # forge.python.GameBridge
        self._java_game = None
        self._decision: Optional[Decision] = None
        self._decision_seq: int = 0
        #: True when the last play() returned because max_decisions ran out.
        self.decision_cap_reached: bool = False
        self._player_names: List[str] = []
        # Unconstrained action space ("propose and be corrected"): options
        # hidden, answers by ref. False = constrained (options listed).
        self._unconstrained: bool = False
        self._local_reason: str = ""
        self._local_rejects: int = 0

    # =====================================================================
    # Game setup
    # =====================================================================

    def create_game(self, deck1, deck2,
                    player1_name: str = "Player 1",
                    player2_name: str = "Player 2",
                    starting_life: int = 20,
                    python_controls: Tuple[bool, bool] = (True, True),
                    game_type: str = "Constructed",
                    seed: Optional[int] = None,
                    starting_seat: Optional[int] = None) -> 'ForgeGame':
        """
        Build and start a two-player game.

        Args:
            deck1, deck2: Forge ``Deck`` objects or :class:`DeckBuilder`.
            player1_name, player2_name: Player names.
            starting_life: Starting life for both players.
            python_controls: For each seat, whether Python drives it. A seat set
                to ``False`` is played by the built-in Forge AI -- e.g.
                ``(True, False)`` for "you vs the AI".
            game_type: Forge game type (e.g. "Constructed", "Commander").
            seed: Make the deal reproducible. Each seat's library is shuffled
                (at game start and at every later shuffle) from its own
                generator seeded by ``(seed, seat)``, and the game thread's
                shared random stream is seeded too. Same decks + same seats +
                same seed = same opening hands, whoever pilots each seat. This
                is what the duplicate evaluation design relies on: an LLM game
                and its Forge-AI replay share a deal. ``None`` = unseeded.
            starting_seat: Force who takes the first turn (0 or 1) instead of
                the coin flip and the winner's play/draw choice. ``None`` =
                normal procedure (the choice is then a decision like any other).
        """
        if isinstance(deck1, DeckBuilder):
            deck1 = deck1.build()
        if isinstance(deck2, DeckBuilder):
            deck2 = deck2.build()

        from forge.python import GameBridge

        self._bridge = GameBridge.create(
            deck1, player1_name, starting_life, bool(python_controls[0]),
            deck2, player2_name, starting_life, bool(python_controls[1]),
            game_type,
        )
        if seed is not None:
            self._bridge.setSeed(int(seed))
        if starting_seat is not None:
            self._bridge.setStartingSeat(int(starting_seat))
        self._java_game = self._bridge.getGame()
        self._player_names = [player1_name, player2_name]
        self._bridge.start()
        self._advance()
        return self

    # =====================================================================
    # Decision flow
    # =====================================================================

    @property
    def current_decision(self) -> Optional[Decision]:
        """The decision the engine is currently waiting on, or None if over.

        In the :meth:`unconstrained action space <set_action_space>` the returned decision is
        **redacted**: the legal options are hidden (except selections that are
        themselves a reveal, like scry) and hint text is stripped. Answer with
        the ref-based methods (:meth:`respond_play`, :meth:`respond_choice`,
        :meth:`respond_pairs_ref`, ...).
        """
        d = self._decision
        if d is None:
            return d
        if self._unconstrained:
            return self._redact(d)
        if self._local_rejects:
            # surface orchestrator-side rejections (bad refs, unparsable
            # replies) in the constrained action space too
            return dataclasses.replace(
                d,
                rejection_reason=self._local_reason or d.rejection_reason,
                attempt=d.attempt + self._local_rejects,
            )
        return d

    def get_legal_actions(self) -> List[Action]:
        """
        The legal options for the current decision as :class:`Action` objects.

        Best suited to single-select decisions (priority, mulligan, confirm,
        choose-entity, single targets). For combat use :meth:`declare_attackers`
        / :meth:`declare_blockers`; for numbers use :meth:`respond_number`.

        Raises in the unconstrained action space — the legal-move list is hidden there.
        """
        if self._unconstrained:
            raise RuntimeError(
                "unconstrained action space: the legal-move list is hidden. Answer with "
                "respond_play()/respond_choice()/respond_pairs_ref() using card "
                "ids or names from get_state(viewpoint=...).")
        d = self._decision
        if d is None:
            return []
        return [Action(index=o.index, label=o.label, kind=o.kind,
                       decision_type=d.type.value, game_id=o.game_id)
                for o in d.options]

    def take_action(self, action: Union[Action, int]) -> 'ForgeGame':
        """Answer a single-select decision by choosing one option (or its index)."""
        self._require_constrained("take_action")
        d = self._decision
        if d is None:
            raise RuntimeError("No pending decision (the game may be over).")
        idx = action.index if isinstance(action, Action) else int(action)
        if d.is_combat:
            raise ValueError(
                "Combat decisions need declare_attackers()/declare_blockers() "
                "or respond_pairs([...]).")
        if d.type == DecisionType.CHOOSE_NUMBER:
            return self.respond_number(idx)
        return self._submit_select([idx])

    # ---- Raw response helpers (cover every decision type) ----------------

    def respond_select(self, *indices: int) -> 'ForgeGame':
        """Answer a selection decision with the chosen option index(es)."""
        self._require_constrained("respond_select")
        return self._submit_select(indices)

    def respond_pairs(self, pairs: Sequence[Sequence[int]]) -> 'ForgeGame':
        """Answer a combat decision with (primary, secondary) index pairs."""
        self._require_constrained("respond_pairs")
        return self._submit_pairs(pairs)

    def _submit_select(self, indices: Sequence[int]) -> 'ForgeGame':
        from forge.python import DecisionResponse
        r = DecisionResponse()
        r.setIndices(self._ints(indices))
        return self._submit(r)

    def _submit_pairs(self, pairs: Sequence[Sequence[int]]) -> 'ForgeGame':
        flat: List[int] = []
        for p in pairs:
            flat.append(int(p[0]))
            flat.append(int(p[1]))
        from forge.python import DecisionResponse
        r = DecisionResponse()
        r.setPairs(self._ints(flat))
        return self._submit(r)

    def respond_number(self, n: int) -> 'ForgeGame':
        """Answer a number decision."""
        from forge.python import DecisionResponse
        r = DecisionResponse()
        r.setNumber(int(n))
        return self._submit(r)

    def respond_flag(self, value: bool) -> 'ForgeGame':
        """Answer a yes/no decision (works in the unconstrained action space too — mulligans and
        confirms are translated to the matching Yes/No option)."""
        d = self._decision
        if d is not None and d.options:
            kinds = {o.kind for o in d.options}
            if kinds == {"yes", "no"}:
                want = "yes" if value else "no"
                idx = next(o.index for o in d.options if o.kind == want)
                return self._submit_select([idx])
        from forge.python import DecisionResponse
        r = DecisionResponse()
        r.setFlag(bool(value))
        return self._submit(r)

    def respond_text(self, text: str) -> 'ForgeGame':
        """Answer a free-text decision (e.g. naming a card)."""
        from forge.python import DecisionResponse
        r = DecisionResponse()
        r.setText("" if text is None else str(text))
        return self._submit(r)

    def respond_order(self, order: Sequence[int]) -> 'ForgeGame':
        """Answer an ORDER / SCRY / SURVEIL decision with option indices in the
        desired order (for scry/surveil: the cards to keep on top, top-first)."""
        return self.respond_select(*order)

    def respond_assign(self, assignments: Sequence[Tuple[int, int]]) -> 'ForgeGame':
        """Answer an ASSIGN_DAMAGE decision with (option_index, amount) pairs."""
        return self.respond_pairs(assignments)

    def respond_pass(self) -> 'ForgeGame':
        """Pass priority / decline the current (optional) decision."""
        from forge.python import DecisionResponse
        return self._submit(DecisionResponse())

    def set_mana_mode(self, mode: str) -> 'ForgeGame':
        """
        Choose how mana is paid, mirroring the client's auto/manual toggle.

        - ``"auto"`` (default): the engine taps sources automatically.
        - ``"ask"``: each payment first surfaces a ``pay_mana`` decision listing
          the untapped sources (option 0 = Auto). Chosen sources are tapped into
          the pool; any remaining cost is auto-completed, exactly like
          pre-tapping lands in the real game.
        """
        if mode not in ("auto", "ask"):
            raise ValueError("mana mode must be 'auto' or 'ask'")
        if self._bridge is not None:
            self._bridge.setManaAsk(mode == "ask")
        return self

    def set_auto_pass_when_no_plays(self, value: bool) -> 'ForgeGame':
        """
        Control whether priority is auto-passed when a player's only legal action
        is to pass. Default ``True`` (you are only asked *meaningful* priority
        questions). Set ``False`` to receive a ``priority`` decision on **every**
        priority -- useful to observe the stack as spells resolve. Applies to all
        Python-driven seats and takes effect for subsequent decisions.
        """
        if self._bridge is not None:
            self._bridge.setAutoPassWhenNoPlays(bool(value))
        return self

    # ---- Combat convenience ----------------------------------------------

    def declare_attackers(self, assignments: Sequence[Tuple[int, int]]) -> 'ForgeGame':
        """Declare attackers as (attacker_option_index, defender_option_index) pairs."""
        return self.respond_pairs(assignments)

    def declare_blockers(self, assignments: Sequence[Tuple[int, int]]) -> 'ForgeGame':
        """Declare blockers as (blocker_option_index, attacker_option_index) pairs."""
        return self.respond_pairs(assignments)

    # =====================================================================
    # Action space: constrained (moves listed) / unconstrained (proposed)
    # =====================================================================

    #: Decision types whose option list is itself information the player is
    #: entitled to see — scry/surveil reveals, and ordering/dividing decisions
    #: whose items ARE the subject of the question (you cannot order a list you
    #: cannot see). These stay visible even in the unconstrained action space;
    #: what it hides is *legal-move* knowledge (what is castable/targetable/
    #: attackable).
    _REVEAL_TYPES = (DecisionType.SCRY, DecisionType.SURVEIL,
                     DecisionType.ORDER, DecisionType.DIVIDE_SHIELD)
    _REVEAL_ZONES = ("Library", "Sideboard", "PlanarDeck", "AttractionDeck", "ContraptionDeck")

    def set_action_space(self, action_space: str = "constrained") -> 'ForgeGame':
        """
        Choose the agent's **action space** (standard RL terminology).

        * ``"constrained"`` (default): every decision lists the legal moves and
          the agent picks one (by index, id or name).
        * ``"unconstrained"``: for testing an agent's own rules knowledge.
          ``current_decision`` is redacted — the legal options are hidden
          (``get_legal_actions`` raises) — and the agent *proposes* moves by
          card id or name via :meth:`respond_play`, :meth:`respond_choice` and
          :meth:`respond_pairs_ref`. Illegal or unrecognised proposals are
          **blocked and explained** (``rejection_reason`` / ``attempt`` on the
          re-surfaced decision) and never auto-resolved; nothing is delegated
          to the AI. Selections that are themselves a reveal (scry/surveil,
          searching the library) keep their options visible — a real player
          sees those cards.

        The deprecated names ``"assisted"`` / ``"blind"`` are accepted.
        """
        self._unconstrained = normalize_action_space(action_space) == "unconstrained"
        return self

    @property
    def action_space(self) -> str:
        """``"constrained"`` or ``"unconstrained"``."""
        return "unconstrained" if self._unconstrained else "constrained"

    @property
    def is_unconstrained(self) -> bool:
        return self._unconstrained

    # -- deprecated aliases (kept so older scripts keep working) ------------

    def set_blind_mode(self, enabled: bool = True) -> 'ForgeGame':
        """Deprecated: use ``set_action_space("unconstrained")`` (True) or
        ``set_action_space("constrained")`` (False)."""
        return self.set_action_space("unconstrained" if enabled else "constrained")

    @property
    def is_blind(self) -> bool:
        """Deprecated: use :attr:`is_unconstrained`."""
        return self._unconstrained

    def _require_constrained(self, method: str) -> None:
        if self._unconstrained:
            raise RuntimeError(
                f"unconstrained action space: {method}() uses hidden option indices. Answer by "
                "card id or name via respond_play()/respond_choice()/"
                "respond_pairs_ref() instead.")

    def _redact(self, d: Decision) -> Decision:
        """A copy of the decision with the legal options hidden."""
        keep = d.type in self._REVEAL_TYPES or any(
            o.zone in self._REVEAL_ZONES for o in d.options)
        prompt = re.sub(r"\s*\(0\.\.\d+ affordable\)", "", d.prompt)
        return dataclasses.replace(
            d,
            options=d.options if keep else [],
            extra_options=d.extra_options if keep else [],
            prompt=prompt,
            rejection_reason=self._local_reason or d.rejection_reason,
            attempt=d.attempt + self._local_rejects,
        )

    def _reject_locally(self, reason: str) -> 'ForgeGame':
        """Reject a proposal without consulting the engine: the same decision is
        re-presented with the reason attached (mirrors the Java-side loop)."""
        self._local_reason = reason
        self._local_rejects += 1
        self._decision_seq += 1  # counts as one answered presentation for play()
        return self

    def reject(self, reason: str) -> 'ForgeGame':
        """
        Orchestrator-side rejection: re-present the current decision with
        ``reason`` attached (``rejection_reason``/``attempt``), without touching
        the engine. Use when the layer above (e.g. an LLM reply parser) could
        not turn the model's output into an answer.
        """
        return self._reject_locally(reason)

    def _match_refs(self, refs: Sequence[Union[int, str]], options: List,
                    what: str, used: Optional[set] = None):
        """
        Map references (card/player ids or names) onto option indices.

        Returns ``(indices, None)`` on success or ``(None, reason)``.
        Multiple identical options (e.g. two copies of the same card) are
        consumed one per mention; refs matching several *different* options are
        ambiguous and rejected.
        """
        idxs: List[int] = []
        used = used if used is not None else set()
        for ref in refs:
            if isinstance(ref, bool):
                return None, f"invalid reference {ref!r}: use a card/player id or a name"
            if isinstance(ref, int):
                matches = [o for o in options if o.game_id == ref]
                if (not matches and not self._unconstrained and options
                        and all(o.game_id < 0 for o in options)):
                    # options without ids (colours, modes, piles...): a number
                    # can only mean the listed option number
                    matches = [o for o in options if o.index == ref]
                if not matches:
                    return None, (f"no {what} with id {ref} is available for this "
                                  "decision")
            else:
                s = str(ref).strip().lower()
                if not s:
                    return None, "empty reference"
                exact = [o for o in options if o.label.lower() == s]
                matches = exact or [o for o in options if s in o.label.lower()]
                if not matches:
                    return None, (f"'{ref}' does not match any available {what} "
                                  "for this decision")
            if len({m.label for m in matches}) > 1:
                return None, (f"'{ref}' is ambiguous here ({len(matches)} different "
                              f"{what}s match); use the card id or a more specific text")
            chosen = next((m for m in matches if m.index not in used), None)
            if chosen is None:
                return None, (f"'{ref}' only matches {what}s already used in this "
                              "answer")
            used.add(chosen.index)
            idxs.append(chosen.index)
        return idxs, None

    def respond_play(self, ref: Union[int, str, None] = None) -> 'ForgeGame':
        """
        Answer a ``priority`` decision by *proposing* a play: a card id or a
        name/text fragment ("Lightning Bolt", "Play land: Mountain", an ability
        text, ...). ``None`` or ``"pass"`` passes priority. Unknown, ambiguous
        or currently-illegal proposals are rejected with a reason and re-asked.
        Works in both action spaces (constrained and unconstrained).
        """
        d = self._decision
        if d is None:
            raise RuntimeError("No pending decision (the game may be over).")
        if d.type != DecisionType.PRIORITY:
            return self._reject_locally(
                f"respond_play() answers priority decisions, but the engine is "
                f"asking a '{d.type.value}' decision: {d.prompt}")
        if ref is None or (isinstance(ref, str) and ref.strip().lower() == "pass"):
            return self.respond_pass()
        playable = [o for o in d.options if o.index != 0]  # exclude "Pass"
        idxs, err = self._match_refs([ref], playable, "play")
        if err:
            return self._reject_locally(
                err + " — it may not exist, not be playable from its zone right "
                      "now, or not be affordable")
        return self._submit_select(idxs)

    def respond_choice(self, *refs: Union[int, str]) -> 'ForgeGame':
        """
        Answer any selection decision (targets, choose-cards, modes, colours,
        costs, scry order, ...) by card/player ids or names instead of option
        indices. An empty call passes/declines. For ordered decisions the refs
        are applied in the given order. Works in both action spaces.
        """
        d = self._decision
        if d is None:
            raise RuntimeError("No pending decision (the game may be over).")
        if not d.options:
            return self._reject_locally(
                f"this '{d.type.value}' decision has no selectable options; "
                "answer with respond_number()/respond_text()/respond_flag()/"
                "respond_pass()")
        if not refs:
            return self.respond_pass()
        idxs, err = self._match_refs(list(refs), d.options, "option")
        if err:
            return self._reject_locally(err)
        return self._submit_select(idxs)

    def respond_pairs_ref(self, pairs: Sequence[Tuple[Union[int, str], Union[int, str]]]) -> 'ForgeGame':
        """
        Answer a paired decision by reference. For combat
        (``declare_attackers`` / ``declare_blockers``) each pair is
        ``(your creature, its defender/attacker)`` as ids or names. For
        ``assign_damage`` / ``divide_shield`` / ``mana_combo`` each pair is
        ``(option ref, amount)``. Works in both action spaces.
        """
        d = self._decision
        if d is None:
            raise RuntimeError("No pending decision (the game may be over).")
        if not pairs:
            return self.respond_pass()
        combat = d.type in (DecisionType.DECLARE_ATTACKERS, DecisionType.DECLARE_BLOCKERS)
        mapped: List[Tuple[int, int]] = []
        used_left: set = set()
        for left, right in pairs:
            li, err = self._match_refs([left], d.options, "creature", used_left)
            if err:
                return self._reject_locally(err)
            if combat:
                ri, err = self._match_refs([right], d.extra_options,
                                           "defender" if d.type == DecisionType.DECLARE_ATTACKERS else "attacker")
                if err:
                    return self._reject_locally(err)
                mapped.append((li[0], ri[0]))
            else:
                try:
                    mapped.append((li[0], int(right)))
                except (TypeError, ValueError):
                    return self._reject_locally(
                        f"the second element of each pair must be an amount "
                        f"(got {right!r})")
        return self._submit_pairs(mapped)

    # ---- Agent loop ------------------------------------------------------

    def play(self, agent: Callable[['ForgeGame', Decision], Any],
             max_decisions: int = 1_000_000) -> Optional[str]:
        """
        Run the game to completion, calling ``agent(game, decision)`` at each
        decision. The agent must answer exactly once per call via a
        ``respond_*`` / ``take_action`` / ``declare_*`` method.

        If an answer is invalid, the engine does NOT advance and the built-in
        AI is NOT consulted: the same decision comes back on the next call with
        ``decision.rejection_reason`` set and ``decision.attempt`` incremented.
        It is the agent/orchestrator's job to react (fix the answer, log,
        escalate, abandon).

        Returns the winner's name, or None for a draw *or* when
        ``max_decisions`` ran out first; :attr:`decision_cap_reached` tells
        the two apart.
        """
        steps = 0
        while self._decision is not None and steps < max_decisions:
            before = self._decision_seq
            # current_decision applies the unconstrained-space redaction (and carries local
            # rejection reasons/attempts); never hand the agent the raw one.
            agent(self, self.current_decision)
            if self._decision_seq == before:
                raise RuntimeError(
                    "Agent returned without answering the decision -- call a "
                    "respond_*/take_action/declare_* method exactly once.")
            steps += 1
        # A cap reached with the game still running is not a draw: flag it so
        # callers can tell the two apart (winner_name is None in both cases).
        self.decision_cap_reached = self._decision is not None
        return self.winner_name

    # ---- internals -------------------------------------------------------

    @staticmethod
    def _ints(seq):
        from jpype import JArray, JInt
        return JArray(JInt)([int(x) for x in seq])

    def _submit(self, java_response) -> 'ForgeGame':
        self._bridge.submit(java_response)
        self._advance()
        return self

    def _advance(self) -> None:
        req = self._bridge.awaitDecision()
        self._decision = decision_from_java(req) if req is not None else None
        self._decision_seq += 1
        # a fresh engine ask supersedes any local (ref-matching) rejection state
        self._local_reason = ""
        self._local_rejects = 0

    # =====================================================================
    # Status
    # =====================================================================

    def is_game_over(self) -> bool:
        if self._bridge is None:
            return True
        return bool(self._bridge.isGameOver()) or self._decision is None

    @property
    def winner_name(self) -> Optional[str]:
        """Name of the winning player, or None if not over / a draw."""
        if self._java_game is None:
            return None
        oc = self._java_game.getOutcome()
        if oc is None:
            return None
        w = oc.getWinningLobbyPlayer()
        return str(w.getName()) if w is not None else None

    def get_winner(self) -> Optional[int]:
        """Forge player id of the winner, or None."""
        name = self.winner_name
        if name is None:
            return None
        for p in self._java_game.getPlayers():
            if str(p.getName()) == name:
                return int(p.getId())
        return None

    def get_error(self) -> Optional[str]:
        """A description of any exception that ended the game thread, or None."""
        if self._bridge is None:
            return None
        err = self._bridge.getError()
        return str(err) if err is not None else None

    def get_java_game(self):
        """The underlying Forge ``Game`` (advanced use; only read while paused)."""
        return self._java_game

    # =====================================================================
    # State snapshot
    # =====================================================================

    def get_state(self, viewpoint: Optional[int] = None) -> GameState:
        """
        Snapshot the game state as plain Python dataclasses.

        Args:
            viewpoint: ``None`` (default) is the omniscient view — both hands
                visible; useful for debugging, logging and replays. Passing a
                player id returns **that player's legal view**: the opponent's
                hand, every library, and face-down cards are hidden exactly per
                the engine's visibility rules (revealed hands, "exile face
                down", your own morphs, ... all respected). Hidden cards carry
                ``id=-1`` and the name ``"[Hidden]"`` so no information leaks.

        For a fair agent, always use ``get_state(viewpoint=decision.player_id)``.
        """
        if self._java_game is None:
            raise RuntimeError("No game created.")
        game = self._java_game
        ph = game.getPhaseHandler()

        java_phase = ph.getPhase()
        phase = phase_from_java(java_phase) if java_phase else Phase.MAIN1

        active_player = ph.getPlayerTurn()
        active_player_id = active_player.getId() if active_player else 0
        priority_player = ph.getPriorityPlayer()
        priority_player_id = priority_player.getId() if priority_player else None

        viewer = None
        if viewpoint is not None:
            for p in game.getPlayers():
                if int(p.getId()) == int(viewpoint):
                    viewer = p.getView()
                    break
            if viewer is None:
                raise ValueError(f"No player with id {viewpoint} in this game.")

        players = [self._convert_player(p, viewer) for p in game.getPlayers()]
        stack = self._convert_stack(game.getStack())
        combat = self._convert_combat(game.getCombat())

        is_over = bool(game.isGameOver())
        winner_id = self.get_winner() if is_over else None

        return GameState(
            game_id=game.getId(),
            turn=ph.getTurn(),
            phase=phase,
            active_player_id=active_player_id,
            priority_player_id=priority_player_id,
            players=players,
            stack=stack,
            combat=combat,
            is_game_over=is_over,
            winner_id=winner_id,
        )

    def _convert_player(self, jp, viewer=None) -> PlayerState:
        from forge.game.zone import ZoneType

        mana_pool = ManaPool()
        jpool = jp.getManaPool()
        if jpool:
            try:
                mana_pool.white = jpool.getAmountOfColor(0)
                mana_pool.blue = jpool.getAmountOfColor(1)
                mana_pool.black = jpool.getAmountOfColor(2)
                mana_pool.red = jpool.getAmountOfColor(3)
                mana_pool.green = jpool.getAmountOfColor(4)
                mana_pool.colorless = jpool.getAmountOfColor(6)
            except Exception:
                pass

        hand = self._convert_zone(jp.getZone(ZoneType.Hand), Zone.HAND, viewer=viewer)
        library = self._convert_zone(jp.getZone(ZoneType.Library), Zone.LIBRARY,
                                     hide_cards=True, viewer=viewer)
        battlefield = self._convert_zone(jp.getZone(ZoneType.Battlefield), Zone.BATTLEFIELD,
                                         viewer=viewer)
        graveyard = self._convert_zone(jp.getZone(ZoneType.Graveyard), Zone.GRAVEYARD,
                                       viewer=viewer)
        exile = self._convert_zone(jp.getZone(ZoneType.Exile), Zone.EXILE, viewer=viewer)
        command = ZoneState(Zone.COMMAND)
        try:
            cmd = jp.getZone(ZoneType.Command)
            if cmd:
                command = self._convert_zone(cmd, Zone.COMMAND, viewer=viewer)
        except Exception:
            pass

        active = jp.equals(self._java_game.getPhaseHandler().getPlayerTurn())
        return PlayerState(
            id=jp.getId(),
            name=str(jp.getName()),
            life=jp.getLife(),
            poison_counters=jp.getPoisonCounters(),
            is_active=active,
            has_lost=jp.hasLost(),
            has_won=jp.hasWon() if hasattr(jp, 'hasWon') else False,
            mana_pool=mana_pool,
            hand=hand,
            library=library,
            battlefield=battlefield,
            graveyard=graveyard,
            exile=exile,
            command=command,
            lands_played_this_turn=jp.getLandsPlayedThisTurn(),
            max_hand_size=jp.getMaxHandSize(),
        )

    def _convert_zone(self, jzone, zone_type: Zone, hide_cards: bool = False,
                      viewer=None) -> ZoneState:
        cards = []
        if jzone:
            for jc in jzone.getCards():
                if viewer is not None:
                    cards.append(self._convert_card_for_viewer(jc, zone_type, viewer))
                elif hide_cards:
                    # omniscient view keeps libraries hidden (back-compat)
                    cards.append(CardState(
                        id=jc.getId(), name="[Hidden]", zone=zone_type,
                        owner_id=jc.getOwner().getId(),
                        controller_id=jc.getController().getId(),
                        is_face_down=True,
                    ))
                else:
                    cards.append(self._convert_card(jc, zone_type))
        return ZoneState(zone_type=zone_type, cards=cards, size=len(cards))

    def _convert_card_for_viewer(self, jc, zone_type: Zone, viewer) -> CardState:
        """Convert a card as seen by ``viewer`` (a Forge ``PlayerView``), using
        the engine's own visibility rules. Cards the viewer may not see leak
        nothing (``id=-1``, name ``"[Hidden]"``)."""
        cv = jc.getView()
        try:
            visible = bool(cv.canBeShownTo(viewer))
        except Exception:
            visible = False
        if not visible:
            return CardState(
                id=-1, name="[Hidden]", zone=zone_type,
                owner_id=jc.getOwner().getId(),
                controller_id=jc.getController().getId(),
                is_face_down=True,
            )
        cs = self._convert_card(jc, zone_type)
        if cs.is_face_down:
            # Visible as an object (e.g. a morph on the battlefield) but the
            # true face is only shown when the engine allows it.
            may_see_face = False
            try:
                may_see_face = bool(cv.canFaceDownBeShownTo(viewer))
            except Exception:
                pass
            if may_see_face:
                try:
                    alt = jc.getAlternateState()
                    alt_name = str(alt.getName()) if alt is not None else ""
                    if alt_name:
                        cs.name = alt_name
                except Exception:
                    pass
            if not cs.name:
                cs.name = "[Face down]"
        return cs

    def _convert_card(self, jc, zone: Zone) -> CardState:
        power = toughness = loyalty = None
        if jc.isCreature():
            power = jc.getNetPower()
            toughness = jc.getNetToughness()
        if jc.isPlaneswalker():
            try:
                loyalty = jc.getCurrentLoyalty()
            except Exception:
                pass

        counters = {}
        try:
            cmap = jc.getCounters()
            if cmap:
                for ct in cmap.keySet():
                    n = cmap.get(ct)
                    if n > 0:
                        counters[str(ct.getName())] = int(n)
        except Exception:
            pass

        types, subtypes, supertypes = [], [], []
        try:
            jtype = jc.getType()
            for t in jtype.getCoreTypes():
                types.append(str(t))
            for st in jtype.getSubtypes():
                subtypes.append(str(st))
            for su in jtype.getSupertypes():
                supertypes.append(str(su))
        except Exception:
            pass

        colors = []
        try:
            cc = jc.getColor()
            if cc:
                for has, code in ((cc.hasWhite, 'W'), (cc.hasBlue, 'U'), (cc.hasBlack, 'B'),
                                  (cc.hasRed, 'R'), (cc.hasGreen, 'G')):
                    if has():
                        colors.append(code)
        except Exception:
            pass

        mana_cost = ""
        try:
            mc = jc.getManaCost()
            if mc:
                mana_cost = str(mc.toString())
        except Exception:
            pass

        attached_to_id = None
        attached_cards = []
        try:
            at = jc.getAttachedTo()
            if at:
                attached_to_id = at.getId()
            for a in jc.getAttachedCards():
                attached_cards.append(a.getId())
        except Exception:
            pass

        damage = jc.getDamage() if jc.isCreature() else 0
        return CardState(
            id=jc.getId(), name=str(jc.getName()), zone=zone,
            owner_id=jc.getOwner().getId(), controller_id=jc.getController().getId(),
            is_tapped=jc.isTapped(), is_face_down=jc.isFaceDown(),
            power=power, toughness=toughness, loyalty=loyalty, counters=counters,
            attached_to_id=attached_to_id, attached_cards=attached_cards,
            types=types, subtypes=subtypes, supertypes=supertypes, colors=colors,
            mana_cost=mana_cost, damage=damage,
        )

    def _convert_stack(self, jstack) -> List[StackItem]:
        # MagicStack is Iterable<SpellAbilityStackInstance> (no index access).
        items = []
        if jstack is None:
            return items
        idx = 0
        for inst in jstack:
            try:
                sa = inst.getSpellAbility()
                host = None
                try:
                    host = inst.getSourceCard()
                except Exception:
                    host = sa.getHostCard() if sa else None
                card_id = host.getId() if host is not None else None
                try:
                    name = str(inst.getStackDescription())
                except Exception:
                    name = str(sa.getDescription()) if sa else "Unknown"
                controller_id = inst.getActivatingPlayer().getId()
                targets = []
                try:
                    tc = sa.getTargets() if sa else None
                    if tc is not None:
                        for t in tc:
                            if hasattr(t, 'getId'):
                                targets.append(int(t.getId()))
                except Exception:
                    pass
                items.append(StackItem(
                    id=idx, card_id=card_id, ability_name=name,
                    controller_id=controller_id, targets=targets,
                ))
            except Exception:
                pass
            idx += 1
        return items

    def _convert_combat(self, jcombat) -> CombatState:
        combat = CombatState()
        if jcombat is None:
            return combat
        try:
            combat.is_combat_phase = True
            attacker = jcombat.getAttackingPlayer()
            if attacker:
                combat.attacking_player_id = attacker.getId()
            defenders = jcombat.getDefenders()
            if defenders and len(list(defenders)) > 0:
                d0 = list(defenders)[0]
                if hasattr(d0, 'getId'):
                    combat.defending_player_id = d0.getId()
            for atk in jcombat.getAttackers():
                combat.attackers.append(atk.getId())
                blockers = jcombat.getBlockers(atk)
                if blockers:
                    combat.blockers[atk.getId()] = [b.getId() for b in blockers]
        except Exception:
            pass
        return combat
