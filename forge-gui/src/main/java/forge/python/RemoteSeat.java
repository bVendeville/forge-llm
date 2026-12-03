package forge.python;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import forge.LobbyPlayer;
import forge.game.Game;
import forge.game.player.Player;

/**
 * Lets a game hosted in the <b>desktop GUI</b> hand one seat to a remote LLM.
 *
 * <p>When the JVM is started with {@code -Dllm.port=<port>}, every AI opponent
 * created through {@code GamePlayerUtil.createAiPlayer} becomes a
 * {@link LobbyPlayerBridge} instead, and this class serves that seat's
 * decisions over HTTP using the <b>same wire payload</b> as
 * {@code python_wrapper/remote_server.py} — so the existing Python client
 * ({@code RemoteForgeGame} + {@code LLMAgent}) plays it unchanged.</p>
 *
 * <p>System properties: {@code llm.port} (required to activate),
 * {@code llm.bind} (default {@code 127.0.0.1}), {@code llm.token}
 * (optional bearer token).</p>
 */
public final class RemoteSeat {

    private static final Object LOCK = new Object();
    private static DecisionChannel channel;
    private static HttpServer server;
    private static volatile DecisionRequest current;

    private RemoteSeat() {}

    /** Whether the remote seat is enabled for this JVM. */
    public static boolean isEnabled() {
        return System.getProperty("llm.port") != null;
    }

    /**
     * Called from the AI-player creation path when enabled. Returns a lobby
     * player whose decisions are served remotely, or {@code null} on failure
     * (the caller then falls back to a normal AI).
     */
    public static LobbyPlayer createLobbyPlayer(final String name) {
        synchronized (LOCK) {
            try {
                ensureStarted();
            } catch (final Exception e) {
                System.err.println("[forge.python] remote seat server failed to start: " + e
                        + " — falling back to the normal AI");
                return null;
            }
            System.out.println("[forge.python] seat '" + name + "' will be played remotely");
            return new LobbyPlayerBridge(name, channel);
        }
    }

    private static void ensureStarted() throws IOException {
        if (server != null) {
            return;
        }
        final int port = Integer.parseInt(System.getProperty("llm.port"));
        final String bind = System.getProperty("llm.bind", "127.0.0.1");
        channel = new DecisionChannel();
        server = HttpServer.create(new InetSocketAddress(bind, port), 0);
        server.createContext("/", RemoteSeat::handle);
        // one worker: the protocol is strictly ping-pong
        server.setExecutor(Executors.newSingleThreadExecutor(r -> {
            final Thread t = new Thread(r, "forge-llm-seat-http");
            t.setDaemon(true);
            return t;
        }));
        server.start();
        System.out.println("[forge.python] remote LLM seat server on http://" + bind + ":" + port
                + (System.getProperty("llm.token") != null ? " (token required)" : " (NO token)"));
    }

    // ------------------------------------------------------------------
    // HTTP handling
    // ------------------------------------------------------------------

    private static void handle(final HttpExchange ex) throws IOException {
        try {
            final String token = System.getProperty("llm.token");
            if (token != null) {
                final String auth = ex.getRequestHeaders().getFirst("Authorization");
                if (!("Bearer " + token).equals(auth)) {
                    send(ex, 401, "{\"error\": \"unauthorized\"}");
                    return;
                }
            }
            final String path = ex.getRequestURI().getPath();
            final String method = ex.getRequestMethod();
            if ("GET".equals(method) && "/decision".equals(path)) {
                send(ex, 200, payload(25_000));
            } else if ("POST".equals(method) && "/answer".equals(path)) {
                final byte[] body = ex.getRequestBody().readAllBytes();
                send(ex, 200, answer(new String(body, StandardCharsets.UTF_8)));
            } else if ("GET".equals(method) && "/status".equals(path)) {
                send(ex, 200, status());
            } else {
                send(ex, 404, "{\"error\": \"unknown endpoint (the GUI seat server has "
                        + "no /new_game or /state — the game is started from the GUI)\"}");
            }
        } catch (final Exception e) {
            try {
                send(ex, 500, obj("error", e.getClass().getSimpleName() + ": " + e.getMessage()));
            } catch (final IOException ignored) { }
        }
    }

    // ------------------------------------------------------------------
    // Protocol core
    // ------------------------------------------------------------------

    private static PlayerControllerBridge asker() {
        final Object a = channel != null ? channel.getAsker() : null;
        return (a instanceof PlayerControllerBridge) ? (PlayerControllerBridge) a : null;
    }

