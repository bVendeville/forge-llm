#!/usr/bin/env python3
"""
Basic test to verify Forge Python integration works.

This script tests:
1. JVM startup
2. Java class imports
3. Basic game creation

Usage:
    source /home/benjamin/work/vens/llamagic_venv/bin/activate
    cd /home/benjamin/work/github_repositories/MTG\ forge/forge
    python python_wrapper/test_basic.py
"""

import sys
from pathlib import Path

# Add the forge directory to the path so python_wrapper can be imported
FORGE_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(FORGE_ROOT))


def test_jvm_startup():
    """Test that we can start the JVM with Forge classes."""
    print("=" * 60)
    print("Test 1: JVM Startup")
    print("=" * 60)

    from python_wrapper.forge_bridge import ForgeBridge

    # Check for JARs
    print("\nLooking for Forge JARs...")
    try:
        jars = ForgeBridge.find_forge_jars()
        print(f"Found {len(jars)} Forge JARs:")
        for jar in jars:
            print(f"  - {Path(jar).name}")
    except RuntimeError as e:
        print(f"ERROR: {e}")
        return False

    # Find dependencies
    print("\nLooking for dependencies...")
    deps = ForgeBridge.find_dependency_jars()
    print(f"Found {len(deps)} dependency JARs")

    # Build classpath
    classpath = ForgeBridge.build_classpath()
    print(f"\nClasspath has {classpath.count(':') + 1} entries")

    # Start JVM
    print("\nStarting JVM...")
    try:
        ForgeBridge.start_jvm()
        print("JVM started successfully!")
    except Exception as e:
        print(f"ERROR starting JVM: {e}")
        import traceback
        traceback.print_exc()
        return False

    print("\n[PASS] JVM startup test passed!")
    return True


