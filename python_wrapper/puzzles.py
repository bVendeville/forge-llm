"""
Forge puzzles from Python: load a fixed board, let an agent solve it, and let
the engine referee the result.

Forge ships ~380 puzzles in ``forge-gui/res/puzzle/*.pzl`` (most of them
Possibility Storm "win this turn" puzzles). Each file has a ``[metadata]``
section (name, goal, turn limit, difficulty, description) and a ``[state]``
section (life totals, hands, battlefields, libraries, phase...). There is no
randomness: libraries are fixed (usually empty) and no cards are shuffled or
drawn at random, so a puzzle is a deterministic test of play skill.

How a puzzle game is set up (mirrors the desktop client's *Puzzle Mode: Solve*)::

    seat 0 = the solver   ("human..." keys of the .pzl)   -> Python / your LLM
    seat 1 = the opponent ("ai..." keys of the .pzl)      -> Forge AI

The board is applied right before the first turn, and Forge adds its own
*Puzzle Goal* effect to the solver's command zone: it makes the solver **win**
when the goal is met (e.g. the opponent dies) and **lose** at the cleanup step
of the last allowed turn. So "solved" simply means "the solver won the game".

Quick start::

    from python_wrapper import boot, LLMAgent
    from python_wrapper.puzzles import list_puzzles, PuzzleGame

    boot()
    pz = list_puzzles(preset="win-this-turn")[0]
    game = PuzzleGame().start_puzzle(pz)
    print(game.briefing)                          # what the solver is told
    game.play(LLMAgent(lambda p: my_llm(game.briefing + "\\n\\n" + p)))
    print(game.solved)

For batch evaluation with logging, use :mod:`python_wrapper.eval_puzzles`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

from .game_interface import ForgeGame

#: Folder of the puzzles bundled with Forge.
PUZZLE_DIR = Path(__file__).resolve().parent.parent / "forge-gui" / "res" / "puzzle"

#: Named puzzle sets accepted by :func:`list_puzzles` (``preset=``).
PRESETS = {
    # Goal "Win" with a 1-turn limit: the core "win this turn" benchmark.
    "win-this-turn": dict(goal="win", turns=1),
    # Every puzzle whose goal is "Win" (any turn limit).
    "win": dict(goal="win"),
    # Everything bundled with Forge.
    "all": dict(),
}

DIFFICULTY_ORDER = ["Common", "Uncommon", "Rare", "Mythic", "Special"]


@dataclass
class PuzzleInfo:
    """Metadata of one ``.pzl`` file (parsed in pure Python, no JVM needed)."""
    id: str                       # file name without .pzl, e.g. "PS_GRN1"
    path: str
    name: str = ""
    goal: str = ""                # Win, Survive, Destroy Specified Creatures, ...
    turns: int = 0                # "Turns:" as written in the file
    start_turn: int = 1           # turn number the puzzle starts on ("turn=" in [state])
    turn_limit: int = 0           # last allowed turn, as enforced (see effective_turn_limit)
    difficulty: str = ""          # Common / Uncommon / Rare / Mythic / Special
    description: str = ""
    url: str = ""
    targets: str = ""
    human_control: bool = False   # solver also makes the opponent's decisions
    state: Dict[str, str] = field(default_factory=dict, repr=False)

    def to_dict(self, with_state: bool = False) -> dict:
        d = asdict(self)
        if not with_state:
            d.pop("state")
        return d


def parse_pzl(path: Union[str, Path]) -> PuzzleInfo:
    """Parse a ``.pzl`` file's metadata (and keep its raw ``[state]`` lines)."""
    path = Path(path)
    info = PuzzleInfo(id=path.stem, path=str(path))
    section = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[(\w+)\]", line)
        if m:
            section = m.group(1).lower()
            continue
        if section == "metadata" and ":" in line:
            k, v = line.split(":", 1)
            k, v = k.strip().lower(), v.strip()
            if k == "name":
                info.name = v
            elif k == "goal":
                info.goal = v
            elif k == "turns":
                try:
                    info.turns = int(v)
                except ValueError:
                    pass
            elif k == "difficulty":
                info.difficulty = v
            elif k == "description":
                info.description = v.replace("\\n", "\n")
            elif k == "url":
                info.url = v
            elif k == "targets":
                info.targets = v
            elif k == "humancontrol":
                info.human_control = v.lower() == "true"
        elif section == "state" and "=" in line:
            k, v = line.split("=", 1)
            info.state[k.strip().lower()] = v.strip()
    try:
        info.start_turn = int(info.state.get("turn", "1"))
    except ValueError:
        pass
    info.turn_limit = effective_turn_limit(info.turns, info.start_turn)
    return info


