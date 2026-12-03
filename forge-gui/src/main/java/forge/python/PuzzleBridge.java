package forge.python;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

import forge.deck.Deck;
import forge.game.Game;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.Player;
import forge.game.player.PlayerController;
import forge.game.player.RegisteredPlayer;
import forge.gamemodes.puzzle.Puzzle;
import forge.gamemodes.puzzle.PuzzleIO;
import forge.util.FileSection;
import forge.util.FileUtil;

/**
 * Entry point for Forge's puzzle mode ({@code res/puzzle/*.pzl}) driven from
 * Python.
 *
 * <p>It reproduces what the desktop client's "Puzzle Mode: Solve" screen does
 * ({@code CSubmenuPuzzleSolve.startPuzzleSolve}): two players with empty decks
 * and a starting hand of 0, game type {@link GameType#Puzzle} (no mulligans,
 * seat 0 goes first), and a start-game hook that applies the puzzle's board
 * state via {@link Puzzle#applyToGame}. Applying the puzzle also adds Forge's
 * own "Puzzle Goal" effect to the solver's command zone, which makes the solver
 * win when the goal is met and lose when the turn limit runs out — so the
 * outcome is refereed by the engine, exactly as for a human player.</p>
 *
 * <p>Seat 0 is the puzzle's solver ("human" in the .pzl file), seat 1 the
 * opponent ("ai" in the .pzl file). Either seat may be Python-driven or played
 * by the stock Forge AI (e.g. the solver as Forge AI gives a baseline).</p>
 */
public final class PuzzleBridge {

    private PuzzleBridge() { }

    /** Parse one {@code .pzl} file (with the turn-limit fix, see {@link #effectiveTurnLimit}). */
    public static Puzzle load(final String path) {
        final List<String> lines = FileUtil.readFile(path);
        final String filename = new File(path).getName().replace(PuzzleIO.SUFFIX_DATA, "");
        final Map<String, List<String>> sections = FileSection.parseSections(lines);
        fixTurnLimit(sections);
        return new Puzzle(sections, filename, false);
    }

    /**
     * Forge reads {@code Turns:} as the absolute number of the last allowed
     * turn (its goal effect fires on the cleanup step of turn {@code Turns}).
     * A few bundled puzzles start later than that, e.g. {@code Turns:1} with
     * {@code turn=2} (PS_DOM4, PS_STX2, PS_WAR9...): the cleanup step of turn 1
     * never comes, so the limit is never enforced and the solver can still win
     * on later turns (typically when the opponent draws from an empty library).
     * Those files clearly mean "1 turn", so in that case the limit becomes
     * {@code startTurn + Turns - 1}. Every other puzzle is left untouched.
     *
     * @return the last allowed turn, or -1 if the puzzle has no turn limit line
     */
    public static int effectiveTurnLimit(final int turns, final int startTurn) {
        return turns < startTurn ? startTurn + turns - 1 : turns;
    }

    private static void fixTurnLimit(final Map<String, List<String>> sections) {
        final List<String> meta = sections.get("metadata");
        final List<String> state = sections.get("state");
        if (meta == null || state == null) {
            return;
        }
        int startTurn = 1;
        for (final String line : state) {
            final String[] kv = line.split("=", 2);
            if (kv.length == 2 && "turn".equalsIgnoreCase(kv[0].trim())) {
                try {
                    startTurn = Integer.parseInt(kv[1].trim());
                } catch (final NumberFormatException e) {
                    return;
                }
            }
        }
        final List<String> fixed = new ArrayList<>(meta.size());
        for (final String line : meta) {
            final String[] kv = line.split(":", 2);
            if (kv.length == 2 && "Turns".equalsIgnoreCase(kv[0].trim())) {
                try {
                    final int turns = Integer.parseInt(kv[1].trim());
                    fixed.add("Turns:" + effectiveTurnLimit(turns, startTurn));
                    continue;
                } catch (final NumberFormatException e) {
                    // keep the line as is
                }
            }
            fixed.add(line);
        }
        sections.put("metadata", fixed);
    }

    /**
     * Build (but do not start) a puzzle game.
     *
     * @param puzzle      the parsed puzzle
     * @param solverName  name of seat 0 (the solver)
     * @param pythonSolver true = solver driven through the decision channel
     * @param oppName     name of seat 1 (the opponent)
     * @param pythonOpp   true = opponent driven through the decision channel
     */
    public static GameBridge create(final Puzzle puzzle,
                                    final String solverName, final boolean pythonSolver,
                                    final String oppName, final boolean pythonOpp) {
        final DecisionChannel channel = new DecisionChannel();

        final LobbyPlayerBridge lobby1 = new LobbyPlayerBridge(solverName, pythonSolver ? channel : null);
        final LobbyPlayerBridge lobby2 = new LobbyPlayerBridge(oppName, pythonOpp ? channel : null);

        final RegisteredPlayer reg1 = new RegisteredPlayer(new Deck());
        reg1.setPlayer(lobby1);
        reg1.setStartingHand(0);
        final RegisteredPlayer reg2 = new RegisteredPlayer(new Deck());
        reg2.setPlayer(lobby2);
        reg2.setStartingHand(0);

        final GameRules rules = new GameRules(GameType.Puzzle);
        rules.setGamesPerMatch(1);

        final Match match = new Match(rules, Arrays.asList(reg1, reg2), "Puzzle: " + puzzle.getName());
        final Game game = match.createGame();

        // Forge's goal enforcement looks for the "GUI" player: mark seat 0.
        final Player solver = game.getPlayers().get(0);
        final PlayerController pc = solver.getController();
        if (pc instanceof PlayerControllerBridge) {
            ((PlayerControllerBridge) pc).setPuzzleSolver(true);
        }

        return GameBridge.wrap(match, game, channel, () -> applyOnThisThread(puzzle, game));
    }

    /**
     * {@link Puzzle#applyToGame} runs its work synchronously only on a Forge
     * "game thread" (a thread whose name starts with "Game"); otherwise it posts
     * it to Forge's game thread pool and returns at once, so the first turn would
     * start before the board exists. The start-game hook already runs on our
     * game thread, so borrow that name for the duration of the call.
     */
    private static void applyOnThisThread(final Puzzle puzzle, final Game game) {
        final Thread t = Thread.currentThread();
        final String old = t.getName();
        t.setName("Game-puzzle-setup");
        try {
            puzzle.applyToGame(game);
        } finally {
            t.setName(old);
        }
    }

    /** The goal text Forge shows the player before a puzzle (name, difficulty, goal, turn limit, description). */
    public static String goalDescription(final Puzzle puzzle) {
        return puzzle.getGoalDescription();
    }
}
