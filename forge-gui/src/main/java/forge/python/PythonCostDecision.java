package forge.python;

import forge.ai.AiCostDecision;
import forge.card.mana.ManaCost;
import forge.game.card.CardCollection;
import forge.game.card.CardLists;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostExile;
import forge.game.cost.CostPartMana;
import forge.game.cost.CostSacrifice;
import forge.game.cost.PaymentDecision;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.zone.ZoneType;

/**
 * Cost payment with every manual choice routed to Python.
 *
 * <p>Overrides the cost parts a player chooses by hand — <b>sacrifice</b>,
 * <b>discard</b> and <b>exile</b> — and asks the orchestrator (an empty answer
 * cancels the payment, rolling the spell back, exactly like cancelling in the
 * client; the AI is never consulted). The mana part hooks the manual/auto mana
 * choice. Deterministic variants (pay-from-source, "All", random, from the top
 * of the library) have no choice to make and use the stock behaviour.</p>
 */
public class PythonCostDecision extends AiCostDecision {
    private final PlayerControllerBridge bridge;

    public PythonCostDecision(PlayerControllerBridge bridge, Player ai, SpellAbility sa, boolean effect) {
        super(ai, sa, effect);
        this.bridge = bridge;
    }

    @Override
    public PaymentDecision visit(final CostPartMana cost) {
        // Manual/auto mana: optionally pre-tap chosen sources into the pool;
        // the auto payer then consumes floating mana first. Skip when there is
        // nothing to pay ({0} costs).
        final ManaCost mc = cost.getManaCostFor(ability);
        if (mc != null && (mc.getCMC() > 0 || mc.countX() > 0)) {
            bridge.maybeManualManaPreTap(ability, String.valueOf(mc));
        }
        return super.visit(cost);
    }

    @Override
    public PaymentDecision visit(final CostSacrifice cost) {
        if (!bridge.costChannelActive()
                || cost.payCostFromSource()
                || "OriginalHost".equals(cost.getType())
                || "All".equals(cost.getAmount())) {
            return super.visit(cost);
        }
        final int c = cost.getAbilityAmount(ability);
        final CardCollection valid = CardLists.getValidCards(
                player.getCardsIn(ZoneType.Battlefield), cost.getType().split(";"), player, source, ability);
        if (valid.size() < c) {
            return null; // cannot pay
        }
        final CardCollection chosen = bridge.chooseCostCards("cost_sacrifice",
                "Sacrifice " + c + " as a cost of " + source.getName(), valid, c, source);
        return chosen == null ? null : PaymentDecision.card(chosen);
    }

    @Override
    public PaymentDecision visit(final CostDiscard cost) {
        final String type = cost.getType();
        if (!bridge.costChannelActive()
                || cost.payCostFromSource()
                || "LastDrawn".equals(type) || "Hand".equals(type) || "Random".equals(type)
                || type.contains("WithSameName") || type.contains("WithDifferentNames")) {
            return super.visit(cost);
        }
        final int c = cost.getAbilityAmount(ability);
        final CardCollection valid = CardLists.getValidCards(
                player.getCardsIn(ZoneType.Hand), type.split(";"), player, source, ability);
        if (valid.size() < c) {
            return null; // cannot pay
        }
        final CardCollection chosen = bridge.chooseCostCards("cost_discard",
                "Discard " + c + " as a cost of " + source.getName(), valid, c, source);
        return chosen == null ? null : PaymentDecision.card(chosen);
    }

    @Override
    public PaymentDecision visit(final CostExile cost) {
        final String type = cost.getType();
        if (!bridge.costChannelActive()
                || cost.payCostFromSource()
                || "All".equals(type) || type.contains("FromTopGrave") || type.contains("withTotalCMCGE")
                || cost.getFrom() == null || cost.getFrom().size() != 1) {
            return super.visit(cost);
        }
        final ZoneType from = cost.getFrom().get(0);
        if (from.equals(ZoneType.Library)) {
            return super.visit(cost); // from the top of the library: forced order, no choice
        }
        final int c = cost.getAbilityAmount(ability);
        final CardCollection valid = CardLists.getValidCards(
                player.getCardsIn(from), type.split(";"), player, source, ability);
        if (valid.size() < c) {
            return null; // cannot pay
        }
        final CardCollection chosen = bridge.chooseCostCards("cost_exile",
                "Exile " + c + " from " + from + " as a cost of " + source.getName(), valid, c, source);
        return chosen == null ? null : PaymentDecision.card(chosen);
    }
}