def effective_turn_limit(turns: int, start_turn: int) -> int:
    """
    The last allowed turn. Forge reads ``Turns:`` as an absolute turn number,
    but a few files say ``Turns:1`` for a puzzle that starts on turn 2 or 3,
    where the limit would never fire; those mean "one turn" and get
    ``start_turn + turns - 1``. Mirrors ``PuzzleBridge.effectiveTurnLimit``.
    """
    return start_turn + turns - 1 if turns < start_turn else turns


def list_puzzles(directory: Union[str, Path, None] = None,
                 preset: Optional[str] = None,
                 goal: Optional[str] = None,
                 turns: Optional[int] = None,
                 max_turns: Optional[int] = None,
                 difficulty: Union[str, Iterable[str], None] = None,
                 ids: Optional[Iterable[str]] = None,
                 include_human_control: bool = True) -> List[PuzzleInfo]:
    """
    List puzzles, sorted by id, optionally filtered.

    Args:
        directory: folder of ``.pzl`` files (default: Forge's bundled puzzles).
        preset: a named set from :data:`PRESETS` (e.g. ``"win-this-turn"``);
            its filters are combined with the explicit ones below.
        goal: keep puzzles whose goal matches (case-insensitive), e.g. "win".
        turns: keep puzzles with exactly this turn limit.
        max_turns: keep puzzles with a turn limit <= this.
        difficulty: one difficulty or several ("Rare", ["Rare", "Mythic"]).
        ids: keep only these puzzle ids (file names without ``.pzl``).
        include_human_control: keep puzzles where the solver also decides for
            the opponent (Forge's ``HumanControl:true``).
    """
    if preset is not None:
        if preset not in PRESETS:
            raise ValueError(f"unknown preset {preset!r}; choose from {sorted(PRESETS)}")
        p = PRESETS[preset]
        goal = goal if goal is not None else p.get("goal")
        turns = turns if turns is not None else p.get("turns")
    directory = Path(directory) if directory else PUZZLE_DIR
    wanted_ids = set(ids) if ids is not None else None
    if isinstance(difficulty, str):
        difficulty = [difficulty]
    diffs = {d.lower() for d in difficulty} if difficulty else None

    out = []
    for f in sorted(directory.glob("*.pzl")):
        if wanted_ids is not None and f.stem not in wanted_ids:
            continue
        pz = parse_pzl(f)
        if goal is not None and pz.goal.lower() != goal.lower():
            continue
        if turns is not None and pz.turns != turns:
            continue
        if max_turns is not None and pz.turns > max_turns:
            continue
        if diffs is not None and pz.difficulty.lower() not in diffs:
            continue
        if not include_human_control and pz.human_control:
            continue
        out.append(pz)
    return out


def get_puzzle(puzzle_id: str, directory: Union[str, Path, None] = None) -> PuzzleInfo:
    """Load one puzzle by id (file name without ``.pzl``) or by path."""
    p = Path(puzzle_id)
    if p.suffix == ".pzl" and p.exists():
        return parse_pzl(p)
    directory = Path(directory) if directory else PUZZLE_DIR
    f = directory / f"{puzzle_id}.pzl"
    if not f.exists():
        raise FileNotFoundError(f"no puzzle {puzzle_id!r} in {directory}")
    return parse_pzl(f)


def briefing(pz: PuzzleInfo) -> str:
    """
    The puzzle statement shown to the solver, i.e. what a human sees in
    Forge's puzzle dialog: goal, turn limit and the author's description.
    The difficulty rating is deliberately left out (it would leak a hint).
    """
    goal = pz.goal or "Win"
    lines = ["PUZZLE MODE. This is a puzzle with a fixed starting position; "
             "no cards will be drawn at random.",
             f"Goal: {goal}."]
    limit = pz.turn_limit
    if limit and limit < 1000:
        n = limit - pz.start_turn + 1
        if goal.lower() == "survive":
            lines.append(f"You win if you are still alive at the start of turn {limit + 1}.")
        elif n == 1:
            lines.append(f"You must do it this turn: if the goal is not achieved by the "
                         f"cleanup step of this turn (turn {limit}), you lose.")
        else:
            lines.append(f"Turn limit: {n} turns. If the goal is not achieved by the "
                         f"cleanup step of turn {limit}, you lose.")
    if pz.description:
        lines.append("Puzzle description: " + pz.description.replace("\n", " "))
    if pz.human_control:
        lines.append("You also make all decisions for your opponent in this puzzle; "
                     "your solution must work whatever they choose.")
    return "\n".join(lines)


