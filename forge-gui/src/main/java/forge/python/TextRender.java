package forge.python;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

import forge.card.CardRules;
import forge.game.Game;
import forge.game.GameLogEntry;
import forge.game.card.Card;
import forge.game.player.Player;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.zone.ZoneType;

/**
 * Java twin of the Python prompt renderer ({@code python_wrapper/render.py}).
 *
 * <p>Used by the remote seat server so a game hosted inside the desktop GUI can
 * ship the same fair, LLM-ready prompts as a Python-hosted game: the deciding
 * player's <em>legal</em> view of the state (engine visibility rules), an
 * oracle-text card reference, the recent public log, the decision and the
 * ACTION answer grammar. The output format deliberately matches render.py so
 * agents behave identically against both hosts.</p>
 */
public final class TextRender {

    private TextRender() {}

    public static final String GRAMMAR =
        "Reply with exactly ONE action on the last line, in one of these forms:\n"
        + "ACTION: play <card id or name>       ACTION: choose <ref>[; <ref>...]\n"
        + "ACTION: pairs <a> -> <b>[; <c> -> <d>...]\n"
        + "ACTION: number <n>                   ACTION: text <words>\n"
        + "ACTION: yes        ACTION: no        ACTION: pass\n"
        + "Refs are card/player ids (numbers) or names/text fragments. Ids are unambiguous.";

    /** Full prompt: header + state + log + decision + grammar. */
    public static String buildPrompt(Game game, Player viewer, DecisionRequest req) {
        final StringBuilder sb = new StringBuilder();
        sb.append("You are playing Magic: The Gathering as ").append(viewer.getName())
          .append(" (player ").append(viewer.getId()).append(").\n\n");
        sb.append(renderState(game, viewer)).append('\n');
        final String log = renderLog(game, 10);
        if (!log.isEmpty()) {
            sb.append('\n').append(log).append('\n');
        }
        sb.append('\n').append(renderDecision(req)).append("\n\n").append(GRAMMAR);
        return sb.toString();
    }

    // ------------------------------------------------------------------
    // State
    // ------------------------------------------------------------------

    public static String renderState(Game game, Player viewer) {
        final List<String> lines = new ArrayList<>();
        final Player active = game.getPhaseHandler().getPlayerTurn();
        lines.add("=== Turn " + game.getPhaseHandler().getTurn() + " — "
                + String.valueOf(game.getPhaseHandler().getPhase()) + " — active player: "
                + (active != null ? active.getId() : -1) + " ===");

        final List<Player> ordered = new ArrayList<>();
        ordered.add(viewer);
        for (final Player p : game.getPlayers()) {
            if (p != viewer) {
                ordered.add(p);
            }
        }
        for (final Player p : ordered) {
            lines.add(playerBlock(game, p, viewer));
        }

        if (game.getStack().isEmpty()) {
            lines.add("Stack: (empty)");
        } else {
            lines.add("Stack (top resolves first):");
            final List<SpellAbilityStackInstance> items = new ArrayList<>();
            for (final SpellAbilityStackInstance si : game.getStack()) {
                items.add(si);
            }
            for (final SpellAbilityStackInstance si : items) {
                lines.add("  * " + si.getStackDescription() + " (controller: player "
                        + si.getActivatingPlayer().getId() + ")");
            }
        }

        final String oracle = oracleAppendix(game, viewer);
        if (!oracle.isEmpty()) {
            lines.add(oracle);
        }
        return String.join("\n", lines);
    }