    /** Wait (bounded) for a pending decision, then render the wire payload. */
    private static String payload(final long maxWaitMs) throws InterruptedException {
        final long deadline = System.currentTimeMillis() + maxWaitMs;
        while (current == null) {
            final DecisionRequest r = channel.poll(400);
            if (r != null) {
                current = r;
                break;
            }
            final PlayerControllerBridge a = asker();
            if (a != null && a.getGame().isGameOver()) {
                return gameOverPayload(a.getGame());
            }
            if (System.currentTimeMillis() > deadline) {
                return "{\"error\": \"no pending decision yet — start (or continue) a "
                        + "match in the GUI, then retry\"}";
            }
        }
        final PlayerControllerBridge a = asker();
        final DecisionRequest d = current;
        final String prompt = (a != null)
                ? TextRender.buildPrompt(a.getGame(), a.getSeatPlayer(), d) : d.getPrompt();
        final StringBuilder sb = new StringBuilder();
        sb.append("{\"game_over\": false, \"winner\": null, \"engine_error\": null, ");
        sb.append("\"decision\": ").append(decisionJson(d)).append(", ");
        sb.append("\"prompt\": ").append(str(prompt)).append('}');
        return sb.toString();
    }

    private static String gameOverPayload(final Game game) {
        String winner = null;
        try {
            if (game.getOutcome() != null && game.getOutcome().getWinningLobbyPlayer() != null) {
                winner = game.getOutcome().getWinningLobbyPlayer().getName();
            }
        } catch (final Exception ignored) { }
        return "{\"game_over\": true, \"winner\": " + str(winner)
                + ", \"engine_error\": null, \"decision\": null, \"prompt\": null}";
    }

    private static String status() {
        final PlayerControllerBridge a = asker();
        if (a == null) {
            return "{\"status\": \"waiting for a game (start a match in the GUI)\"}";
        }
        final Game g = a.getGame();
        if (g.isGameOver()) {
            return gameOverPayload(g);
        }
        final StringBuilder lives = new StringBuilder("{");
        boolean first = true;
        for (final Player p : g.getPlayers()) {
            if (!first) {
                lives.append(", ");
            }
            lives.append(str(p.getName())).append(": ").append(p.getLife());
            first = false;
        }
        lives.append('}');
        return "{\"status\": \"in progress\", \"turn\": " + g.getPhaseHandler().getTurn()
                + ", \"life\": " + lives
                + ", \"pending\": " + str(current != null ? current.getType() : null) + "}";
    }

