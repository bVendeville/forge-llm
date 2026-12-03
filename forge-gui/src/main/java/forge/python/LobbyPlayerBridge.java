package forge.python;

import java.util.HashMap;
import java.util.Map;

import forge.LobbyPlayer;
import forge.game.Game;
import forge.game.player.IGameEntitiesFactory;
import forge.game.player.Player;
import forge.game.player.PlayerController;

/**
 * Lobby player that produces {@link PlayerControllerBridge} controllers wired to
 * a shared {@link DecisionChannel}. Pass a {@code null} channel to make this an
 * ordinary AI-controlled player.
 */
public class LobbyPlayerBridge extends LobbyPlayer implements IGameEntitiesFactory {
    private final DecisionChannel channel;
    private final Map<Player, PlayerControllerBridge> controllers = new HashMap<>();

    public LobbyPlayerBridge(String name, DecisionChannel channel) {
        super(name);
        this.channel = channel;
    }

    private PlayerControllerBridge createControllerFor(Player player) {
        PlayerControllerBridge controller = controllers.get(player);
        if (controller == null) {
            controller = new PlayerControllerBridge(player.getGame(), player, this, channel);
            controllers.put(player, controller);
        }
        return controller;
    }

    @Override
    public Player createIngamePlayer(Game game, int id) {
        Player player = new Player(getName(), game, id);
        player.setFirstController(createControllerFor(player));
        return player;
    }

    @Override
    public PlayerController createMindSlaveController(Player master, Player slave) {
        return createControllerFor(slave);
    }

    @Override
    public void hear(LobbyPlayer player, String message) {
        // Head-less: nothing to do.
    }
}