class PuzzleGame(ForgeGame):
    """
    A :class:`~python_wrapper.ForgeGame` started from a Forge puzzle.

    Use it exactly like a normal game (``play``, ``current_decision``,
    ``respond_*``, ``get_state(viewpoint=...)``, action space, mana mode...).
    """

    SOLVER_SEAT = 0

    def __init__(self, auto_boot: bool = True):
        super().__init__(auto_boot=auto_boot)
        self.puzzle: Optional[PuzzleInfo] = None
        self._java_puzzle = None
        self._seats = []
        self._abandoned = False

    def start_puzzle(self, puzzle: Union[PuzzleInfo, str],
                     solver: str = "python",
                     opponent: str = "ai",
                     solver_name: str = "Solver",
                     opponent_name: str = "Opponent",
                     wait: bool = True) -> "PuzzleGame":
        """
        Build and start a puzzle game.

        Args:
            puzzle: a :class:`PuzzleInfo` or a puzzle id / ``.pzl`` path.
            solver: ``"python"`` (your agent decides) or ``"ai"`` (Forge AI;
                useful as a baseline).
            opponent: ``"ai"`` (default, as in Forge) or ``"python"``.
            solver_name, opponent_name: player names (must differ).
            wait: block until the first Python decision (or the end of the
                game). With ``wait=False`` the call returns at once; use
                :meth:`wait_until_over` when no seat is Python-driven.
        """
        if isinstance(puzzle, str):
            puzzle = get_puzzle(puzzle)
        if solver not in ("python", "ai") or opponent not in ("python", "ai"):
            raise ValueError("solver/opponent must be 'python' or 'ai'")
        if solver_name == opponent_name:
            raise ValueError("solver_name and opponent_name must differ")
        from forge.python import PuzzleBridge

        self.puzzle = puzzle
        self._java_puzzle = PuzzleBridge.load(str(puzzle.path))
        self._bridge = PuzzleBridge.create(
            self._java_puzzle,
            solver_name, solver == "python",
            opponent_name, opponent == "python",
        )
        self._java_game = self._bridge.getGame()
        # keep the seats: Forge drops a player from game.getPlayers() once lost
        self._seats = list(self._java_game.getPlayers())
        self._player_names = [solver_name, opponent_name]
        self._bridge.start()
        if wait:
            self._advance()
        return self

    def wait_until_over(self, timeout: Optional[float] = None) -> bool:
        """For games with no Python seat (e.g. the Forge-AI baseline): wait
        until the engine ends the game. Returns False on timeout (the game is
        then abandoned, see :meth:`abandon`)."""
        import time
        deadline = None if timeout is None else time.time() + timeout
        while not self._bridge.isGameOver():
            if deadline is not None and time.time() > deadline:
                self.abandon()
                return False
            time.sleep(0.05)
        self._decision = None
        return True

    def abandon(self) -> None:
        """Stop a game that will not be finished (timeout, stuck agent): the
        engine is told the game is over (as a draw) so its thread winds down."""
        try:
            from forge.game import GameEndReason
            if not self._java_game.isGameOver():
                self._java_game.setGameOver(GameEndReason.Draw)
        except Exception:
            pass
        try:
            self._bridge.getChannel().markGameOver()
        except Exception:
            pass
        self._decision = None
        self._abandoned = True

    @property
    def briefing(self) -> str:
        """The puzzle statement for the solver (see :func:`briefing`)."""
        return briefing(self.puzzle) if self.puzzle else ""

    @property
    def forge_goal_description(self) -> str:
        """Forge's own goal text (as in its puzzle dialog, incl. difficulty)."""
        return str(self._java_puzzle.getGoalDescription()) if self._java_puzzle else ""

    @property
    def solver_name(self) -> str:
        return self._player_names[self.SOLVER_SEAT] if self._player_names else ""

    @property
    def solver_id(self) -> int:
        """Forge player id of the solver seat."""
        return int(self._seats[self.SOLVER_SEAT].getId())

    @property
    def solved(self) -> bool:
        """True once the game is over and the solver won."""
        return (not self._abandoned and self.is_game_over()
                and self.winner_name == self.solver_name)

    def outcome(self) -> dict:
        """Engine-side summary of how the game ended (JSON-serialisable)."""
        g = self._java_game
        out = {"game_over": self.is_game_over(), "winner": self.winner_name,
               "solved": self.solved, "turn": None, "end_reason": None,
               "solver_life": None, "opponent_life": None, "error": self.get_error()}
        if g is None:
            return out
        try:
            out["turn"] = int(g.getPhaseHandler().getTurn())
            out["solver_life"] = int(self._seats[0].getLife())
            out["opponent_life"] = int(self._seats[1].getLife())
        except Exception:
            pass
        oc = g.getOutcome()
        if oc is not None:
            try:
                out["end_reason"] = str(oc.getWinCondition())
                eff = oc.getWinSpellEffect()
                if eff is not None:
                    out["win_effect"] = str(eff)
            except Exception:
                pass
        return out
