package forge.python;

import java.util.Arrays;
import java.util.EnumSet;
import java.util.List;

import forge.deck.Deck;
import forge.game.Game;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.Player;
import forge.game.player.PlayerController;
import forge.game.player.RegisteredPlayer;

/**
 * Top-level entry point for driving a Forge game from Python.
 *
 * <p>It builds a {@link Match}, runs it on a dedicated daemon thread, and lets
 * the caller pull decisions one at a time:</p>
 *
 * <pre>
 *   GameBridge g = GameBridge.create(deck1, "P1", 20, true,
 *                                    deck2, "P2", 20, true, "Constructed");
 *   g.start();
 *   DecisionRequest req;
 *   while ((req = g.awaitDecision()) != null) {
 *       DecisionResponse resp = decide(req);   // your policy / LLM / MCP
 *       g.submit(resp);
 *   }
 * </pre>
 *
 * <p>The Forge engine does all the real work (legal moves, the stack, triggers,
 * state-based actions, combat); this class only marshals the decision points to
 * and from Python. {@code FModel.initialize(...)} must have been called once
 * before creating a bridge.</p>
 */
public class GameBridge {
    private final Match match;
    private final Game game;
    private final DecisionChannel channel;

    /** Optional hook run by the engine right before the first turn (used by
     *  {@link PuzzleBridge} to apply a puzzle's board state). */
    private Runnable startGameHook = null;

    private Thread gameThread;
    private volatile boolean started = false;
    private volatile Throwable error = null;

    private GameBridge(Match match, Game game, DecisionChannel channel) {
        this.match = match;
        this.game = game;
        this.channel = channel;
    }

    /**
     * Build a two-player game. A player whose {@code python*} flag is true is
     * driven through the decision channel; otherwise that seat is played by the
     * stock Forge AI.
     */
    public static GameBridge create(
            Deck deck1, String name1, int life1, boolean python1,
            Deck deck2, String name2, int life2, boolean python2,
            String gameTypeName) {

        final DecisionChannel channel = new DecisionChannel();

        final LobbyPlayerBridge lobby1 = new LobbyPlayerBridge(name1, python1 ? channel : null);
        final LobbyPlayerBridge lobby2 = new LobbyPlayerBridge(name2, python2 ? channel : null);

        final RegisteredPlayer reg1 = new RegisteredPlayer(deck1);
        reg1.setPlayer(lobby1);
        reg1.setStartingLife(life1);

        final RegisteredPlayer reg2 = new RegisteredPlayer(deck2);
        reg2.setPlayer(lobby2);
        reg2.setStartingLife(life2);

        final List<RegisteredPlayer> players = Arrays.asList(reg1, reg2);

        final GameType type = GameType.valueOf(gameTypeName);
        final GameRules rules = new GameRules(type);
        rules.setAppliedVariants(EnumSet.of(type));
        rules.setGamesPerMatch(1);

        final Match match = new Match(rules, players, "Python Match");
        final Game game = match.createGame();

        return new GameBridge(match, game, channel);
    }

    /** Package-private factory for other bridge entry points (e.g. puzzles). */
    static GameBridge wrap(Match match, Game game, DecisionChannel channel, Runnable startGameHook) {
        final GameBridge b = new GameBridge(match, game, channel);
        b.startGameHook = startGameHook;
        return b;
    }

    /** Starts the game on a background daemon thread. Returns immediately. */
    public synchronized void start() {
        if (started) {
            return;
        }
        started = true;
        gameThread = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    match.startGame(game, startGameHook);
                } catch (final Throwable t) {
                    error = t;
                    t.printStackTrace();
                } finally {
                    channel.markGameOver();
                }
            }
        }, "forge-game-thread");
        gameThread.setDaemon(true);
        gameThread.start();
    }

    /**
     * Blocks until the engine needs a decision and returns it, or {@code null}
     * once the game is over.
     */
    public DecisionRequest awaitDecision() {
        try {
            return channel.takeRequest();
        } catch (final InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        }
    }

    /** Supplies the answer to the pending decision. */
    public void submit(DecisionResponse response) {
        try {
            channel.submit(response);
        } catch (final InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /** Convenience for passing priority / declining the current decision. */
    public void submitPass() {
        submit(DecisionResponse.pass());
    }

    public boolean isGameOver() {
        return channel.isGameOver() || (game != null && game.isGameOver());
    }

    public boolean isStarted() { return started; }

    public Game getGame() { return game; }

    public Match getMatch() { return match; }

    public DecisionChannel getChannel() { return channel; }

    /** The throwable that ended the game thread abnormally, or {@code null}. */
    public Throwable getError() { return error; }

    /** Tune auto-pass behaviour on every Python-driven controller in the game. */
    public void setAutoPassWhenNoPlays(boolean value) {
        for (final Player p : game.getPlayers()) {
            final PlayerController c = p.getController();
            if (c instanceof PlayerControllerBridge) {
                ((PlayerControllerBridge) c).setAutoPassWhenNoPlays(value);
            }
        }
    }

    /**
     * Manual/auto mana for every Python-driven seat. When true, each mana
     * payment first asks which sources to tap (a "pay_mana" decision, option 0
     * = Auto); the remaining cost is always auto-completed, mirroring the
     * client's auto-tap. Default false (fully automatic).
     */
    public void setManaAsk(boolean value) {
        for (final Player p : game.getPlayers()) {
            final PlayerController c = p.getController();
            if (c instanceof PlayerControllerBridge) {
                ((PlayerControllerBridge) c).setManaAsk(value);
            }
        }
    }
}