    private static String playerBlock(Game game, Player p, Player viewer) {
        final boolean you = (p == viewer);
        final List<String> lines = new ArrayList<>();
        lines.add((you ? "You: " : "Opponent: ") + p.getName() + " (player " + p.getId() + ") — "
                + p.getLife() + " life"
                + (p.getPoisonCounters() > 0 ? ", " + p.getPoisonCounters() + " poison" : "")
                + (game.getPhaseHandler().getPlayerTurn() == p ? " — ACTIVE TURN" : ""));

        final List<Card> hand = visibleCards(p, ZoneType.Hand, viewer);
        final int handSize = p.getCardsIn(ZoneType.Hand).size();
        if (hand.size() < handSize && hand.isEmpty()) {
            lines.add("  Hand: " + handSize + " card(s), hidden");
        } else if (hand.size() < handSize) {
            lines.add("  Hand (" + handSize + "): " + inline(hand) + "; +"
                    + (handSize - hand.size()) + " hidden");
        } else {
            lines.add("  Hand (" + handSize + "): " + (hand.isEmpty() ? "(empty)" : inline(hand)));
        }
        lines.add("  Library: " + p.getCardsIn(ZoneType.Library).size() + " card(s)");
        final List<Card> bf = new ArrayList<>(p.getCardsIn(ZoneType.Battlefield));
        lines.add("  Battlefield (" + bf.size() + "): " + (bf.isEmpty() ? "(empty)" : inline(bf)));
        final List<Card> gy = new ArrayList<>(p.getCardsIn(ZoneType.Graveyard));
        if (!gy.isEmpty()) {
            lines.add("  Graveyard (" + gy.size() + "): " + inline(gy));
        }
        final List<Card> ex = visibleCards(p, ZoneType.Exile, viewer);
        if (!ex.isEmpty()) {
            lines.add("  Exile (" + ex.size() + "): " + inline(ex));
        }
        return String.join("\n", lines);
    }

    private static List<Card> visibleCards(Player owner, ZoneType zone, Player viewer) {
        final List<Card> out = new ArrayList<>();
        for (final Card c : owner.getCardsIn(zone)) {
            boolean visible;
            try {
                visible = c.getView().canBeShownTo(viewer.getView());
            } catch (final Exception e) {
                visible = false;
            }
            if (visible) {
                out.add(c);
            }
        }
        return out;
    }

    private static String inline(List<Card> cards) {
        final List<String> parts = new ArrayList<>();
        for (final Card c : cards) {
            parts.add(cardLine(c));
        }
        return String.join("; ", parts);
    }

    private static String cardLine(Card c) {
        final StringBuilder sb = new StringBuilder(c.getName().isEmpty() ? "[Face down]" : c.getName());
        try {
            if (c.getManaCost() != null && !c.getManaCost().toString().trim().isEmpty()
                    && !"no cost".equals(c.getManaCost().toString())) {
                sb.append(' ').append(c.getManaCost().toString().trim());
            }
        } catch (final Exception ignored) { }
        if (c.isCreature()) {
            sb.append(' ').append(c.getNetPower()).append('/').append(c.getNetToughness());
        }
        sb.append(" [id ").append(c.getId()).append(']');
        final List<String> flags = new ArrayList<>();
        if (c.isTapped()) {
            flags.add("tapped");
        }
        if (c.isCreature() && c.getDamage() > 0) {
            flags.add(c.getDamage() + " damage marked");
        }
        if (!flags.isEmpty()) {
            sb.append(" (").append(String.join(", ", flags)).append(')');
        }
        return sb.toString();
    }

    private static String oracleAppendix(Game game, Player viewer) {
        final Set<String> seen = new LinkedHashSet<>();
        final List<String> entries = new ArrayList<>();
        for (final Player p : game.getPlayers()) {
            for (final ZoneType zt : new ZoneType[] { ZoneType.Hand, ZoneType.Battlefield,
                    ZoneType.Graveyard, ZoneType.Exile, ZoneType.Command }) {
                for (final Card c : visibleCards(p, zt, viewer)) {
                    final String name = c.getName();
                    if (name.isEmpty() || c.isBasicLand() || !seen.add(name)) {
                        continue;
                    }
                    try {
                        final CardRules rules = c.getRules();
                        if (rules == null) {
                            continue;
                        }
                        final String head = String.valueOf(rules.getType())
                                + (rules.getManaCost() != null
                                   && !"no cost".equals(String.valueOf(rules.getManaCost()))
                                   ? " — " + rules.getManaCost() : "");
                        final String text = String.valueOf(rules.getOracleText())
                                .replace("\n", " | ").trim();
                        entries.add("- " + name + ": " + head + (text.isEmpty() ? "" : " | " + text));
                    } catch (final Exception ignored) { }
                }
            }
        }
        if (entries.isEmpty()) {
            return "";
        }
        return "Card reference:\n" + String.join("\n", entries);
    }

