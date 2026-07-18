"""
Game State - Python representation of MTG game state.

This module provides Python dataclasses that represent the game state
in a serializable, Python-friendly format.
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
from enum import Enum, auto


class Phase(Enum):
    """MTG game phases."""
    UNTAP = auto()
    UPKEEP = auto()
    DRAW = auto()
    MAIN1 = auto()
    COMBAT_BEGIN = auto()
    COMBAT_ATTACKERS = auto()
    COMBAT_BLOCKERS = auto()
    COMBAT_FIRST_STRIKE = auto()
    COMBAT_DAMAGE = auto()
    COMBAT_END = auto()
    MAIN2 = auto()
    END_OF_TURN = auto()
    CLEANUP = auto()


class Zone(Enum):
    """MTG zones."""
    HAND = auto()
    LIBRARY = auto()
    BATTLEFIELD = auto()
    GRAVEYARD = auto()
    EXILE = auto()
    STACK = auto()
    COMMAND = auto()


@dataclass
class CardState:
    """Represents the state of a single card."""
    id: int
    name: str
    zone: Zone
    owner_id: int
    controller_id: int
    is_tapped: bool = False
    is_face_down: bool = False
    power: Optional[int] = None
    toughness: Optional[int] = None
    loyalty: Optional[int] = None
    counters: Dict[str, int] = field(default_factory=dict)
    attached_to_id: Optional[int] = None
    attached_cards: List[int] = field(default_factory=list)
    types: List[str] = field(default_factory=list)
    subtypes: List[str] = field(default_factory=list)
    supertypes: List[str] = field(default_factory=list)
    colors: List[str] = field(default_factory=list)
    mana_cost: str = ""
    abilities: List[str] = field(default_factory=list)
    damage: int = 0

    def is_creature(self) -> bool:
        return "Creature" in self.types

    def is_land(self) -> bool:
        return "Land" in self.types

    def is_instant(self) -> bool:
        return "Instant" in self.types

    def is_sorcery(self) -> bool:
        return "Sorcery" in self.types

    def is_enchantment(self) -> bool:
        return "Enchantment" in self.types

    def is_artifact(self) -> bool:
        return "Artifact" in self.types

    def is_planeswalker(self) -> bool:
        return "Planeswalker" in self.types


@dataclass
class ZoneState:
    """Represents the state of a zone."""
    zone_type: Zone
    cards: List[CardState] = field(default_factory=list)
    size: int = 0

    def __post_init__(self):
        self.size = len(self.cards)


@dataclass
class ManaPool:
    """Represents a player's mana pool."""
    white: int = 0
    blue: int = 0
    black: int = 0
    red: int = 0
    green: int = 0
    colorless: int = 0

    def total(self) -> int:
        return self.white + self.blue + self.black + self.red + self.green + self.colorless

    def is_empty(self) -> bool:
        return self.total() == 0


@dataclass
class PlayerState:
    """Represents the state of a player."""
    id: int
    name: str
    life: int
    poison_counters: int = 0
    is_active: bool = False
    has_priority: bool = False
    has_lost: bool = False
    has_won: bool = False
    mana_pool: ManaPool = field(default_factory=ManaPool)
    hand: ZoneState = field(default_factory=lambda: ZoneState(Zone.HAND))
    library: ZoneState = field(default_factory=lambda: ZoneState(Zone.LIBRARY))
    battlefield: ZoneState = field(default_factory=lambda: ZoneState(Zone.BATTLEFIELD))
    graveyard: ZoneState = field(default_factory=lambda: ZoneState(Zone.GRAVEYARD))
    exile: ZoneState = field(default_factory=lambda: ZoneState(Zone.EXILE))
    command: ZoneState = field(default_factory=lambda: ZoneState(Zone.COMMAND))
    lands_played_this_turn: int = 0
    max_hand_size: int = 7

    def get_zone(self, zone: Zone) -> ZoneState:
        """Get zone state by zone type."""
        zone_map = {
            Zone.HAND: self.hand,
            Zone.LIBRARY: self.library,
            Zone.BATTLEFIELD: self.battlefield,
            Zone.GRAVEYARD: self.graveyard,
            Zone.EXILE: self.exile,
            Zone.COMMAND: self.command,
        }
        return zone_map.get(zone, ZoneState(zone))