    private static String answer(final String body) throws InterruptedException {
        if (current == null) {
            return payload(25_000);
        }
        final Object parsed = MiniJson.parse(body);
        if (!(parsed instanceof Map)) {
            return rejectLocally("the answer body must be a JSON object");
        }
        @SuppressWarnings("unchecked")
        final Map<String, Object> m = (Map<String, Object>) parsed;
        final String kind = String.valueOf(m.getOrDefault("kind", ""));
        final DecisionResponse resp = new DecisionResponse();
        try {
            switch (kind) {
            case "pass":
                break;
            case "select":
                resp.setIndices(toIntArray(m.get("indices")));
                break;
            case "pairs":
                resp.setPairs(toFlatPairs(m.get("pairs")));
                break;
            case "number":
                resp.setNumber((int) toLong(m.get("n")));
                break;
            case "text":
                resp.setText(String.valueOf(m.getOrDefault("text", "")));
                break;
            case "flag": {
                final boolean v = Boolean.TRUE.equals(m.get("value"));
                // mirror ForgeGame.respond_flag: pure Yes/No option lists
                // (mulligan, confirm) are answered by index, not by the flag
                Option yes = null;
                Option no = null;
                for (final Option o : current.getOptions()) {
                    if ("yes".equals(o.getKind())) {
                        yes = o;
                    } else if ("no".equals(o.getKind())) {
                        no = o;
                    }
                }
                if (yes != null && no != null && current.getOptions().size() == 2) {
                    resp.setIndices(new int[] { v ? yes.getIndex() : no.getIndex() });
                } else {
                    resp.setFlag(v);
                }
                break;
            }
            case "play": {
                final Object ref = m.get("ref");
                if (ref == null || "pass".equalsIgnoreCase(String.valueOf(ref).trim())) {
                    break; // pass priority
                }
                final List<Option> playable = new ArrayList<>();
                for (final Option o : current.getOptions()) {
                    if (o.getIndex() != 0) {
                        playable.add(o);
                    }
                }
                final int[] idx = matchRefs(new Object[] { ref }, playable, "play", null);
                resp.setIndices(idx);
                break;
            }
            case "choice": {
                final Object refsObj = m.get("refs");
                final List<Object> refs = (refsObj instanceof List) ? (List<Object>) refsObj : new ArrayList<>();
                if (refs.isEmpty()) {
                    break; // decline
                }
                resp.setIndices(matchRefs(refs.toArray(), current.getOptions(), "option", null));
                break;
            }
            case "pairs_ref": {
                final Object pairsObj = m.get("pairs");
                final List<Object> pairs = (pairsObj instanceof List) ? (List<Object>) pairsObj : new ArrayList<>();
                if (pairs.isEmpty()) {
                    break;
                }
                final boolean combat = "declare_attackers".equals(current.getType())
                        || "declare_blockers".equals(current.getType());
                final List<Integer> flat = new ArrayList<>();
                final Set<Integer> usedLeft = new HashSet<>();
                for (final Object po : pairs) {
                    if (!(po instanceof List) || ((List<?>) po).size() != 2) {
                        return rejectLocally("each pair must be a two-element array");
                    }
                    final List<?> pr = (List<?>) po;
                    final int li = matchRefs(new Object[] { pr.get(0) },
                            current.getOptions(), "creature", usedLeft)[0];
                    flat.add(li);
                    if (combat) {
                        flat.add(matchRefs(new Object[] { pr.get(1) },
                                current.getExtraOptions(),
                                "declare_attackers".equals(current.getType()) ? "defender" : "attacker",
                                null)[0]);
                    } else {
                        flat.add((int) toLong(pr.get(1)));
                    }
                }
                final int[] arr = new int[flat.size()];
                for (int i = 0; i < arr.length; i++) {
                    arr[i] = flat.get(i);
                }
                resp.setPairs(arr);
                break;
            }
            case "reject":
                return rejectLocally(String.valueOf(m.getOrDefault(
                        "reason", "rejected by the orchestrator")));
            default:
                return rejectLocally("unknown answer kind: '" + kind + "'");
            }
        } catch (final RefMismatch rm) {
            return rejectLocally(rm.getMessage());
        }
        current = null;
        channel.submit(resp);
        return payload(25_000);
    }

    /** Re-present the same decision with a reason — never consults the AI. */
    private static String rejectLocally(final String reason) throws InterruptedException {
        current.setRejection(reason, current.getAttempt() + 1);
        return payload(25_000);
    }

    // ------------------------------------------------------------------
    // Ref matching (mirrors python_wrapper _match_refs)
    // ------------------------------------------------------------------

    private static final class RefMismatch extends RuntimeException {
        RefMismatch(final String msg) { super(msg); }
    }

    private static boolean noIds(final List<Option> options) {
        for (final Option o : options) {
            if (o.getGameId() >= 0) {
                return false;
            }
        }
        return true;
    }

    private static int[] matchRefs(final Object[] refs, final List<Option> options,
            final String what, final Set<Integer> usedShared) {
        final Set<Integer> used = usedShared != null ? usedShared : new HashSet<>();
        final int[] out = new int[refs.length];
        for (int k = 0; k < refs.length; k++) {
            final Object ref = refs[k];
            final List<Option> matches = new ArrayList<>();
            if (ref instanceof Number) {
                final long id = ((Number) ref).longValue();
                for (final Option o : options) {
                    if (o.getGameId() == id) {
                        matches.add(o);
                    }
                }
                if (matches.isEmpty() && !options.isEmpty() && noIds(options)) {
                    // options without ids (colours, modes, piles...): a number
                    // can only mean the listed option number (as game_interface.py)
                    for (final Option o : options) {
                        if (o.getIndex() == id) {
                            matches.add(o);
                        }
                    }
                }
                if (matches.isEmpty()) {
                    throw new RefMismatch("no " + what + " with id " + id
                            + " is available for this decision");
                }
            } else {
                final String s = String.valueOf(ref).trim().toLowerCase();
                if (s.isEmpty()) {
                    throw new RefMismatch("empty reference");
                }
                for (final Option o : options) {
                    if (o.getLabel().toLowerCase().equals(s)) {
                        matches.add(o);
                    }
                }
                if (matches.isEmpty()) {
                    for (final Option o : options) {
                        if (o.getLabel().toLowerCase().contains(s)) {
                            matches.add(o);
                        }
                    }
                }
                if (matches.isEmpty()) {
                    throw new RefMismatch("'" + ref + "' does not match any available "
                            + what + " for this decision");
                }
            }
            final Set<String> labels = new HashSet<>();
            for (final Option o : matches) {
                labels.add(o.getLabel());
            }
            if (labels.size() > 1) {
                throw new RefMismatch("'" + ref + "' is ambiguous here (" + matches.size()
                        + " different " + what + "s match); use the card id");
            }
            Option chosen = null;
            for (final Option o : matches) {
                if (!used.contains(o.getIndex())) {
                    chosen = o;
                    break;
                }
            }
            if (chosen == null) {
                throw new RefMismatch("'" + ref + "' only matches " + what
                        + "s already used in this answer");
            }
            used.add(chosen.getIndex());
            out[k] = chosen.getIndex();
        }
        return out;
    }

