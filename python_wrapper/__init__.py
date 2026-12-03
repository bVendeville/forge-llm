"""
Forge MTG Python Wrapper

A Python interface to the Forge Magic: The Gathering engine that lets you run a
*real*, fully-refereed game and make every decision from Python -- priority,
casting, mana, targeting, combat, mulligans -- while Forge enforces the rules,
manages the stack, triggers, state-based actions and combat.

Quick start::

    from python_wrapper import boot, ForgeGame, DeckBuilder

    boot()                                  # start JVM + load cards (~2s)
    d1 = DeckBuilder("Bears").add_card("Grizzly Bears", 24).add_basic_lands(forests=16)
    d2 = DeckBuilder("Bears").add_card("Grizzly Bears", 24).add_basic_lands(forests=16)

    game = ForgeGame().create_game(d1, d2)
    while not game.is_game_over():
        actions = game.get_legal_actions()
        game.take_action(actions[0])        # plug in your own policy / LLM here
    print("winner:", game.winner_name)
"""

from .forge_bridge import ForgeBridge, init_forge, boot
from .game_interface import ForgeGame, DeckBuilder, load_deck
from .action_space import ACTION_SPACES, normalize_action_space
from .game_state import GameState, PlayerState, CardState, ZoneState, Phase, Zone
from .decisions import Decision, DecisionOption, DecisionType
from .actions import Action
from .render import render_state, render_decision, render_log, build_prompt
from .llm_agent import LLMAgent, StuckDecisionError, parse_action
from .remote_client import RemoteForgeGame

__version__ = "0.3.0"
__all__ = [
    "boot",
    "init_forge",
    "ForgeBridge",
    "ForgeGame",
    "DeckBuilder",
    "ACTION_SPACES",
    "normalize_action_space",
    "load_deck",
    "GameState",
    "PlayerState",
    "CardState",
    "ZoneState",
    "Phase",
    "Zone",
    "Decision",
    "DecisionOption",
    "DecisionType",
    "Action",
    "render_state",
    "render_decision",
    "render_log",
    "build_prompt",
    "LLMAgent",
    "StuckDecisionError",
    "parse_action",
    "RemoteForgeGame",
]