@dataclass
class StackItem:
    """Represents an item on the stack."""
    id: int
    card_id: Optional[int]
    ability_name: str
    controller_id: int
    targets: List[int] = field(default_factory=list)


@dataclass
class CombatState:
    """Represents the current combat state."""
    is_combat_phase: bool = False
    attacking_player_id: Optional[int] = None
    defending_player_id: Optional[int] = None
    attackers: List[int] = field(default_factory=list)  # Card IDs
    blockers: Dict[int, List[int]] = field(default_factory=dict)  # attacker_id -> [blocker_ids]


@dataclass
class GameState:
    """
    Complete game state representation.

    This is the main class for representing the entire game state
    in a Python-friendly format suitable for RL or analysis.
    """
    game_id: int
    turn: int
    phase: Phase
    active_player_id: int
    priority_player_id: Optional[int]
    players: List[PlayerState]
    stack: List[StackItem] = field(default_factory=list)
    combat: CombatState = field(default_factory=CombatState)
    is_game_over: bool = False
    winner_id: Optional[int] = None

    def get_player(self, player_id: int) -> Optional[PlayerState]:
        """Get player state by ID."""
        for player in self.players:
            if player.id == player_id:
                return player
        return None

    def get_active_player(self) -> Optional[PlayerState]:
        """Get the active (turn) player."""
        return self.get_player(self.active_player_id)

    def get_priority_player(self) -> Optional[PlayerState]:
        """Get the player with priority."""
        if self.priority_player_id is not None:
            return self.get_player(self.priority_player_id)
        return None

    def get_all_cards(self) -> List[CardState]:
        """Get all cards in the game."""
        cards = []
        for player in self.players:
            for zone in [player.hand, player.library, player.battlefield,
                        player.graveyard, player.exile, player.command]:
                cards.extend(zone.cards)
        cards.extend([item.card_id for item in self.stack if item.card_id])
        return cards

    def get_battlefield(self) -> List[CardState]:
        """Get all cards on the battlefield."""
        cards = []
        for player in self.players:
            cards.extend(player.battlefield.cards)
        return cards

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        import dataclasses
        return dataclasses.asdict(self)


def phase_from_java(java_phase) -> Phase:
    """Convert Java PhaseType to Python Phase enum."""
    phase_name = str(java_phase.name())
    phase_map = {
        'UNTAP': Phase.UNTAP,
        'UPKEEP': Phase.UPKEEP,
        'DRAW': Phase.DRAW,
        'MAIN1': Phase.MAIN1,
        'COMBAT_BEGIN': Phase.COMBAT_BEGIN,
        'COMBAT_DECLARE_ATTACKERS': Phase.COMBAT_ATTACKERS,
        'COMBAT_DECLARE_BLOCKERS': Phase.COMBAT_BLOCKERS,
        'COMBAT_FIRST_STRIKE_DAMAGE': Phase.COMBAT_FIRST_STRIKE,
        'COMBAT_DAMAGE': Phase.COMBAT_DAMAGE,
        'COMBAT_END': Phase.COMBAT_END,
        'MAIN2': Phase.MAIN2,
        'END_OF_TURN': Phase.END_OF_TURN,
        'CLEANUP': Phase.CLEANUP,
    }
    return phase_map.get(phase_name, Phase.MAIN1)


def zone_from_java(java_zone) -> Zone:
    """Convert Java ZoneType to Python Zone enum."""
    zone_name = str(java_zone.name())
    zone_map = {
        'Hand': Zone.HAND,
        'Library': Zone.LIBRARY,
        'Battlefield': Zone.BATTLEFIELD,
        'Graveyard': Zone.GRAVEYARD,
        'Exile': Zone.EXILE,
        'Stack': Zone.STACK,
        'Command': Zone.COMMAND,
    }
    return zone_map.get(zone_name, Zone.BATTLEFIELD)