    // ------------------------------------------------------------------
    // Log
    // ------------------------------------------------------------------

    public static String renderLog(Game game, int last) {
        try {
            final List<GameLogEntry> entries =
                    new ArrayList<>(game.getGameLog().getLogEntries(null)); // newest first
            final List<String> lines = new ArrayList<>();
            for (int i = 0; i < entries.size() && i < last; i++) {
                lines.add("  " + entries.get(i).toString());
            }
            if (lines.isEmpty()) {
                return "";
            }
            Collections.reverse(lines);
            return "Recent events (oldest first):\n" + String.join("\n", lines);
        } catch (final Exception e) {
            return "";
        }
    }

    // ------------------------------------------------------------------
    // Decision
    // ------------------------------------------------------------------

    public static String renderDecision(DecisionRequest d) {
        final List<String> lines = new ArrayList<>();
        lines.add("DECISION (" + d.getType() + ") for player " + d.getPlayerId() + ":");
        if (!d.getRejectionReason().isEmpty()) {
            lines.add("!! YOUR PREVIOUS ANSWER WAS REJECTED (attempt " + d.getAttempt()
                    + "): " + d.getRejectionReason());
        }
        lines.add(d.getPrompt());
        if (!d.getSourceName().isEmpty()) {
            lines.add("Source: " + d.getSourceName());
        }
        if (d.getMin() != 0 || d.getMax() != 0) {
            lines.add("Select " + d.getMin() + ".." + d.getMax()
                    + (d.isOptional() ? " (optional)" : ""));
        }
        if (!d.getOptions().isEmpty()) {
            lines.add("Options:");
            for (final Option o : d.getOptions()) {
                lines.add("  " + o.getIndex() + ") " + o.getLabel()
                        + (o.getGameId() >= 0 ? " [id " + o.getGameId() + "]" : "")
                        + (o.getZone().isEmpty() ? "" : " (" + o.getZone() + ")"));
            }
        } else {
            lines.add("(The legal options are hidden — propose by card id or name; "
                    + "illegal proposals will be rejected with an explanation.)");
        }
        if (!d.getExtraOptions().isEmpty()) {
            lines.add("Second list (defenders/attackers):");
            for (final Option o : d.getExtraOptions()) {
                lines.add("  " + o.getIndex() + ") " + o.getLabel()
                        + (o.getGameId() >= 0 ? " [id " + o.getGameId() + "]" : ""));
            }
        }
        lines.add("Answer with:  " + answerHint(d.getType()));
        return String.join("\n", lines);
    }

    private static String answerHint(String type) {
        switch (type) {
        case "priority":
            return "ACTION: play <card id or name>   — or —   ACTION: pass";
        case "target":
            return "ACTION: choose <id or name>[; <id or name>...]   (ACTION: pass cancels/declines)";
        case "declare_attackers":
            return "ACTION: pairs <attacker id/name> -> <defender id/name>[; ...]   (ACTION: pass = no attacks)";
        case "declare_blockers":
            return "ACTION: pairs <blocker id/name> -> <attacker id/name>[; ...]   (ACTION: pass = no blocks)";
        case "assign_damage":
            return "ACTION: pairs <blocker id/name> -> <amount>[; ...]";
        case "divide_shield":
            return "ACTION: pairs <option> -> <amount>[; ...]";
        case "mana_combo":
            return "ACTION: pairs <color> -> <amount>[; ...]";
        case "mulligan":
            return "ACTION: yes  (keep)   — or —   ACTION: no  (mulligan)";
        case "confirm":
            return "ACTION: yes   — or —   ACTION: no";
        case "choose_number":
            return "ACTION: number <n>";
        case "choose_card_name":
            return "ACTION: text <exact card name>   (or ACTION: choose <option> when options are listed)";
        case "pay_mana":
            return "ACTION: choose Auto   — or —   ACTION: choose <source id/name>[; ...]";
        default:
            return "ACTION: choose <id or name>[; ...]   (ACTION: pass declines when the choice is optional)";
        }
    }
}