    // ------------------------------------------------------------------
    // JSON out
    // ------------------------------------------------------------------

    private static String decisionJson(final DecisionRequest d) {
        final StringBuilder sb = new StringBuilder("{");
        sb.append("\"type\": ").append(str(d.getType()));
        sb.append(", \"player_id\": ").append(d.getPlayerId());
        sb.append(", \"prompt\": ").append(str(d.getPrompt()));
        sb.append(", \"min\": ").append(d.getMin());
        sb.append(", \"max\": ").append(d.getMax());
        sb.append(", \"optional\": ").append(d.isOptional());
        sb.append(", \"options\": ").append(optionsJson(d.getOptions()));
        sb.append(", \"extra_options\": ").append(optionsJson(d.getExtraOptions()));
        sb.append(", \"source_card_id\": ").append(d.getSourceCardId());
        sb.append(", \"source_name\": ").append(str(d.getSourceName()));
        sb.append(", \"rejection_reason\": ").append(str(d.getRejectionReason()));
        sb.append(", \"attempt\": ").append(d.getAttempt());
        sb.append('}');
        return sb.toString();
    }

    private static String optionsJson(final List<Option> options) {
        final StringBuilder sb = new StringBuilder("[");
        boolean first = true;
        for (final Option o : options) {
            if (!first) {
                sb.append(", ");
            }
            sb.append("{\"index\": ").append(o.getIndex())
              .append(", \"label\": ").append(str(o.getLabel()))
              .append(", \"kind\": ").append(str(o.getKind()))
              .append(", \"game_id\": ").append(o.getGameId())
              .append(", \"zone\": ").append(str(o.getZone()))
              .append('}');
            first = false;
        }
        return sb.append(']').toString();
    }

    private static String obj(final String key, final String value) {
        return "{" + str(key) + ": " + str(value) + "}";
    }

    private static String str(final String s) {
        if (s == null) {
            return "null";
        }
        final StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            final char c = s.charAt(i);
            switch (c) {
            case '"': sb.append("\\\""); break;
            case '\\': sb.append("\\\\"); break;
            case '\n': sb.append("\\n"); break;
            case '\r': sb.append("\\r"); break;
            case '\t': sb.append("\\t"); break;
            default:
                if (c < 0x20) {
                    sb.append(String.format("\\u%04x", (int) c));
                } else {
                    sb.append(c);
                }
            }
        }
        return sb.append('"').toString();
    }

    private static void send(final HttpExchange ex, final int code, final String json)
            throws IOException {
        final byte[] data = json.getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json");
        ex.sendResponseHeaders(code, data.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(data);
        }
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private static long toLong(final Object o) {
        if (o instanceof Number) {
            return ((Number) o).longValue();
        }
        return Long.parseLong(String.valueOf(o).trim());
    }

    private static int[] toIntArray(final Object o) {
        if (!(o instanceof List)) {
            return new int[0];
        }
        final List<?> l = (List<?>) o;
        final int[] out = new int[l.size()];
        for (int i = 0; i < out.length; i++) {
            out[i] = (int) toLong(l.get(i));
        }
        return out;
    }

    private static int[] toFlatPairs(final Object o) {
        if (!(o instanceof List)) {
            return new int[0];
        }
        final List<?> l = (List<?>) o;
        final int[] out = new int[l.size() * 2];
        int i = 0;
        for (final Object po : l) {
            final List<?> pr = (List<?>) po;
            out[i++] = (int) toLong(pr.get(0));
            out[i++] = (int) toLong(pr.get(1));
        }
        return out;
    }
}