def test_java_imports():
    """Test that we can import Forge Java classes."""
    print("\n" + "=" * 60)
    print("Test 2: Java Class Imports")
    print("=" * 60)

    from python_wrapper.forge_bridge import ForgeBridge

    if not ForgeBridge.is_initialized():
        ForgeBridge.start_jvm()

    try:
        # Test importing core classes
        print("\nImporting Forge classes...")

        from forge.game import Game, Match, GameRules, GameType
        print("  - Game, Match, GameRules, GameType: OK")

        from forge.game.player import Player, RegisteredPlayer
        print("  - Player, RegisteredPlayer: OK")

        from forge.game.card import Card
        print("  - Card: OK")

        from forge.game.zone import ZoneType
        print("  - ZoneType: OK")

        from forge.game.phase import PhaseType
        print("  - PhaseType: OK")

        from forge.deck import Deck
        print("  - Deck: OK")

        from forge import LobbyPlayer
        print("  - LobbyPlayer: OK")

        from forge.game.player import IGameEntitiesFactory
        print("  - IGameEntitiesFactory: OK")

        print("\n[PASS] All Java imports successful!")
        return True

    except Exception as e:
        print(f"\nERROR importing classes: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_game_creation():
    """Test creating a simple game."""
    print("\n" + "=" * 60)
    print("Test 3: Game Creation")
    print("=" * 60)

    from python_wrapper.forge_bridge import ForgeBridge

    if not ForgeBridge.is_initialized():
        ForgeBridge.start_jvm()

    try:
        import jpype
        import jpype.imports
        from jpype import JProxy, JImplements, JOverride

        from forge.game import Game, Match, GameRules, GameType
        from forge.game.player import RegisteredPlayer, Player, IGameEntitiesFactory
        from forge.deck import Deck
        from forge import LobbyPlayer
        from forge.ai import PlayerControllerAi

        print("\nCreating game components...")

        # Use existing AI LobbyPlayer which is already properly implemented
        from forge.ai import LobbyPlayerAi
        print("  Using LobbyPlayerAi")

        # Create empty decks
        deck1 = Deck("Deck 1")
        deck2 = Deck("Deck 2")
        print("  Created decks")

        # Create registered players using AI lobby players
        lobby1 = LobbyPlayerAi("AI Player 1", None)
        lobby2 = LobbyPlayerAi("AI Player 2", None)

        reg1 = RegisteredPlayer(deck1)
        reg1.setPlayer(lobby1)
        reg1.setStartingLife(20)

        reg2 = RegisteredPlayer(deck2)
        reg2.setPlayer(lobby2)
        reg2.setStartingLife(20)
        print("  Created registered players")

        # Create game rules
        rules = GameRules(GameType.Constructed)
        print("  Created game rules")

        # Create match and game
        from java.util import Arrays
        players = Arrays.asList(reg1, reg2)

        match = Match(rules, players, "Test Match")
        print("  Created match")

        game = match.createGame()
        print("  Created game!")

        # Query game state
        print("\nQuerying game state...")
        print(f"  Game ID: {game.getId()}")
        print(f"  Number of players: {game.getPlayers().size()}")

        for player in game.getPlayers():
            print(f"  Player: {player.getName()}, Life: {player.getLife()}")

        print("\n[PASS] Game creation test passed!")
        return True

    except Exception as e:
        print(f"\nERROR creating game: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_game_state_query():
    """Test querying detailed game state."""
    print("\n" + "=" * 60)
    print("Test 4: Game State Query")
    print("=" * 60)

    from python_wrapper.forge_bridge import ForgeBridge

    if not ForgeBridge.is_initialized():
        ForgeBridge.start_jvm()

    try:
        from forge.game import Game, Match, GameRules, GameType
        from forge.game.player import RegisteredPlayer, Player
        from forge.game.zone import ZoneType
        from forge.deck import Deck
        from forge.ai import LobbyPlayerAi

        # Create game using AI lobby players
        deck1 = Deck("Deck 1")
        deck2 = Deck("Deck 2")

        lobby1 = LobbyPlayerAi("Alice", None)
        lobby2 = LobbyPlayerAi("Bob", None)

        reg1 = RegisteredPlayer(deck1)
        reg1.setPlayer(lobby1)
        reg1.setStartingLife(20)

        reg2 = RegisteredPlayer(deck2)
        reg2.setPlayer(lobby2)
        reg2.setStartingLife(20)

        rules = GameRules(GameType.Constructed)
        from java.util import Arrays
        players = Arrays.asList(reg1, reg2)
        match = Match(rules, players, "Test")
        game = match.createGame()

        print("\nGame created, querying state...")

        # Query phase handler
        phase_handler = game.getPhaseHandler()
        print(f"  Turn: {phase_handler.getTurn()}")

        # Get phase (might be None before game starts)
        phase = phase_handler.getPhase()
        if phase:
            print(f"  Phase: {phase.name()}")

        # Query each player's zones
        for player in game.getPlayers():
            print(f"\n  {player.getName()}:")
            print(f"    Life: {player.getLife()}")
            print(f"    Poison: {player.getPoisonCounters()}")

            hand = player.getZone(ZoneType.Hand)
            library = player.getZone(ZoneType.Library)
            battlefield = player.getZone(ZoneType.Battlefield)
            graveyard = player.getZone(ZoneType.Graveyard)

            print(f"    Hand: {hand.size()} cards")
            print(f"    Library: {library.size()} cards")
            print(f"    Battlefield: {battlefield.size()} permanents")
            print(f"    Graveyard: {graveyard.size()} cards")

        # Check if game is over
        print(f"\n  Game Over: {game.isGameOver()}")

        print("\n[PASS] Game state query test passed!")
        return True

    except Exception as e:
        print(f"\nERROR querying game state: {e}")
        import traceback
        traceback.print_exc()
        return False


def main():
    """Run all tests."""
    print("\n" + "#" * 60)
    print("# Forge MTG Python Integration Tests")
    print("#" * 60)

    results = []

    # Run tests
    results.append(("JVM Startup", test_jvm_startup()))

    if results[-1][1]:  # Only continue if JVM started
        results.append(("Java Imports", test_java_imports()))
        results.append(("Game Creation", test_game_creation()))
        results.append(("State Query", test_game_state_query()))

    # Summary
    print("\n" + "=" * 60)
    print("Test Summary")
    print("=" * 60)

    passed = 0
    failed = 0
    for name, result in results:
        status = "PASS" if result else "FAIL"
        print(f"  {name}: {status}")
        if result:
            passed += 1
        else:
            failed += 1

    print(f"\nTotal: {passed} passed, {failed} failed")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
