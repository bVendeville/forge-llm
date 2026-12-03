package forge.python;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.function.Predicate;

import com.google.common.collect.ListMultimap;

import forge.LobbyPlayer;
import forge.StaticData;
import forge.ai.AiCostDecision;
import forge.ai.ComputerUtil;
import forge.ai.ComputerUtilMana;
import forge.ai.PlayerControllerAi;
import forge.card.ColorSet;
import forge.card.ICardFace;
import forge.card.MagicColor;
import forge.card.mana.ManaCost;
import forge.card.mana.ManaCostShard;
import forge.game.Game;
import forge.game.GameActionUtil;
import forge.game.GameEntity;
import forge.game.GameObject;
import forge.game.PlanarDice;
import forge.game.ability.AbilityUtils;
import forge.game.ability.ApiType;
import forge.game.ability.effects.CharmEffect;
import forge.game.ability.effects.RollDiceEffect;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardCollectionView;
import forge.game.card.CardView;
import forge.game.card.CardState;
import forge.game.card.CounterType;
import forge.game.combat.Combat;
import forge.game.combat.CombatUtil;
import forge.game.cost.Cost;
import forge.game.cost.CostPart;
import forge.game.cost.CostPartMana;
import forge.game.cost.CostPayment;
import forge.game.keyword.Keyword;
import forge.game.keyword.KeywordInterface;
import forge.game.mana.Mana;
import forge.game.mana.ManaConversionMatrix;
import forge.game.mana.ManaCostBeingPaid;
import forge.game.player.DelayedReveal;
import forge.game.card.sticker.Sticker;
import forge.game.player.Player;
import forge.game.player.PlayerActionConfirmMode;
import forge.game.replacement.ReplacementEffect;
import forge.game.spellability.AbilitySub;
import forge.game.spellability.OptionalCostValue;
import forge.game.spellability.Spell;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.spellability.TargetChoices;
import forge.game.spellability.TargetRestrictions;
import forge.game.staticability.StaticAbility;
import forge.game.trigger.WrappedAbility;
import forge.game.zone.PlayerZone;
import forge.game.zone.Zone;
import forge.game.zone.ZoneType;
import forge.util.ITriggerEvent;
import forge.util.collect.FCollectionView;
import org.apache.commons.lang3.tuple.ImmutablePair;
import org.apache.commons.lang3.tuple.Pair;

/**
 * A player controller whose decisions are all deferred to an external (Python)
 * orchestrator through a {@link DecisionChannel}. The built-in AI makes no
 * choice a real player would face.
 *
 * <p><b>No AI fallback:</b> when the orchestrator's answer is invalid, the
 * engine does not advance and the AI is not consulted. The <em>same</em>
 * decision is re-surfaced with {@link DecisionRequest#getRejectionReason()} and
 * {@link DecisionRequest#getAttempt()} set, and it is the orchestrator's job to
 * decide what to do (re-ask the model, log, escalate, abandon). This loops
 * until a valid answer arrives.</p>
 *
 * <p>The inherited AI is used only for: (a) seats explicitly configured as AI
 * (a {@code null} channel), and (b) mana auto-tapping — mirroring the real
 * game's "auto" button. With {@link #setManaAsk(boolean)} the orchestrator can
 * instead be asked which sources to tap (remaining cost is auto-completed,
 * exactly like pre-tapping lands in the client).</p>
 */
public class PlayerControllerBridge extends PlayerControllerAi {
    private final DecisionChannel channel;
    private boolean autoPassWhenNoPlays = true;
    private boolean manaAsk = false;

    /**
     * Evaluation determinism (null = stock behaviour). When set, every shuffle
     * of this player's library draws from this player's own generator instead of
     * the shared game stream, so the library order depends only on
     * (seed, seat, library contents). An LLM game and its Forge-AI replay then
     * see the same opening hands and the same order after each shuffle, even
     * though the two pilots make different choices in between.
     */
    private Random libraryRandom = null;
    /** Evaluation harness: who takes the first turn, decided by the harness instead of a coin flip and choice. */
    private Player forcedStartingPlayer = null;

    /** Set when a chosen play failed mid-payment; surfaced as the rejection
     *  reason of the next priority decision so the orchestrator sees it. */
    private String pendingPlayFailure = null;
    private int playFailStreak = 0;

    public PlayerControllerBridge(Game game, Player player, LobbyPlayer lp, DecisionChannel channel) {
        super(game, player, lp);
        this.channel = channel;
    }

    public DecisionChannel getChannel() { return channel; }

    /** When true (default), priority is passed automatically if the player has
     *  no legal play other than passing. */
    public void setAutoPassWhenNoPlays(boolean v) { this.autoPassWhenNoPlays = v; }

    /** When true, mana payments first ask which sources to tap ("manual mana");
     *  the remaining cost is auto-completed. Default false (= "auto"). */
    public void setManaAsk(boolean v) { this.manaAsk = v; }

    /** Puzzle mode: marks this seat as the puzzle's solver. Forge's puzzle code
     *  finds the solver via {@link #isGuiPlayer()} (to own the "Puzzle Goal"
     *  effect that enforces the win condition / turn limit). Nothing else in
     *  the engine reads isGuiPlayer, so the flag has no other effect. */
    private boolean puzzleSolver = false;

    public void setPuzzleSolver(boolean v) { this.puzzleSolver = v; }

    @Override
    public boolean isGuiPlayer() { return puzzleSolver || super.isGuiPlayer(); }

    private boolean channelActive() { return channel != null && !channel.isGameOver(); }

    boolean costChannelActive() { return channelActive(); }

    private DecisionResponse ask(DecisionRequest req) { return channel.ask(req, this); }

    /** The seat this controller plays (for out-of-process consumers). */
    public Player getSeatPlayer() { return player; }

    // =====================================================================
    // Validated ask framework: reject -> reason -> re-ask (never the AI)
    // =====================================================================

    private interface RespValidator { String check(DecisionResponse r); }

    private static Card host(final SpellAbility sa) { return sa == null ? null : sa.getHostCard(); }

    private DecisionRequest buildReq(String type, String prompt, List<Option> options, List<Option> extra,
            int min, int max, boolean optional, Card source) {
        return new DecisionRequest(type, player.getId(), prompt == null ? "" : prompt,
                min, max, optional, options, extra, source != null ? source.getId() : -1,
                source != null ? source.getName() : "");
    }

    /** Ask until the validator accepts the answer. A pre-set rejection on the
     *  request (see priority) is preserved for the first ask. */
    private DecisionResponse askValidated(final DecisionRequest req, final RespValidator v) {
        String reason = req.getRejectionReason();
        int attempt = req.getAttempt();
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse r = ask(req);
            if (channel.isGameOver()) {
                return r; // shutting down — accept whatever came back
            }
            final String err = (v == null) ? null : v.check(r);
            if (err == null) {
                return r;
            }
            reason = err;
            attempt++;
        }
    }

    /** Generic index-selection validation. Empty answers are allowed only for
     *  optional decisions (they mean pass/decline/cancel). */
    private static String checkSelection(int[] idx, int optionCount, int min, int max,
            boolean optional, boolean allowRepeat) {
        if (idx.length == 0) {
            return (optional || min == 0) ? null
                    : "an empty answer is not allowed here: select at least " + min + " option(s)";
        }
        final Set<Integer> seen = new HashSet<>();
        for (final int j : idx) {
            if (j < 0 || j >= optionCount) {
                return "option index " + j + " is out of range (valid indices: 0.." + (optionCount - 1) + ")";
            }
            if (!allowRepeat && !seen.add(j)) {
                return "option index " + j + " was selected more than once";
            }
        }
        if (idx.length < min) {
            return "you selected " + idx.length + " option(s) but at least " + min + " is/are required";
        }
        if (idx.length > max) {
            return "you selected " + idx.length + " option(s) but at most " + max + " is/are allowed";
        }
        return null;
    }

    private int[] askSelect(String type, String prompt, final List<Option> options, final int min,
            final int max, final boolean optional, Card source) {
        return askSelect(type, prompt, options, min, max, optional, false, source);
    }

    private int[] askSelect(String type, String prompt, final List<Option> options, final int min,
            final int max, final boolean optional, final boolean allowRepeat, Card source) {
        final DecisionRequest req = buildReq(type, prompt, options, null, min, max, optional, source);
        final DecisionResponse r = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse resp) {
                return checkSelection(resp.getIndices(), options.size(), min, max, optional, allowRepeat);
            }
        });
        return r.getIndices();
    }

    private int askIntInRange(String type, String prompt, final int min, final int max, Card source) {
        final DecisionRequest req = buildReq(type, prompt, new ArrayList<Option>(), null, min, max, false, source);
        final DecisionResponse r = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse resp) {
                final int n = resp.getNumber();
                return (n < min || n > max)
                        ? "number " + n + " is out of range (answer with a number in " + min + ".." + max + ")"
                        : null;
            }
        });
        return Math.max(min, Math.min(max, r.getNumber()));
    }

    private boolean askYesNo(String type, String prompt, Card source) {
        final List<Option> o = new ArrayList<>();
        o.add(new Option(0, "No", "no", -1));
        o.add(new Option(1, "Yes", "yes", -1));
        final DecisionRequest req = buildReq(type, prompt, o, null, 1, 1, false, source);
        final DecisionResponse r = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse resp) {
                final int[] idx = resp.getIndices();
                if (idx.length == 0) {
                    return null; // interpreted via the boolean flag
                }
                return (idx.length == 1 && (idx[0] == 0 || idx[0] == 1)) ? null
                        : "answer with option 0 (No) or 1 (Yes)";
            }
        });
        if (r.getIndices().length > 0) {
            return r.getIndices()[0] == 1;
        }
        return r.getFlag();
    }

    // ---- option builders --------------------------------------------------

    private List<Option> cardOptions(List<? extends Card> xs) {
        final List<Option> o = new ArrayList<>();
        for (int i = 0; i < xs.size(); i++) {
            final Card c = xs.get(i);
            final String zone = (c.getZone() != null) ? c.getZone().getZoneType().name() : "";
            o.add(new Option(i, String.valueOf(c), entityKind(c), c.getId(), zone));
        }
        return o;
    }

    private List<Option> entityOptions(List<? extends GameEntity> xs) {
        final List<Option> o = new ArrayList<>();
        for (int i = 0; i < xs.size(); i++) {
            final GameEntity e = xs.get(i);
            o.add(new Option(i, String.valueOf(e), entityKind(e), e.getId()));
        }
        return o;
    }

    private List<Option> stringOptions(List<String> xs) {
        final List<Option> o = new ArrayList<>();
        for (int i = 0; i < xs.size(); i++) {
            o.add(new Option(i, xs.get(i), "option", -1));
        }
        return o;
    }

    private List<Option> saOptions(List<? extends SpellAbility> sas) {
        final List<Option> o = new ArrayList<>();
        for (int i = 0; i < sas.size(); i++) {
            final SpellAbility s = sas.get(i);
            final Card h = s.getHostCard();
            o.add(new Option(i, describeSa(s), "spell", h != null ? h.getId() : -1));
        }
        return o;
    }

    // ---- mapping helpers --------------------------------------------------

    private static <T> List<T> toList(Iterable<T> xs) {
        final List<T> l = new ArrayList<>();
        if (xs != null) {
            for (final T t : xs) { l.add(t); }
        }
        return l;
    }

    private static List<Card> toCards(Iterable<Card> xs) {
        final List<Card> l = new ArrayList<>();
        if (xs != null) {
            for (final Card c : xs) { l.add(c); }
        }
        return l;
    }

    private static <T> List<T> pick(List<T> list, int[] idx, int max) {
        final List<T> out = new ArrayList<>();
        final Set<Integer> used = new HashSet<>();
        for (final int j : idx) {
            if (j >= 0 && j < list.size() && out.size() < max && used.add(j)) {
                out.add(list.get(j));
            }
        }
        return out;
    }

    private static <T> List<T> orderBy(List<T> list, int[] order) {
        final List<T> out = new ArrayList<>();
        final Set<Integer> used = new HashSet<>();
        for (final int j : order) {
            if (j >= 0 && j < list.size() && used.add(j)) {
                out.add(list.get(j));
            }
        }
        for (int i = 0; i < list.size(); i++) {
            if (!used.contains(i)) { out.add(list.get(i)); }
        }
        return out;
    }

    /** Choose exactly {@code count} cards (validated); with {@code allowCancel},
     *  an empty answer means cancel and {@code null} is returned. */
    private List<Card> askCardsExact(String type, String prompt, List<Card> list, int count,
            boolean allowCancel, Card source) {
        if (list.isEmpty() || count <= 0) {
            return new ArrayList<>();
        }
        final int[] sel = askSelect(type,
                prompt + (allowCancel ? " (an empty answer cancels)" : ""),
                cardOptions(list), count, count, allowCancel, source);
        if (sel.length == 0) {
            return allowCancel ? null : new ArrayList<Card>();
        }
        return pick(list, sel, count);
    }

    /** Choose between min and max cards (validated). */
    private List<Card> askCards(String type, String prompt, List<Card> list, int min, int max,
            boolean optional, Card source) {
        if (list.isEmpty()) {
            return new ArrayList<>();
        }
        final int[] sel = askSelect(type, prompt, cardOptions(list), min, max, optional, source);
        return pick(list, sel, Math.max(min, max));
    }

    // =====================================================================
    // Priority: which spell/ability to play (or pass)
    // =====================================================================

    @Override
    public List<SpellAbility> chooseSpellAbilityToPlay() {
        if (!channelActive()) {
            return super.chooseSpellAbilityToPlay();
        }
        final List<SpellAbility> candidates = enumeratePlayableAbilities();
        if (candidates.isEmpty() && autoPassWhenNoPlays && pendingPlayFailure == null) {
            return null; // nothing to do but pass
        }
        final List<Option> options = new ArrayList<>();
        options.add(new Option(0, "Pass priority", "pass", -1));
        int i = 1;
        for (final SpellAbility sa : candidates) {
            final Card hc = sa.getHostCard();
            final String zone = (hc != null && hc.getZone() != null) ? hc.getZone().getZoneType().name() : "";
            options.add(new Option(i++, describeSa(sa), saKind(sa), hc != null ? hc.getId() : -1, zone));
        }
        final DecisionRequest req = buildReq("priority",
                "You have priority — choose a spell/ability to play, or pass.",
                options, null, 0, 1, true, null);
        if (pendingPlayFailure != null) {
            playFailStreak++;
            req.setRejection(pendingPlayFailure, playFailStreak);
            pendingPlayFailure = null;
        } else {
            playFailStreak = 0;
        }
        final int optionCount = options.size();
        final DecisionResponse resp = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse r) {
                return checkSelection(r.getIndices(), optionCount, 0, 1, true, false);
            }
        });
        final int[] idx = resp.getIndices();
        if (idx.length == 0 || idx[0] == 0) {
            return null; // pass
        }
        final List<SpellAbility> result = new ArrayList<>();
        result.add(candidates.get(idx[0] - 1));
        return result;
    }

    private List<SpellAbility> enumeratePlayableAbilities() {
        final List<SpellAbility> result = new ArrayList<>();
        final Set<String> seen = new HashSet<>();
        final ZoneType[] zones = { ZoneType.Hand, ZoneType.Battlefield, ZoneType.Graveyard,
                ZoneType.Exile, ZoneType.Command, ZoneType.Library };
        for (final ZoneType zt : zones) {
            for (final Card c : player.getCardsIn(zt)) {
                for (final SpellAbility sa : c.getAllPossibleAbilities(player, true)) {
                    if (sa.isManaAbility()) {
                        continue; // mana abilities are used during payment, not as standalone plays
                    }
                    if (!sa.isLandAbility() && !ComputerUtilMana.canPayManaCost(sa, player, 0, false)) {
                        continue; // only surface plays that can actually be paid for
                    }
                    final String key = c.getId() + "|" + sa.toUnsuppressedString();
                    if (seen.add(key)) {
                        result.add(sa);
                    }
                }
            }
        }
        return result;
    }

    @Override
    public boolean playChosenSpellAbility(final SpellAbility sa) {
        if (sa == null) {
            return false;
        }
        if (!channelActive()) {
            return super.playChosenSpellAbility(sa);
        }
        if (sa.isLandAbility()) {
            if (sa.canPlay()) {
                sa.resolve();
            }
            return true;
        }
        return payAndPlay(sa);
    }

    /**
     * Put a chosen spell/ability on the stack with every choice made from
     * Python: modes, X, targets, and manual cost parts via
     * {@link PythonCostDecision}. Mirrors
     * {@code ComputerUtil.handlePlayingSpellAbility} with the AI cost decision
     * swapped out. On failure the spell is rolled back and the reason is
     * surfaced on the next priority decision.
     */
    private boolean payAndPlay(SpellAbility sa) {
        final Game game = getGame();
        final Card source = sa.getHostCard();
        final Zone hz = source.isCopiedSpell() ? null : source.getZone();
        source.setSplitStateToPlayAbility(sa);

        if (sa.isSpell() && !source.isCopiedSpell()) {
            sa = AbilityUtils.addSpliceEffects(sa);
            sa.setHostCard(game.getAction().moveToStack(source, sa));
        }
        if (!sa.isCopied()) {
            sa.resetPaidHash();
            sa.setPaidLife(0);
        }
        sa = GameActionUtil.addExtraKeywordCost(sa);

        boolean ok = true;
        // Modal spells (routed via chooseModeForAbility)
        if (sa.getApi() == ApiType.Charm && !CharmEffect.makeChoices(sa)) {
            ok = false;
            pendingPlayFailure = "no mode was chosen for " + source.getName() + "; the spell was removed";
        }
        if (ok) {
            // X / announced values first (some effects scale targets by X), then targets
            announceValues(sa);
            if (!pythonChooseTargets(sa, true)) {
                ok = false;
                pendingPlayFailure = "the cast of " + source.getName()
                        + " was cancelled during target selection and has been rolled back";
            }
        }
        if (ok) {
            final Cost cost = sa.getPayCosts();
            game.getStack().freezeStack(sa);
            final CostPayment pay = new CostPayment(cost, sa);
            if (pay.payComputerCosts(new PythonCostDecision(this, player, sa, false))) {
                game.getStack().addAndUnfreeze(sa);
                return true;
            }
            ok = false;
            if (pendingPlayFailure == null) {
                pendingPlayFailure = "the costs of " + source.getName()
                        + " could not be paid (or payment was cancelled); the play was rolled back";
            }
        }
        // roll the spell back off the stack
        sa.setSkip(true);
        if (hz != null && hz.is(ZoneType.Stack)) {
            final Card c = game.getAction().moveTo(hz.getZoneType(), source, null, null);
            for (final SpellAbility csa : c.getSpellAbilities()) {
                csa.setSkip(true);
            }
        }
        return false;
    }

    /** Announce X (and other "Announce" variables) from Python. X is bounded by
     *  what the player can actually pay, so the auto-mana step never fails. */
    private void announceValues(final SpellAbility sa) {
        if (!channelActive()) {
            return;
        }
        final Card card = sa.getHostCard();
        final String announce = sa.getParam("Announce");
        if (announce != null) {
            for (final String aVar : announce.split(",")) {
                final String v = aVar.trim();
                if ("X".equalsIgnoreCase(v)) {
                    sa.setXManaCostPaid(askAffordableX(sa));
                } else {
                    final int val = askIntInRange("choose_number",
                            "Choose " + v + " for " + card.getName(), 0, 99, card);
                    sa.setSVar(v, Integer.toString(val));
                    card.setSVar(v, Integer.toString(val));
                }
            }
            return;
        }
        final Cost cost = sa.getPayCosts();
        final boolean xInCost = (cost != null && cost.hasXInAnyCostPart())
                || (sa.isSpell() && card.getManaCost() != null && card.getManaCost().countX() > 0);
        if (xInCost) {
            sa.setXManaCostPaid(askAffordableX(sa));
        }
    }

    private int askAffordableX(final SpellAbility sa) {
        final Integer saved = sa.getXManaCostPaid();
        int maxX = 0;
        for (int x = 1; x <= 20; x++) {
            sa.setXManaCostPaid(x);
            if (ComputerUtilMana.canPayManaCost(sa, player, 0, false)) {
                maxX = x;
            } else {
                break;
            }
        }
        sa.setXManaCostPaid(saved);
        return askIntInRange("choose_number",
                "Choose X for " + sa.getHostCard().getName() + " (0.." + maxX + " affordable)",
                0, maxX, sa.getHostCard());
    }

    // =====================================================================
    // Mana: "auto" by default, manual pre-tap when manaAsk is on
    // =====================================================================

    /** If manual mana is enabled, ask which sources to tap before the auto
     *  payer runs; produced mana goes to the pool and is consumed first, so
     *  this mirrors pre-tapping lands in the real client. */
    void maybeManualManaPreTap(final SpellAbility sa, final String costDesc) {
        if (!channelActive() || !manaAsk) {
            return;
        }
        final List<Card> sources = new ArrayList<>();
        for (final Card c : player.getCardsIn(ZoneType.Battlefield)) {
            if (!c.isTapped() && !toList(c.getManaAbilities()).isEmpty()) {
                sources.add(c);
            }
        }
        if (sources.isEmpty()) {
            return;
        }
        final List<Option> opts = new ArrayList<>();
        opts.add(new Option(0, "Auto — let the engine tap sources", "auto", -1));
        for (int i = 0; i < sources.size(); i++) {
            final Card c = sources.get(i);
            opts.add(new Option(i + 1, String.valueOf(c), entityKind(c), c.getId(), "Battlefield"));
        }
        final Card hc = host(sa);
        final DecisionRequest req = buildReq("pay_mana",
                "Pay " + costDesc + (hc != null ? " for " + hc.getName() : "")
                        + ": choose specific sources to tap now (any remaining cost is auto-paid), or Auto.",
                opts, null, 0, sources.size(), true, hc);
        final int optionCount = opts.size();
        final DecisionResponse r = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse resp) {
                final String base = checkSelection(resp.getIndices(), optionCount, 0, optionCount, true, false);
                if (base != null) {
                    return base;
                }
                boolean auto = false, src = false;
                for (final int j : resp.getIndices()) {
                    if (j == 0) { auto = true; } else { src = true; }
                }
                return (auto && src) ? "option 0 (Auto) cannot be combined with specific sources" : null;
            }
        });
        for (final int j : r.getIndices()) {
            if (j >= 1 && j - 1 < sources.size()) {
                tapSourceForMana(sources.get(j - 1));
            }
        }
    }

    private void tapSourceForMana(final Card src) {
        final List<SpellAbility> usable = new ArrayList<>();
        for (final SpellAbility ma : src.getManaAbilities()) {
            ma.setActivatingPlayer(player);
            if (ma.canPlay()) {
                usable.add(ma);
            }
        }
        if (usable.isEmpty()) {
            return;
        }
        SpellAbility chosen = usable.get(0);
        if (usable.size() > 1) {
            final int[] sel = askSelect("choose_ability",
                    "Choose which mana ability of " + src.getName() + " to use",
                    saOptions(usable), 1, 1, false, src);
            chosen = usable.get(sel[0]);
        }
        final CostPayment pay = new CostPayment(chosen.getPayCosts(), chosen);
        if (pay.payComputerCosts(new AiCostDecision(player, chosen, false))) {
            AbilityUtils.resolve(chosen); // mana goes to the pool
        }
    }

    @Override
    public boolean payManaCost(final ManaCost toPay, final CostPartMana costPartMana, final SpellAbility sa,
            final String prompt, final ManaConversionMatrix matrix, final boolean effect) {
        maybeManualManaPreTap(sa, String.valueOf(toPay));
        return super.payManaCost(toPay, costPartMana, sa, prompt, matrix, effect);
    }

    // =====================================================================
    // Targeting
    // =====================================================================

    @Override
    public boolean chooseTargetsFor(final SpellAbility ability) {
        if (channelActive() && ability != null && ability.usesTargeting()) {
            return pythonChooseTargets(ability, false);
        }
        return super.chooseTargetsFor(ability);
    }

    /** Choose targets for the whole sub-ability chain. With {@code allowCancel},
     *  an empty answer on a mandatory selection cancels (returns false). */
    private boolean pythonChooseTargets(final SpellAbility ability, final boolean allowCancel) {
        SpellAbility sa = ability;
        while (sa != null) {
            if (sa.usesTargeting() && !pythonChooseTargetsForOne(sa, allowCancel)) {
                return false;
            }
            sa = sa.getSubAbility();
        }
        return true;
    }

    private boolean pythonChooseTargetsForOne(final SpellAbility sa, final boolean allowCancel) {
        final TargetRestrictions tgt = sa.getTargetRestrictions();
        final Card hc = sa.getHostCard();
        sa.resetTargets();
        // NB: the boolean overload means "onlyNonCard" in current Forge — use
        // the plain form to get every legal candidate (players AND cards).
        final List<GameEntity> candidates = tgt.getAllCandidates(sa);
        final int min = tgt.getMinTargets(hc, sa);
        final int max = tgt.getMaxTargets(hc, sa);
        if (candidates.isEmpty()) {
            return min == 0;
        }
        final DecisionRequest req = buildReq("target",
                "Choose target(s) for " + (hc != null ? hc.getName() : "ability")
                        + (allowCancel && min > 0 ? " (an empty answer cancels the spell)" : ""),
                entityOptions(candidates), null, min, max, allowCancel || min == 0, hc);
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return sa.isTargetNumberValid();
            }
            final int[] idx = resp.getIndices();
            if (idx.length == 0) {
                if (min == 0) {
                    return true; // legitimately no targets
                }
                if (allowCancel) {
                    return false; // cancel the cast
                }
                reason = "this selection is mandatory: choose " + min + ".." + max + " target(s)";
                attempt++;
                continue;
            }
            reason = checkSelection(idx, candidates.size(), min, max, false, false);
            if (reason == null) {
                sa.resetTargets();
                for (final int j : idx) {
                    sa.getTargets().add(candidates.get(j));
                }
                if (sa.isTargetNumberValid()) {
                    return true;
                }
                reason = "the engine rejected this target combination for " + (hc != null ? hc.getName() : "the ability");
            }
            attempt++;
        }
    }

    @Override
    public Pair<SpellAbilityStackInstance, GameObject> chooseTarget(final SpellAbility sa,
            final List<Pair<SpellAbilityStackInstance, GameObject>> allTargets) {
        if (!channelActive() || allTargets.isEmpty()) {
            return super.chooseTarget(sa, allTargets);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < allTargets.size(); i++) {
            final GameObject go = allTargets.get(i).getRight();
            final int gid = (go instanceof GameEntity) ? ((GameEntity) go).getId() : -1;
            opts.add(new Option(i, String.valueOf(go), "target", gid));
        }
        final int[] sel = askSelect("target", "Choose a target", opts, 1, 1, false, host(sa));
        return allTargets.get(sel[0]);
    }

    @Override
    public TargetChoices chooseNewTargetsFor(final SpellAbility ability, final Predicate<GameObject> filter,
            final boolean optional) {
        if (!channelActive() || !ability.usesTargeting()) {
            return super.chooseNewTargetsFor(ability, filter, optional);
        }
        final TargetRestrictions tgt = ability.getTargetRestrictions();
        final Card hc = ability.getHostCard();
        final List<GameEntity> candidates = tgt.getAllCandidates(ability);
        if (filter != null) {
            candidates.removeIf(e -> !filter.test(e));
        }
        if (candidates.isEmpty()) {
            return optional ? null : super.chooseNewTargetsFor(ability, filter, optional);
        }
        final int min = tgt.getMinTargets(hc, ability);
        final int max = tgt.getMaxTargets(hc, ability);
        final int[] sel = askSelect("target",
                "Choose new target(s) for " + (hc != null ? hc.getName() : "the ability"),
                entityOptions(candidates), optional ? 0 : Math.max(min, 1), Math.max(max, 1), optional, hc);
        if (sel.length == 0) {
            return null;
        }
        ability.resetTargets();
        for (final int j : sel) {
            ability.getTargets().add(candidates.get(j));
        }
        return ability.getTargets();
    }

    // =====================================================================
    // Triggers & simultaneous abilities (targeting routed to Python)
    // =====================================================================

    @Override
    public boolean playTrigger(final Card host, final WrappedAbility wrapperAbility, final boolean isMandatory) {
        if (!channelActive()) {
            return super.playTrigger(host, wrapperAbility, isMandatory);
        }
        if (!prepareSaForPlay(host, wrapperAbility)) {
            return false;
        }
        return ComputerUtil.playNoStack(wrapperAbility.getActivatingPlayer(), wrapperAbility, getGame(), true);
    }

    @Override
    public void orderAndPlaySimultaneousSa(final List<SpellAbility> activePlayerSAs) {
        if (!channelActive()) {
            super.orderAndPlaySimultaneousSa(activePlayerSAs);
            return;
        }
        List<SpellAbility> ordered = new ArrayList<>(activePlayerSAs);
        if (ordered.size() > 1) {
            final int[] order = askSelect("order",
                    "Order these simultaneous abilities (first goes on the stack first and resolves LAST).",
                    saOptions(ordered), ordered.size(), ordered.size(), false, null);
            ordered = orderBy(ordered, order);
        }
        for (final SpellAbility sa : ordered) {
            final boolean needsTargets = !sa.isCopied() || sa.isMayChooseNewTargets();
            if (needsTargets && !prepareSaForPlay(sa.getHostCard(), sa)) {
                continue;
            }
            if (sa.isCopied() && sa.isSpell() && !sa.getHostCard().isInZone(ZoneType.Stack)) {
                sa.setHostCard(getGame().getAction().moveToStack(sa.getHostCard(), sa));
            }
            ComputerUtil.playStack(sa, player, getGame());
        }
    }

    /** Modes + targeting for a trigger-like ability, all from Python. */
    private boolean prepareSaForPlay(final Card host, final SpellAbility ability) {
        SpellAbility sa = ability;
        if (sa.getApi() == ApiType.Charm) {
            if (!CharmEffect.makeChoices(sa)) {
                return false;
            }
            if (sa.hasParam("Random")) {
                sa = sa.getSubAbility();
                if (sa == null) {
                    return true;
                }
            }
        }
        if (sa.hasParam("TargetingPlayer")) {
            final Player targetingPlayer = AbilityUtils.getDefinedPlayers(host,
                    sa.getParam("TargetingPlayer"), sa).get(0);
            sa.setTargetingPlayer(targetingPlayer);
            return targetingPlayer.getController().chooseTargetsFor(sa);
        }
        return pythonChooseTargets(ability, false);
    }

    @Override
    public boolean playSaFromPlayEffect(final SpellAbility tgtSA) {
        if (!channelActive()) {
            return super.playSaFromPlayEffect(tgtSA);
        }
        final boolean optional = !tgtSA.getPayCosts().isMandatory();
        final Card hc = host(tgtSA);
        if (optional && !askYesNo("confirm",
                "Play " + (hc != null ? hc.getName() : "the spell") + " (from an effect)?", hc)) {
            return false;
        }
        if (tgtSA instanceof Spell) {
            return payAndPlay(tgtSA);
        }
        return true;
    }

    // =====================================================================
    // Combat
    // =====================================================================

    @Override
    public void declareAttackers(final Player attacker, final Combat combat) {
        if (!channelActive()) {
            super.declareAttackers(attacker, combat);
            return;
        }
        final List<GameEntity> defenders = new ArrayList<>(combat.getDefenders());
        final List<Card> possible = new ArrayList<>();
        for (final Card c : attacker.getCreaturesInPlay()) {
            for (final GameEntity def : defenders) {
                if (CombatUtil.canAttack(c, def)) {
                    possible.add(c);
                    break;
                }
            }
        }
        if (possible.isEmpty() || defenders.isEmpty()) {
            return;
        }
        final List<Option> atkOptions = new ArrayList<>();
        for (int i = 0; i < possible.size(); i++) {
            atkOptions.add(new Option(i, String.valueOf(possible.get(i)), "attacker",
                    possible.get(i).getId(), "Battlefield"));
        }
        final List<Option> defOptions = new ArrayList<>();
        for (int i = 0; i < defenders.size(); i++) {
            final GameEntity d = defenders.get(i);
            defOptions.add(new Option(i, String.valueOf(d), entityKind(d), d.getId()));
        }
        final DecisionRequest req = buildReq("declare_attackers",
                "Declare attackers as (attacker, defender) index pairs.",
                atkOptions, defOptions, 0, possible.size(), true, null);
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return;
            }
            reason = null;
            final int[] pairs = resp.getPairs();
            final List<Card> added = new ArrayList<>();
            if (pairs.length % 2 != 0) {
                reason = "pairs must come in (attacker, defender) index pairs — even length required";
            } else {
                final Set<Integer> usedAttackers = new HashSet<>();
                for (int k = 0; reason == null && k + 1 < pairs.length; k += 2) {
                    final int ai = pairs[k];
                    final int di = pairs[k + 1];
                    if (ai < 0 || ai >= possible.size()) {
                        reason = "attacker index " + ai + " is out of range (0.." + (possible.size() - 1) + ")";
                    } else if (di < 0 || di >= defenders.size()) {
                        reason = "defender index " + di + " is out of range (0.." + (defenders.size() - 1) + ")";
                    } else if (!usedAttackers.add(ai)) {
                        reason = "attacker index " + ai + " was assigned more than once";
                    } else if (!CombatUtil.canAttack(possible.get(ai), defenders.get(di))) {
                        reason = possible.get(ai) + " cannot attack " + defenders.get(di);
                    }
                }
                if (reason == null) {
                    for (int k = 0; k + 1 < pairs.length; k += 2) {
                        final Card c = possible.get(pairs[k]);
                        combat.addAttacker(c, defenders.get(pairs[k + 1]));
                        added.add(c);
                    }
                    if (!CombatUtil.validateAttackers(combat)) {
                        for (final Card c : added) {
                            combat.removeFromCombat(c);
                        }
                        reason = "this attack declaration violates the rules (e.g. a creature that must attack is not attacking, or an attack restriction is broken)";
                    }
                }
            }
            if (reason == null) {
                return;
            }
            attempt++;
        }
    }

    @Override
    public void declareBlockers(final Player defender, final Combat combat) {
        if (!channelActive()) {
            super.declareBlockers(defender, combat);
            return;
        }
        final List<Card> attackers = new ArrayList<>(combat.getAttackers());
        final List<Card> possible = new ArrayList<>();
        for (final Card c : defender.getCreaturesInPlay()) {
            if (CombatUtil.canBlock(c, combat)) {
                possible.add(c);
            }
        }
        if (possible.isEmpty() || attackers.isEmpty()) {
            return;
        }
        final List<Option> blkOptions = new ArrayList<>();
        for (int i = 0; i < possible.size(); i++) {
            blkOptions.add(new Option(i, String.valueOf(possible.get(i)), "blocker",
                    possible.get(i).getId(), "Battlefield"));
        }
        final List<Option> atkOptions = new ArrayList<>();
        for (int i = 0; i < attackers.size(); i++) {
            atkOptions.add(new Option(i, String.valueOf(attackers.get(i)), "attacker",
                    attackers.get(i).getId(), "Battlefield"));
        }
        final DecisionRequest req = buildReq("declare_blockers",
                "Declare blockers as (blocker, attacker) index pairs.",
                blkOptions, atkOptions, 0, possible.size(), true, null);
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return;
            }
            reason = null;
            final int[] pairs = resp.getPairs();
            final List<Card> added = new ArrayList<>();
            if (pairs.length % 2 != 0) {
                reason = "pairs must come in (blocker, attacker) index pairs — even length required";
            } else {
                for (int k = 0; reason == null && k + 1 < pairs.length; k += 2) {
                    final int bi = pairs[k];
                    final int ai = pairs[k + 1];
                    if (bi < 0 || bi >= possible.size()) {
                        reason = "blocker index " + bi + " is out of range (0.." + (possible.size() - 1) + ")";
                    } else if (ai < 0 || ai >= attackers.size()) {
                        reason = "attacker index " + ai + " is out of range (0.." + (attackers.size() - 1) + ")";
                    } else if (!CombatUtil.canBlock(attackers.get(ai), possible.get(bi), combat)) {
                        reason = possible.get(bi) + " cannot block " + attackers.get(ai);
                    } else {
                        combat.addBlocker(attackers.get(ai), possible.get(bi));
                        added.add(possible.get(bi));
                    }
                }
                if (reason == null) {
                    final String err = CombatUtil.validateBlocks(combat, defender);
                    if (err != null) {
                        reason = err.trim();
                    }
                }
            }
            if (reason == null) {
                return;
            }
            for (final Card c : added) {
                combat.removeFromCombat(c);
            }
            attempt++;
        }
    }

    @Override
    public CardCollection orderBlockers(final Card attacker, final CardCollection blockers) {
        if (!channelActive() || blockers.size() <= 1) {
            return super.orderBlockers(attacker, blockers);
        }
        final List<Card> list = toCards(blockers);
        final int[] order = askSelect("order",
                "Order the blockers of " + attacker.getName() + " (damage assignment order, first hit first)",
                cardOptions(list), list.size(), list.size(), false, attacker);
        return new CardCollection(orderBy(list, order));
    }

    @Override
    public CardCollection orderBlocker(final Card attacker, final Card blocker, final CardCollection oldBlockers) {
        if (!channelActive() || oldBlockers.isEmpty()) {
            return super.orderBlocker(attacker, blocker, oldBlockers);
        }
        final int pos = askIntInRange("choose_number",
                "Insert " + blocker.getName() + " into the damage order of " + attacker.getName()
                        + " (0 = first, " + oldBlockers.size() + " = last)",
                0, oldBlockers.size(), attacker);
        final CardCollection result = new CardCollection(oldBlockers);
        result.add(pos, blocker);
        return result;
    }

    @Override
    public CardCollection orderAttackers(final Card blocker, final CardCollection attackers) {
        if (!channelActive() || attackers.size() <= 1) {
            return super.orderAttackers(blocker, attackers);
        }
        final List<Card> list = toCards(attackers);
        final int[] order = askSelect("order",
                "Order the attackers blocked by " + blocker.getName(),
                cardOptions(list), list.size(), list.size(), false, blocker);
        return new CardCollection(orderBy(list, order));
    }

    @Override
    public Map<Card, Integer> assignCombatDamage(final Card attacker, final CardCollectionView blockers,
            final CardCollectionView remaining, final int damageDealt, final GameEntity defender,
            final boolean overrideOrder) {
        if (!channelActive()) {
            return super.assignCombatDamage(attacker, blockers, remaining, damageDealt, defender, overrideOrder);
        }
        final List<Card> bl = toCards(blockers);
        if (bl.isEmpty()) {
            return super.assignCombatDamage(attacker, blockers, remaining, damageDealt, defender, overrideOrder);
        }
        final boolean trample = attacker.hasKeyword(Keyword.TRAMPLE);
        final DecisionRequest req = buildReq("assign_damage",
                "Assign " + damageDealt + " combat damage from " + attacker.getName()
                        + " among the blockers as (blocker, amount) pairs"
                        + (trample ? "; unassigned damage tramples over" : "") + ".",
                cardOptions(bl), null, damageDealt, damageDealt, false, attacker);
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return super.assignCombatDamage(attacker, blockers, remaining, damageDealt, defender, overrideOrder);
            }
            reason = null;
            final int[] pairs = resp.getPairs();
            final Map<Card, Integer> result = new HashMap<>();
            int assigned = 0;
            if (pairs.length % 2 != 0) {
                reason = "pairs must come in (blocker, amount) pairs — even length required";
            } else {
                for (int k = 0; reason == null && k + 1 < pairs.length; k += 2) {
                    final int idx = pairs[k];
                    final int amt = pairs[k + 1];
                    if (idx < 0 || idx >= bl.size()) {
                        reason = "blocker index " + idx + " is out of range (0.." + (bl.size() - 1) + ")";
                    } else if (amt <= 0) {
                        reason = "damage amounts must be positive";
                    } else {
                        final Card c = bl.get(idx);
                        result.merge(c, amt, Integer::sum);
                        assigned += amt;
                    }
                }
                if (reason == null) {
                    if (assigned > damageDealt) {
                        reason = "you assigned " + assigned + " damage but only " + damageDealt + " is available";
                    } else if (assigned < damageDealt && !trample) {
                        reason = "you assigned " + assigned + " of " + damageDealt
                                + " damage; all of it must be assigned (no trample)";
                    }
                }
            }
            if (reason == null) {
                return result;
            }
            attempt++;
        }
    }

    @Override
    public List<Card> exertAttackers(final List<Card> attackers) {
        if (!channelActive() || attackers.isEmpty()) {
            return super.exertAttackers(attackers);
        }
        final int[] sel = askSelect("choose_cards", "Choose attackers to exert (optional)",
                cardOptions(attackers), 0, attackers.size(), true, null);
        return pick(attackers, sel, attackers.size());
    }

    @Override
    public List<Card> enlistAttackers(final List<Card> attackers) {
        if (!channelActive() || attackers.isEmpty()) {
            return super.enlistAttackers(attackers);
        }
        final int[] sel = askSelect("choose_cards", "Choose creatures to enlist (optional)",
                cardOptions(attackers), 0, attackers.size(), true, null);
        return pick(attackers, sel, attackers.size());
    }

    @Override
    public boolean payCombatCost(final Card card, final Cost cost, final SpellAbility sa, final String prompt) {
        if (!channelActive()) {
            return super.payCombatCost(card, cost, sa, prompt);
        }
        if (!askYesNo("confirm", (prompt != null && !prompt.isEmpty() ? prompt
                : "Pay " + cost.toSimpleString() + " for " + card.getName() + "?"), card)) {
            return false;
        }
        return payCostViaPython(cost, sa);
    }

    // =====================================================================
    // Mulligan
    // =====================================================================

    @Override
    public boolean mulliganKeepHand(final Player firstPlayer, final int cardsToReturn) {
        if (!channelActive()) {
            return super.mulliganKeepHand(firstPlayer, cardsToReturn);
        }
        final List<Option> options = new ArrayList<>();
        options.add(new Option(0, "Mulligan (redraw)", "no", -1));
        options.add(new Option(1, "Keep hand", "yes", -1));
        final int[] idx = askSelect("mulligan",
                "Keep your opening hand? (" + cardsToReturn + " card(s) to bottom if kept)",
                options, 1, 1, false, null);
        return idx[0] == 1;
    }

    @Override
    public CardCollectionView tuckCardsViaMulligan(final CardCollectionView hand0, final int cardsToReturn) {
        if (!channelActive() || cardsToReturn <= 0) {
            return super.tuckCardsViaMulligan(hand0, cardsToReturn);
        }
        final List<Card> hand = toCards(hand0);
        final List<Card> chosen = askCardsExact("choose_cards",
                "London mulligan: choose " + cardsToReturn + " card(s) to put on the bottom of your library",
                hand, Math.min(cardsToReturn, hand.size()), false, null);
        return new CardCollection(chosen);
    }

    @Override
    public PlayerZone chooseStartingHand(final List<PlayerZone> zones) {
        if (!channelActive() || zones.size() <= 1) {
            return super.chooseStartingHand(zones);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < zones.size(); i++) {
            opts.add(new Option(i, "Opening hand option " + (i + 1), "hand", -1));
        }
        final int[] sel = askSelect("choose_entity", "Choose your starting hand", opts, 1, 1, false, null);
        return zones.get(sel[0]);
    }

    @Override
    public List<SpellAbility> chooseSaToActivateFromOpeningHand(final List<SpellAbility> usableFromOpeningHand) {
        if (!channelActive() || usableFromOpeningHand.isEmpty()) {
            return super.chooseSaToActivateFromOpeningHand(usableFromOpeningHand);
        }
        final int[] sel = askSelect("choose_spell",
                "Choose abilities to activate from your opening hand (Leylines, Chancellors, ...)",
                saOptions(usableFromOpeningHand), 0, usableFromOpeningHand.size(), true, null);
        return pick(usableFromOpeningHand, sel, usableFromOpeningHand.size());
    }

    // =====================================================================
    // Modes, X / numbers
    // =====================================================================

    @Override
    public List<AbilitySub> chooseModeForAbility(final SpellAbility sa, final List<AbilitySub> possible,
            final int min, final int num, final boolean allowRepeat) {
        if (!channelActive() || possible.isEmpty()) {
            return super.chooseModeForAbility(sa, possible, min, num, allowRepeat);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < possible.size(); i++) {
            opts.add(new Option(i, String.valueOf(possible.get(i)), "mode", -1));
        }
        final int[] sel = askSelect("choose_mode",
                "Choose mode(s) for " + (host(sa) != null ? host(sa).getName() : "the ability"),
                opts, min, num, min == 0, allowRepeat, host(sa));
        final List<AbilitySub> chosen = new ArrayList<>();
        for (final int j : sel) {
            chosen.add(possible.get(j));
        }
        return chosen;
    }

    @Override
    public Integer announceRequirements(final SpellAbility ability, final int min, final int max,
            final String announce) {
        if (!channelActive() || max < min) {
            return super.announceRequirements(ability, min, max, announce);
        }
        final int hi = (max - min > 999) ? min + 999 : max; // keep the range sane for huge maxima
        return askIntInRange("choose_number",
                "Choose " + announce + " for " + (host(ability) != null ? host(ability).getName() : "the ability"),
                min, hi, host(ability));
    }

    @Override
    public int chooseNumber(final SpellAbility sa, final String title, final int min, final int max) {
        if (!channelActive() || max <= min) {
            return super.chooseNumber(sa, title, min, max);
        }
        return askIntInRange("choose_number",
                (title == null ? "Choose a number" : title) + " (" + min + ".." + max + ")",
                min, max, host(sa));
    }

    @Override
    public int chooseNumber(final SpellAbility sa, final String title, final List<Integer> values,
            final Player relatedPlayer) {
        if (!channelActive() || values.isEmpty()) {
            return super.chooseNumber(sa, title, values, relatedPlayer);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < values.size(); i++) {
            opts.add(new Option(i, String.valueOf(values.get(i)), "number", -1));
        }
        final int[] sel = askSelect("choose_number", title, opts, 1, 1, false, host(sa));
        return values.get(sel[0]);
    }

    @Override
    public int chooseNumberForCostReduction(final SpellAbility sa, final int min, final int max) {
        if (!channelActive() || max <= min) {
            return super.chooseNumberForCostReduction(sa, min, max);
        }
        return askIntInRange("choose_number", "Choose amount for cost reduction", min, max, host(sa));
    }

    @Override
    public int chooseNumberForKeywordCost(final SpellAbility sa, final Cost cost, final KeywordInterface keyword,
            final String prompt, final int max) {
        if (!channelActive() || max <= 0) {
            return super.chooseNumberForKeywordCost(sa, cost, keyword, prompt, max);
        }
        return askIntInRange("choose_number", prompt != null ? prompt : "Choose amount", 0, max, host(sa));
    }

    // =====================================================================
    // Sacrifice / destroy / discard / select cards for effects
    // =====================================================================

    @Override
    public CardCollectionView choosePermanentsToSacrifice(final SpellAbility sa, final int min, final int max,
            final CardCollectionView validTargets, final String message) {
        if (!channelActive() || validTargets.isEmpty()) {
            return super.choosePermanentsToSacrifice(sa, min, max, validTargets, message);
        }
        return new CardCollection(askCards("choose_cards",
                message != null ? message : "Choose permanent(s) to sacrifice",
                toCards(validTargets), min, max, min == 0, host(sa)));
    }

    @Override
    public CardCollectionView choosePermanentsToDestroy(final SpellAbility sa, final int min, final int max,
            final CardCollectionView validTargets, final String message) {
        if (!channelActive() || validTargets.isEmpty()) {
            return super.choosePermanentsToDestroy(sa, min, max, validTargets, message);
        }
        return new CardCollection(askCards("choose_cards",
                message != null ? message : "Choose permanent(s) to destroy",
                toCards(validTargets), min, max, min == 0, host(sa)));
    }

    @Override
    public CardCollectionView chooseCardsForEffect(final CardCollectionView sourceList, final SpellAbility sa,
            final String title, final int min, final int max, final boolean isOptional,
            final Map<String, Object> params) {
        if (!channelActive() || sourceList.isEmpty()) {
            return super.chooseCardsForEffect(sourceList, sa, title, min, max, isOptional, params);
        }
        return new CardCollection(askCards("choose_cards", title != null ? title : "Choose card(s)",
                toCards(sourceList), min, max, isOptional || min == 0, host(sa)));
    }

    @Override
    public CardCollection chooseCardsForEffectMultiple(final Map<String, CardCollection> validMap,
            final SpellAbility sa, final String title, final boolean isOptional) {
        if (!channelActive() || validMap.isEmpty()) {
            return super.chooseCardsForEffectMultiple(validMap, sa, title, isOptional);
        }
        final CardCollection result = new CardCollection();
        for (final Map.Entry<String, CardCollection> e : validMap.entrySet()) {
            if (e.getValue() == null || e.getValue().isEmpty()) {
                continue;
            }
            result.addAll(askCards("choose_cards",
                    (title != null ? title : "Choose") + " — " + e.getKey(),
                    toCards(e.getValue()), isOptional ? 0 : 1, e.getValue().size(), isOptional, host(sa)));
        }
        return result;
    }

    @Override
    public <T extends GameEntity> List<T> chooseEntitiesForEffect(final FCollectionView<T> optionList,
            final int min, final int max, final DelayedReveal delayedReveal, final SpellAbility sa,
            final String title, final Player relatedPlayer, final Map<String, Object> params) {
        if (!channelActive() || optionList == null || optionList.isEmpty()) {
            return super.chooseEntitiesForEffect(optionList, min, max, delayedReveal, sa, title, relatedPlayer, params);
        }
        final List<T> list = toList(optionList);
        final int[] sel = askSelect("choose_cards", title != null ? title : "Choose",
                entityOptions(list), min, max, min == 0, host(sa));
        return pick(list, sel, Math.max(min, max));
    }

    @Override
    public CardCollection chooseCardsToDiscardFrom(final Player playerDiscard, final SpellAbility sa,
            final CardCollection validCards, final int min, final int max,
            final DelayedReveal delayedReveal) {
        if (!channelActive() || validCards.isEmpty()) {
            return super.chooseCardsToDiscardFrom(playerDiscard, sa, validCards, min, max, delayedReveal);
        }
        // Since upstream #12096 the chooser is left out of the effect's reveal (Thoughtseize, Duress, ...)
        // and gets the revealed cards here instead, so name them in the prompt: it is information the
        // chooser legitimately sees, including the cards that cannot be picked.
        String prompt = "Choose card(s) to discard";
        if (delayedReveal != null && !delayedReveal.getCards().isEmpty()) {
            final List<String> names = new ArrayList<>();
            for (final CardView cv : delayedReveal.getCards()) {
                names.add(cv.getName() + " (" + cv.getId() + ")");
            }
            prompt += " (revealed: " + String.join(", ", names) + ")";
        }
        return new CardCollection(askCards("choose_cards", prompt,
                toCards(validCards), min, max, min == 0, host(sa)));
    }

    // ---- stickers (Unfinity; new PlayerController methods in upstream late 2026) ----------

    @Override
    public Sticker chooseSticker(final List<Sticker> options, final Card target, final SpellAbility sa,
            final boolean isOptional) {
        if (!channelActive() || options == null || options.isEmpty()) {
            return super.chooseSticker(options, target, sa, isOptional);
        }
        final List<String> labels = new ArrayList<>();
        for (final Sticker s : options) {
            labels.add(s.getTickets() == 0 ? s.getDescription()
                    : s.getTickets() + " ticket(s) - " + s.getDescription());
        }
        final int[] sel = askSelect("choose_type", "Choose a sticker to put on " + target,
                stringOptions(labels), isOptional ? 0 : 1, 1, isOptional, host(sa));
        return sel.length == 0 ? null : options.get(sel[0]);
    }

    @Override
    public int chooseStickerNamePosition(final Sticker sticker, final Card target) {
        // CR 123.6a: a name sticker goes in a blank, or anywhere between the words of the name
        if (!channelActive() || target.getName() == null || target.getName().isBlank()
                || target.stickerWouldFillBlank()) {
            return super.chooseStickerNamePosition(sticker, target);
        }
        final int words = target.getName().split(" ").length;
        final List<String> names = new ArrayList<>();
        for (int at = 0; at <= words; at++) {
            names.add(Card.addStickerWord(target.getName(), sticker.getWord(), at));
        }
        final int[] sel = askSelect("choose_type", "Where does the sticker word \"" + sticker.getWord()
                + "\" go in the name of " + target + "?", stringOptions(names), 1, 1, false, target);
        return sel[0];
    }

    @Override
    public Card chooseCardToKeepStickers(final CardCollectionView options) {
        if (!channelActive() || options == null || options.isEmpty()) {
            return super.chooseCardToKeepStickers(options);
        }
        final List<Card> list = toCards(options);
        final int[] sel = askSelect("choose_entity", "Choose the permanent that keeps its stickers",
                cardOptions(list), 1, 1, false, null);
        return list.get(sel[0]);
    }

    /** The LLM seat never sideboards with the AI's opponent-deck reading (upstream late 2026). */
    @Override
    public boolean sideboardsByItself() {
        return false;
    }

    @Override
    public CardCollectionView chooseCardsToDiscardToMaximumHandSize(final int numDiscard) {
        if (!channelActive() || numDiscard <= 0) {
            return super.chooseCardsToDiscardToMaximumHandSize(numDiscard);
        }
        final List<Card> hand = toCards(player.getCardsIn(ZoneType.Hand));
        return new CardCollection(askCardsExact("choose_cards",
                "Discard down to maximum hand size: choose " + numDiscard + " card(s)",
                hand, Math.min(numDiscard, hand.size()), false, null));
    }

    @Override
    public CardCollectionView chooseCardsToDiscardUnlessType(final int min, final CardCollectionView hand,
            final String[] unlessTypes, final SpellAbility sa) {
        if (!channelActive() || hand.isEmpty()) {
            return super.chooseCardsToDiscardUnlessType(min, hand, unlessTypes, sa);
        }
        final String types = unlessTypes == null ? "?" : String.join("/", unlessTypes);
        return new CardCollection(askCards("choose_cards",
                "Discard " + min + " card(s) (unless you discard a " + types + ")",
                toCards(hand), min, hand.size(), false, host(sa)));
    }

    @Override
    public CardCollectionView chooseCardsToDelve(final int genericAmount, final CardCollection grave) {
        if (!channelActive() || grave.isEmpty() || genericAmount <= 0) {
            return super.chooseCardsToDelve(genericAmount, grave);
        }
        return new CardCollection(askCards("choose_cards",
                "Delve: exile up to " + genericAmount + " card(s) from your graveyard to reduce the cost",
                toCards(grave), 0, genericAmount, true, null));
    }

    @Override
    public CardCollectionView chooseCardsToRevealFromHand(final int min, final int max,
            final CardCollectionView valid) {
        if (!channelActive() || valid.isEmpty()) {
            return super.chooseCardsToRevealFromHand(min, max, valid);
        }
        return new CardCollection(askCards("choose_cards", "Choose card(s) to reveal from your hand",
                toCards(valid), min, max, min == 0, null));
    }

    @Override
    public List<Card> chooseCardsForSplice(final SpellAbility sa, final List<Card> cards) {
        if (!channelActive() || cards.isEmpty()) {
            return super.chooseCardsForSplice(sa, cards);
        }
        final int[] sel = askSelect("choose_cards", "Choose cards to splice onto " + host(sa).getName(),
                cardOptions(cards), 0, cards.size(), true, host(sa));
        return pick(cards, sel, cards.size());
    }

    @Override
    public Card chooseSingleCardForZoneChange(final ZoneType destination, final List<ZoneType> origin,
            final SpellAbility sa, final CardCollection fetchList, final DelayedReveal delayedReveal,
            final String selectPrompt, final boolean isOptional, final Player decider) {
        if (!channelActive() || fetchList.isEmpty()) {
            return super.chooseSingleCardForZoneChange(destination, origin, sa, fetchList, delayedReveal,
                    selectPrompt, isOptional, decider);
        }
        final List<Card> list = toCards(fetchList);
        final int[] sel = askSelect("choose_cards",
                selectPrompt != null ? selectPrompt : ("Choose a card to move to " + destination),
                cardOptions(list), isOptional ? 0 : 1, 1, isOptional, host(sa));
        if (sel.length == 0) {
            return null;
        }
        return list.get(sel[0]);
    }

    @Override
    public List<Card> chooseCardsForZoneChange(final ZoneType destination, final List<ZoneType> origin,
            final SpellAbility sa, final CardCollection fetchList, final int min, final int max,
            final DelayedReveal delayedReveal, final String selectPrompt, final Player decider) {
        if (!channelActive() || fetchList.isEmpty()) {
            return super.chooseCardsForZoneChange(destination, origin, sa, fetchList, min, max,
                    delayedReveal, selectPrompt, decider);
        }
        return askCards("choose_cards",
                selectPrompt != null ? selectPrompt : ("Choose cards to move to " + destination),
                toCards(fetchList), min, max, min == 0, host(sa));
    }

    // =====================================================================
    // Spells / replacement / static / faces / states / names
    // =====================================================================

    @Override
    public SpellAbility getAbilityToPlay(final Card hostCard, final List<SpellAbility> abilities,
            final ITriggerEvent triggerEvent) {
        if (abilities == null || abilities.isEmpty()) {
            return null;
        }
        if (abilities.size() == 1 || !channelActive()) {
            return abilities.size() == 1 ? abilities.get(0)
                    : super.getAbilityToPlay(hostCard, abilities, triggerEvent);
        }
        final int[] sel = askSelect("choose_ability",
                "Choose which ability of " + (hostCard != null ? hostCard.getName() : "the card") + " to use",
                saOptions(abilities), 1, 1, false, hostCard);
        return abilities.get(sel[0]);
    }

    @Override
    public SpellAbility chooseSingleSpellForEffect(final List<SpellAbility> spells, final SpellAbility sa,
            final String title, final Map<String, Object> params) {
        if (!channelActive() || spells.isEmpty()) {
            return super.chooseSingleSpellForEffect(spells, sa, title, params);
        }
        final int[] sel = askSelect("choose_spell", title != null ? title : "Choose an ability",
                saOptions(spells), 1, 1, false, host(sa));
        return spells.get(sel[0]);
    }

    @Override
    public List<SpellAbility> chooseSpellAbilitiesForEffect(final List<SpellAbility> spells, final SpellAbility sa,
            final String title, final int num, final Map<String, Object> params) {
        if (!channelActive() || spells.isEmpty()) {
            return super.chooseSpellAbilitiesForEffect(spells, sa, title, num, params);
        }
        final int[] sel = askSelect("choose_spell", title != null ? title : "Choose ability(ies)",
                saOptions(spells), 0, num, true, host(sa));
        return pick(spells, sel, num);
    }

    @Override
    public ReplacementEffect chooseSingleReplacementEffect(final List<ReplacementEffect> possibleReplacers) {
        if (!channelActive() || possibleReplacers.size() <= 1) {
            return super.chooseSingleReplacementEffect(possibleReplacers);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < possibleReplacers.size(); i++) {
            opts.add(new Option(i, String.valueOf(possibleReplacers.get(i)), "replacement", -1));
        }
        final int[] sel = askSelect("choose_spell",
                "Choose which replacement effect to apply first", opts, 1, 1, false, null);
        return possibleReplacers.get(sel[0]);
    }

    @Override
    public StaticAbility chooseSingleStaticAbility(final List<StaticAbility> possibleStatics) {
        if (!channelActive() || possibleStatics.size() <= 1) {
            return super.chooseSingleStaticAbility(possibleStatics);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < possibleStatics.size(); i++) {
            opts.add(new Option(i, String.valueOf(possibleStatics.get(i)), "static", -1));
        }
        final int[] sel = askSelect("choose_spell", "Choose a static ability to apply",
                opts, 1, 1, false, null);
        return possibleStatics.get(sel[0]);
    }

    @Override
    public ICardFace chooseSingleCardFace(final SpellAbility sa, final List<ICardFace> faces, final String message) {
        if (!channelActive() || faces.isEmpty()) {
            return super.chooseSingleCardFace(sa, faces, message);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < faces.size(); i++) {
            opts.add(new Option(i, String.valueOf(faces.get(i)), "face", -1));
        }
        final int[] sel = askSelect("choose_entity", message, opts, 1, 1, false, host(sa));
        return faces.get(sel[0]);
    }

    @Override
    public ICardFace chooseSingleCardFace(final SpellAbility sa, final String message,
            final Predicate<ICardFace> cpp, final String name) {
        if (!channelActive()) {
            return super.chooseSingleCardFace(sa, message, cpp, name);
        }
        final String answer = askCardNameText(message, cpp, name, host(sa));
        return StaticData.instance().getCommonCards().getFaceByName(answer);
    }

    @Override
    public String chooseCardName(final SpellAbility sa, final List<ICardFace> faces, final String message) {
        if (!channelActive() || faces.isEmpty()) {
            return super.chooseCardName(sa, faces, message);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < faces.size(); i++) {
            opts.add(new Option(i, String.valueOf(faces.get(i)), "face", -1));
        }
        final int[] sel = askSelect("choose_card_name", message, opts, 1, 1, false, host(sa));
        return String.valueOf(faces.get(sel[0]));
    }

    @Override
    public String chooseCardName(final SpellAbility sa, final Predicate<ICardFace> cpp, final String valid,
            final String message) {
        if (!channelActive()) {
            return super.chooseCardName(sa, cpp, valid, message);
        }
        return askCardNameText(message, cpp, valid, host(sa));
    }

    /** Free-text card naming, validated against the card database (and an
     *  optional predicate) with reject-and-re-ask on bad names. */
    private String askCardNameText(final String message, final Predicate<ICardFace> cpp,
            final String requirement, final Card source) {
        final DecisionRequest req = buildReq("choose_card_name",
                (message != null ? message : "Name a card") + " — answer with the exact card name as text",
                new ArrayList<Option>(), null, 0, 0, false, source);
        final DecisionResponse r = askValidated(req, new RespValidator() {
            @Override public String check(DecisionResponse resp) {
                final String t = resp.getText();
                if (t == null || t.isEmpty()) {
                    return "answer with a card name in the text field";
                }
                final ICardFace face = StaticData.instance().getCommonCards().getFaceByName(t);
                if (face == null) {
                    return "unknown card name: '" + t + "'";
                }
                if (cpp != null && !cpp.test(face)) {
                    return "'" + t + "' does not satisfy the requirement"
                            + (requirement != null ? " (" + requirement + ")" : "");
                }
                return null;
            }
        });
        return r.getText();
    }

    @Override
    public CardState chooseSingleCardState(final SpellAbility sa, final List<CardState> states,
            final String message, final Map<String, Object> params) {
        if (!channelActive() || states.isEmpty()) {
            return super.chooseSingleCardState(sa, states, message, params);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < states.size(); i++) {
            opts.add(new Option(i, String.valueOf(states.get(i)), "state", -1));
        }
        final int[] sel = askSelect("choose_entity", message, opts, 1, 1, false, host(sa));
        return states.get(sel[0]);
    }

    // =====================================================================
    // Colours, types, counters, keywords
    // =====================================================================

    @Override
    public byte chooseColor(final String message, final SpellAbility sa, final ColorSet colors) {
        if (!channelActive()) {
            return super.chooseColor(message, sa, colors);
        }
        return pythonChooseColor(message, host(sa), colors);
    }

    @Override
    public byte chooseColorAllowColorless(final String message, final Card c, final ColorSet colors) {
        if (!channelActive()) {
            return super.chooseColorAllowColorless(message, c, colors);
        }
        return pythonChooseColor(message, c, colors);
    }

    private byte pythonChooseColor(final String message, final Card source, final ColorSet colors) {
        final List<Byte> masks = new ArrayList<>();
        final List<Option> opts = new ArrayList<>();
        int i = 0;
        for (final MagicColor.Color col : colors) {
            masks.add(col.getColorMask());
            opts.add(new Option(i++, String.valueOf(col), "color", -1));
        }
        if (masks.isEmpty()) {
            return 0;
        }
        final int[] sel = askSelect("choose_color", message, opts, 1, 1, false, source);
        return masks.get(sel[0]);
    }

    @Override
    public ColorSet chooseColors(final String message, final SpellAbility sa, final int min, final int max,
            final ColorSet options) {
        if (!channelActive()) {
            return super.chooseColors(message, sa, min, max, options);
        }
        final List<Byte> masks = new ArrayList<>();
        final List<Option> opts = new ArrayList<>();
        int i = 0;
        for (final MagicColor.Color col : options) {
            masks.add(col.getColorMask());
            opts.add(new Option(i++, String.valueOf(col), "color", -1));
        }
        if (masks.isEmpty()) {
            return super.chooseColors(message, sa, min, max, options);
        }
        final int[] sel = askSelect("choose_color", message, opts, min, max, min == 0, host(sa));
        byte combined = 0;
        for (final int j : sel) {
            combined |= masks.get(j);
        }
        return ColorSet.fromMask(combined);
    }

    @Override
    public CounterType chooseCounterType(final List<CounterType> options, final SpellAbility sa,
            final String prompt, final Map<String, Object> params) {
        if (!channelActive() || options.size() <= 1) {
            return super.chooseCounterType(options, sa, prompt, params);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < options.size(); i++) {
            opts.add(new Option(i, options.get(i).getName(), "counter", -1));
        }
        final int[] sel = askSelect("choose_type", prompt != null ? prompt : "Choose a counter type",
                opts, 1, 1, false, host(sa));
        return options.get(sel[0]);
    }

    @Override
    public String chooseSomeType(final String kindOfType, final SpellAbility sa,
            final Collection<String> validTypes, final boolean isOptional) {
        if (!channelActive() || validTypes.isEmpty()) {
            return super.chooseSomeType(kindOfType, sa, validTypes, isOptional);
        }
        final List<String> types = new ArrayList<>(validTypes);
        final int[] sel = askSelect("choose_type", "Choose a " + kindOfType + " type",
                stringOptions(types), isOptional ? 0 : 1, 1, isOptional, host(sa));
        if (sel.length == 0) {
            return null;
        }
        return types.get(sel[0]);
    }

    @Override
    public String chooseKeywordForPump(final List<String> options, final SpellAbility sa, final String prompt,
            final Card tgtCard) {
        if (!channelActive() || options.size() <= 1) {
            return super.chooseKeywordForPump(options, sa, prompt, tgtCard);
        }
        final int[] sel = askSelect("choose_type", prompt != null ? prompt : "Choose a keyword",
                stringOptions(options), 1, 1, false, host(sa));
        return options.get(sel[0]);
    }

    @Override
    public String chooseProtectionType(final SpellAbility sa, final List<String> choices) {
        if (!channelActive() || choices.size() <= 1) {
            return super.chooseProtectionType(sa, choices);
        }
        final int[] sel = askSelect("choose_type", "Choose a protection type",
                stringOptions(choices), 1, 1, false, host(sa));
        return choices.get(sel[0]);
    }

    // =====================================================================
    // Scry / surveil / library order / optional costs
    // =====================================================================

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForScry(final CardCollection topN) {
        return arrangeTopCards(topN, "scry", "the bottom of your library",
                new java.util.function.Supplier<ImmutablePair<CardCollection, CardCollection>>() {
                    @Override public ImmutablePair<CardCollection, CardCollection> get() {
                        return PlayerControllerBridge.super.arrangeForScry(topN);
                    }
                });
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForSurveil(final CardCollection topN) {
        return arrangeTopCards(topN, "surveil", "your graveyard",
                new java.util.function.Supplier<ImmutablePair<CardCollection, CardCollection>>() {
                    @Override public ImmutablePair<CardCollection, CardCollection> get() {
                        return PlayerControllerBridge.super.arrangeForSurveil(topN);
                    }
                });
    }

    private ImmutablePair<CardCollection, CardCollection> arrangeTopCards(final CardCollection topN,
            final String type, final String restDestination,
            final java.util.function.Supplier<ImmutablePair<CardCollection, CardCollection>> fallback) {
        if (!channelActive() || topN.isEmpty()) {
            return fallback.get();
        }
        final List<Card> cards = toCards(topN);
        final int[] keep = askSelect(type,
                capitalize(type) + " " + cards.size()
                        + ": choose which cards stay on top (in order, first = top); the rest go to "
                        + restDestination + ".",
                cardOptions(cards), 0, cards.size(), true, null);
        final CardCollection top = new CardCollection();
        final CardCollection rest = new CardCollection();
        final Set<Integer> kept = new HashSet<>();
        for (final int j : keep) {
            if (kept.add(j)) {
                top.add(cards.get(j));
            }
        }
        for (int i = 0; i < cards.size(); i++) {
            if (!kept.contains(i)) {
                rest.add(cards.get(i));
            }
        }
        return ImmutablePair.of(top, rest);
    }

    private static String capitalize(String s) {
        return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1);
    }

    @Override
    public boolean willPutCardOnTop(final Card c) {
        if (!channelActive()) {
            return super.willPutCardOnTop(c);
        }
        return askYesNo("confirm",
                "Put " + (c != null ? c.getName() : "the card") + " on top of the library? (No = bottom)", c);
    }

    @Override
    public CardCollectionView orderMoveToZoneList(final CardCollectionView cards, final ZoneType destinationZone,
            final SpellAbility source) {
        if (!channelActive() || cards.size() <= 1) {
            return super.orderMoveToZoneList(cards, destinationZone, source);
        }
        final List<Card> list = toCards(cards);
        final int[] order = askSelect("order", "Order these cards moving to " + destinationZone,
                cardOptions(list), list.size(), list.size(), false, host(source));
        return new CardCollection(orderBy(list, order));
    }

    @Override
    public List<CostPart> orderCosts(final List<CostPart> costs) {
        if (!channelActive() || costs.size() <= 1) {
            return super.orderCosts(costs);
        }
        final List<String> labels = new ArrayList<>();
        for (final CostPart cp : costs) {
            labels.add(String.valueOf(cp));
        }
        final int[] order = askSelect("order", "Order in which to pay these costs",
                stringOptions(labels), costs.size(), costs.size(), false, null);
        return orderBy(costs, order);
    }

    @Override
    public List<OptionalCostValue> chooseOptionalCosts(final SpellAbility choosen,
            final List<OptionalCostValue> optionalCostValues) {
        if (!channelActive() || optionalCostValues.isEmpty()) {
            return super.chooseOptionalCosts(choosen, optionalCostValues);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < optionalCostValues.size(); i++) {
            opts.add(new Option(i, String.valueOf(optionalCostValues.get(i)), "optional_cost", -1));
        }
        final int[] sel = askSelect("choose_cards", "Choose optional costs to pay (kicker, etc.)",
                opts, 0, optionalCostValues.size(), true, host(choosen));
        return pick(optionalCostValues, sel, optionalCostValues.size());
    }

    // =====================================================================
    // Cost payment during resolution (pay-to-prevent etc.)
    // =====================================================================

    /** Pays a cost with every manual choice routed to Python. */
    private boolean payCostViaPython(final Cost cost, final SpellAbility sa) {
        final CostPayment pay = new CostPayment(cost, sa);
        return pay.payComputerCosts(new PythonCostDecision(this, player, sa, true));
    }

    /** Used by {@link PythonCostDecision}: choose exactly {@code count} cards to
     *  pay a manual cost. An empty answer cancels the payment ({@code null} is
     *  returned and the spell rolls back) — the AI is never consulted. */
    CardCollection chooseCostCards(final String kind, final String prompt,
            final CardCollectionView valid, final int count, final Card source) {
        if (!channelActive()) {
            return null;
        }
        final List<Card> list = toCards(valid);
        if (list.size() < count || count <= 0) {
            return null;
        }
        final List<Card> chosen = askCardsExact(kind, prompt, list, count, true, source);
        return chosen == null ? null : new CardCollection(chosen);
    }

    @Override
    public boolean payCostToPreventEffect(final Cost cost, final SpellAbility sa, final boolean alreadyPaid,
            final FCollectionView<Player> allPayers) {
        if (!channelActive()) {
            return super.payCostToPreventEffect(cost, sa, alreadyPaid, allPayers);
        }
        if (!askYesNo("confirm",
                "Pay " + cost.toSimpleString() + " to prevent the effect of "
                        + (host(sa) != null ? host(sa).getName() : "the ability") + "?", host(sa))) {
            return false;
        }
        return payCostViaPython(cost, sa);
    }

    @Override
    public boolean payCostDuringRoll(final Cost cost, final SpellAbility sa) {
        if (!channelActive()) {
            return super.payCostDuringRoll(cost, sa);
        }
        if (!askYesNo("confirm", "Pay " + cost.toSimpleString() + " (during die roll)?", host(sa))) {
            return false;
        }
        return payCostViaPython(cost, sa);
    }

    @Override
    public boolean confirmPayment(final CostPart costPart, final String message, final SpellAbility sa) {
        if (!channelActive()) {
            return super.confirmPayment(costPart, message, sa);
        }
        return askYesNo("confirm", message != null ? message : "Pay " + costPart + "?", host(sa));
    }

    // =====================================================================
    // Convoke / improvise
    // =====================================================================

    @Override
    public Map<Card, ManaCostShard> chooseCardsForConvokeOrImprovise(final SpellAbility sa, final ManaCost manaCost,
            final CardCollectionView untappedCards, final boolean artifacts, final boolean creatures,
            final Integer maxReduction) {
        if (!channelActive() || untappedCards.isEmpty()) {
            return super.chooseCardsForConvokeOrImprovise(sa, manaCost, untappedCards, artifacts, creatures, maxReduction);
        }
        final List<Card> list = toCards(untappedCards);
        final int limit = maxReduction != null ? Math.min(maxReduction, list.size()) : list.size();
        final int[] sel = askSelect("choose_cards",
                "Convoke/Improvise: tap cards to help pay for "
                        + (host(sa) != null ? host(sa).getName() : "the spell") + " (optional)",
                cardOptions(list), 0, limit, true, host(sa));
        if (sel.length == 0) {
            return new HashMap<>();
        }
        final CardCollection chosen = new CardCollection(pick(list, sel, limit));
        // shard assignment for the chosen cards is mechanical, not strategic
        return ComputerUtilMana.getConvokeOrImproviseFromList(manaCost, chosen, artifacts, creatures);
    }

    // =====================================================================
    // Assist
    // =====================================================================

    @Override
    public boolean helpPayForAssistSpell(final ManaCostBeingPaid cost, final SpellAbility sa,
            final int max, final int requested) {
        if (!channelActive()) {
            return super.helpPayForAssistSpell(cost, sa, max, requested);
        }
        return askYesNo("confirm", "Help pay " + requested + " generic mana for "
                + (host(sa) != null ? host(sa).getName() : "an assist spell") + "?", host(sa));
    }

    @Override
    public Player choosePlayerToAssistPayment(final FCollectionView<Player> optionList, final SpellAbility sa,
            final String title, final int max) {
        if (!channelActive() || optionList == null || optionList.isEmpty()) {
            return super.choosePlayerToAssistPayment(optionList, sa, title, max);
        }
        final List<Player> players = toList(optionList);
        final int[] sel = askSelect("choose_entity", title != null ? title : "Choose a player to assist",
                entityOptions(players), 1, 1, false, host(sa));
        return players.get(sel[0]);
    }

    // =====================================================================
    // Shields / mana combos / piles / votes / flips
    // =====================================================================

    @Override
    public Map<GameEntity, Integer> divideShield(final Card effectSource, final Map<GameEntity, Integer> affected,
            final int shieldAmount) {
        if (!channelActive() || affected.isEmpty() || shieldAmount <= 0) {
            return super.divideShield(effectSource, affected, shieldAmount);
        }
        final List<GameEntity> entities = new ArrayList<>(affected.keySet());
        final DecisionRequest req = buildReq("divide_shield",
                "Divide " + shieldAmount + " shield among these as (option, amount) pairs.",
                entityOptions(entities), null, shieldAmount, shieldAmount, false, effectSource);
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return super.divideShield(effectSource, affected, shieldAmount);
            }
            reason = null;
            final int[] pairs = resp.getPairs();
            final Map<GameEntity, Integer> result = new HashMap<>();
            for (final GameEntity e : entities) {
                result.put(e, 0);
            }
            int assigned = 0;
            if (pairs.length % 2 != 0) {
                reason = "pairs must come in (option, amount) pairs — even length required";
            } else {
                for (int k = 0; reason == null && k + 1 < pairs.length; k += 2) {
                    final int idx = pairs[k];
                    final int amt = pairs[k + 1];
                    if (idx < 0 || idx >= entities.size()) {
                        reason = "option index " + idx + " is out of range";
                    } else if (amt < 0) {
                        reason = "amounts must be non-negative";
                    } else {
                        result.merge(entities.get(idx), amt, Integer::sum);
                        assigned += amt;
                    }
                }
                if (reason == null && assigned != shieldAmount) {
                    reason = "you distributed " + assigned + " but must distribute exactly " + shieldAmount;
                }
            }
            if (reason == null) {
                return result;
            }
            attempt++;
        }
    }

    @Override
    public Map<Byte, Integer> specifyManaCombo(final SpellAbility sa, final ColorSet colorSet,
            final int manaAmount, final boolean different) {
        if (!channelActive() || manaAmount <= 0) {
            return super.specifyManaCombo(sa, colorSet, manaAmount, different);
        }
        final List<Byte> masks = new ArrayList<>();
        final List<Option> opts = new ArrayList<>();
        int i = 0;
        for (final MagicColor.Color col : colorSet) {
            masks.add(col.getColorMask());
            opts.add(new Option(i++, String.valueOf(col), "color", -1));
        }
        if (masks.isEmpty()) {
            return super.specifyManaCombo(sa, colorSet, manaAmount, different);
        }
        final DecisionRequest req = buildReq("mana_combo",
                "Produce " + manaAmount + " mana: answer with (color option, amount) pairs"
                        + (different ? "; each color at most once" : "") + ".",
                opts, null, manaAmount, manaAmount, false, host(sa));
        String reason = "";
        int attempt = 0;
        while (true) {
            req.setRejection(reason, attempt);
            final DecisionResponse resp = ask(req);
            if (channel.isGameOver()) {
                return super.specifyManaCombo(sa, colorSet, manaAmount, different);
            }
            reason = null;
            final int[] pairs = resp.getPairs();
            final Map<Byte, Integer> result = new HashMap<>();
            int total = 0;
            if (pairs.length % 2 != 0) {
                reason = "pairs must come in (color option, amount) pairs — even length required";
            } else {
                for (int k = 0; reason == null && k + 1 < pairs.length; k += 2) {
                    final int idx = pairs[k];
                    final int amt = pairs[k + 1];
                    if (idx < 0 || idx >= masks.size()) {
                        reason = "color option " + idx + " is out of range";
                    } else if (amt <= 0) {
                        reason = "amounts must be positive";
                    } else if (different && result.containsKey(masks.get(idx))) {
                        reason = "each color may be chosen at most once here";
                    } else {
                        result.merge(masks.get(idx), amt, Integer::sum);
                        total += amt;
                    }
                }
                if (reason == null && total != manaAmount) {
                    reason = "you produced " + total + " mana but must produce exactly " + manaAmount;
                }
            }
            if (reason == null) {
                return result;
            }
            attempt++;
        }
    }

    @Override
    public boolean chooseBinary(final SpellAbility sa, final String question, final BinaryChoiceType kindOfChoice,
            final Boolean defaultChoice) {
        if (!channelActive()) {
            return super.chooseBinary(sa, question, kindOfChoice, defaultChoice);
        }
        return askYesNo("confirm", question + (kindOfChoice != null ? " [" + kindOfChoice + "]" : ""), host(sa));
    }

    @Override
    public boolean chooseFlipResult(final SpellAbility sa, final Player flipper, final boolean call) {
        if (!channelActive()) {
            return super.chooseFlipResult(sa, flipper, call);
        }
        return askYesNo("confirm", call ? "Call the coin flip — heads?" : "Choose the flip result — heads?",
                host(sa));
    }

    @Override
    public boolean chooseCardsPile(final SpellAbility sa, final CardCollectionView pile1,
            final CardCollectionView pile2, final String faceUp) {
        if (!channelActive()) {
            return super.chooseCardsPile(sa, pile1, pile2, faceUp);
        }
        final List<Option> opts = new ArrayList<>();
        opts.add(new Option(0, "Pile 1 (" + pile1.size() + " cards)", "pile", -1));
        opts.add(new Option(1, "Pile 2 (" + pile2.size() + " cards)", "pile", -1));
        final int[] sel = askSelect("choose_pile", "Choose a pile", opts, 1, 1, false, host(sa));
        return sel[0] == 0;
    }

    @Override
    public Object vote(final SpellAbility sa, final String prompt, final List<Object> options,
            final ListMultimap<Object, Player> votes, final Player forPlayer, final boolean optional) {
        if (!channelActive() || options.isEmpty()) {
            return super.vote(sa, prompt, options, votes, forPlayer, optional);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < options.size(); i++) {
            opts.add(new Option(i, String.valueOf(options.get(i)), "vote", -1));
        }
        final int[] sel = askSelect("vote", prompt, opts, optional ? 0 : 1, 1, optional, host(sa));
        if (sel.length == 0) {
            return null;
        }
        return options.get(sel[0]);
    }

    @Override
    public boolean confirmBidAction(final SpellAbility sa, final PlayerActionConfirmMode bidlife,
            final String string, final int bid, final Player winner) {
        if (!channelActive()) {
            return super.confirmBidAction(sa, bidlife, string, bid, winner);
        }
        return askYesNo("confirm", (string != null ? string : "Bid?") + " (current bid: " + bid + ")", host(sa));
    }

    // =====================================================================
    // Confirms
    // =====================================================================

    @Override
    public boolean confirmAction(final SpellAbility sa, final PlayerActionConfirmMode mode, final String message,
            final List<String> options, final Card cardToShow, final Map<String, Object> params) {
        if (!channelActive()) {
            return super.confirmAction(sa, mode, message, options, cardToShow, params);
        }
        return askYesNo("confirm", message != null ? message : "Confirm?",
                cardToShow != null ? cardToShow : host(sa));
    }

    @Override
    public boolean confirmReplacementEffect(final ReplacementEffect re, final SpellAbility effectSA,
            final GameEntity affected, final String question) {
        if (!channelActive()) {
            return super.confirmReplacementEffect(re, effectSA, affected, question);
        }
        return askYesNo("confirm", question, host(effectSA));
    }

    @Override
    public boolean confirmStaticApplication(final Card hostCard, final PlayerActionConfirmMode mode,
            final String message, final String logic) {
        if (!channelActive()) {
            return super.confirmStaticApplication(hostCard, mode, message, logic);
        }
        return askYesNo("confirm", message != null ? message : "Apply?", hostCard);
    }

    @Override
    public boolean confirmTrigger(final WrappedAbility wrapper) {
        if (!channelActive()) {
            return super.confirmTrigger(wrapper);
        }
        return askYesNo("confirm", "Use this triggered ability?"
                + (wrapper != null && wrapper.getHostCard() != null
                        ? " (" + wrapper.getHostCard().getName() + ")" : ""), null);
    }

    // =====================================================================
    // Generic single-entity, starting player, mana pool, dice, contraptions
    // =====================================================================

    @Override
    public <T extends GameEntity> T chooseSingleEntityForEffect(final FCollectionView<T> optionList,
            final DelayedReveal delayedReveal, final SpellAbility sa, final String title,
            final boolean isOptional, final Player relatedPlayer, final Map<String, Object> params) {
        if (!channelActive() || optionList == null || optionList.isEmpty()) {
            return super.chooseSingleEntityForEffect(optionList, delayedReveal, sa, title,
                    isOptional, relatedPlayer, params);
        }
        final List<T> list = toList(optionList);
        final int[] sel = askSelect("choose_entity", title != null ? title : "Choose one",
                entityOptions(list), isOptional ? 0 : 1, 1, isOptional, host(sa));
        if (sel.length == 0) {
            return null;
        }
        return list.get(sel[0]);
    }

    /** Evaluation harness hook, see {@link #libraryRandom}. Pass null to restore stock shuffling. */
    public void setLibraryRandom(final Random random) {
        this.libraryRandom = random;
    }

    /** Evaluation harness hook: force who takes the first turn (null = normal coin flip and choice). */
    public void setForcedStartingPlayer(final Player first) {
        this.forcedStartingPlayer = first;
    }

    private static String canonicalKey(final Card c) {
        final forge.item.IPaperCard pc = c.getPaperCard();
        if (pc == null) {
            return c.getName();
        }
        return pc.getName() + "|" + pc.getEdition() + "|" + pc.getArtIndex();
    }

    @Override
    public CardCollectionView cheatShuffle(final CardCollectionView list) {
        if (libraryRandom == null) {
            return super.cheatShuffle(list);
        }
        // Player.shuffle already shuffled with the shared stream; discard that order:
        // sort into a canonical order, then shuffle with this seat's own generator.
        final List<Card> cards = new ArrayList<>(list.size());
        for (final Card c : list) {
            cards.add(c);
        }
        cards.sort(Comparator.comparing(PlayerControllerBridge::canonicalKey).thenComparingInt(Card::getId));
        Collections.shuffle(cards, libraryRandom);
        return new CardCollection(cards);
    }

    @Override
    public Player chooseStartingPlayer(final boolean isFirstGame) {
        if (forcedStartingPlayer != null) {
            return forcedStartingPlayer;
        }
        if (!channelActive()) {
            return super.chooseStartingPlayer(isFirstGame);
        }
        final List<Player> players = toList(getGame().getPlayers());
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < players.size(); i++) {
            final Player p = players.get(i);
            opts.add(new Option(i, p.getName() + (p == player ? " (you)" : ""), "player", p.getId()));
        }
        final int[] sel = askSelect("choose_starting_player", "Who takes the first turn?", opts, 1, 1, false, null);
        return players.get(sel[0]);
    }

    @Override
    public Mana chooseManaFromPool(final List<Mana> manaChoices) {
        if (!channelActive() || manaChoices.isEmpty()) {
            return super.chooseManaFromPool(manaChoices);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < manaChoices.size(); i++) {
            opts.add(new Option(i, String.valueOf(manaChoices.get(i)), "mana", -1));
        }
        final int[] sel = askSelect("choose_entity", "Choose mana from your pool", opts, 1, 1, false, null);
        return manaChoices.get(sel[0]);
    }

    @Override
    public Integer chooseRollToIgnore(final List<Integer> rolls) {
        if (!channelActive() || rolls.isEmpty()) {
            return super.chooseRollToIgnore(rolls);
        }
        return pickRoll("Choose a roll to ignore", rolls);
    }

    @Override
    public Integer chooseRollToModify(final List<Integer> rolls) {
        if (!channelActive() || rolls.isEmpty()) {
            return super.chooseRollToModify(rolls);
        }
        return pickRoll("Choose a roll to modify", rolls);
    }

    private Integer pickRoll(final String prompt, final List<Integer> rolls) {
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < rolls.size(); i++) {
            opts.add(new Option(i, String.valueOf(rolls.get(i)), "roll", -1));
        }
        final int[] sel = askSelect("choose_entity", prompt, opts, 1, 1, false, null);
        return rolls.get(sel[0]);
    }

    @Override
    public List<Integer> chooseDiceToReroll(final List<Integer> rolls) {
        if (!channelActive() || rolls.isEmpty()) {
            return super.chooseDiceToReroll(rolls);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < rolls.size(); i++) {
            opts.add(new Option(i, String.valueOf(rolls.get(i)), "roll", -1));
        }
        final int[] sel = askSelect("choose_cards", "Choose dice to reroll (optional)",
                opts, 0, rolls.size(), true, null);
        return pick(rolls, sel, rolls.size());
    }

    @Override
    public String chooseRollSwapValue(final List<String> swapChoices, final Integer currentResult,
            final int power, final int toughness) {
        if (!channelActive() || swapChoices.isEmpty()) {
            return super.chooseRollSwapValue(swapChoices, currentResult, power, toughness);
        }
        final int[] sel = askSelect("choose_type", "Choose a value to swap to",
                stringOptions(swapChoices), 1, 1, false, null);
        return swapChoices.get(sel[0]);
    }

    @Override
    public PlanarDice choosePDRollToIgnore(final List<PlanarDice> rolls) {
        if (!channelActive() || rolls.isEmpty()) {
            return super.choosePDRollToIgnore(rolls);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < rolls.size(); i++) {
            opts.add(new Option(i, String.valueOf(rolls.get(i)), "roll", -1));
        }
        final int[] sel = askSelect("choose_entity", "Choose a planar die roll to ignore", opts, 1, 1, false, null);
        return rolls.get(sel[0]);
    }

    @Override
    public RollDiceEffect.DieRollResult chooseRollToSwap(final List<RollDiceEffect.DieRollResult> rolls) {
        if (!channelActive() || rolls.isEmpty()) {
            return super.chooseRollToSwap(rolls);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < rolls.size(); i++) {
            opts.add(new Option(i, String.valueOf(rolls.get(i)), "roll", -1));
        }
        final int[] sel = askSelect("choose_entity", "Choose a die roll to swap", opts, 1, 1, false, null);
        return rolls.get(sel[0]);
    }

    @Override
    public List<Card> chooseContraptionsToCrank(final List<Card> contraptions) {
        if (!channelActive() || contraptions.isEmpty()) {
            return super.chooseContraptionsToCrank(contraptions);
        }
        final int[] sel = askSelect("choose_cards", "Choose contraptions to crank (optional)",
                cardOptions(contraptions), 0, contraptions.size(), true, null);
        return pick(contraptions, sel, contraptions.size());
    }

    @Override
    public String chooseSector(final Card assignee, final String ai, final List<String> sectors) {
        if (!channelActive() || sectors.isEmpty()) {
            return super.chooseSector(assignee, ai, sectors);
        }
        final int[] sel = askSelect("choose_type", "Choose a sector"
                + (assignee != null ? " for " + assignee.getName() : ""),
                stringOptions(sectors), 1, 1, false, assignee);
        return sectors.get(sel[0]);
    }

    @Override
    public int chooseSprocket(final Card assignee, final List<Integer> sprockets) {
        if (!channelActive() || sprockets == null || sprockets.isEmpty()) {
            return super.chooseSprocket(assignee, sprockets);
        }
        final List<Option> opts = new ArrayList<>();
        for (int i = 0; i < sprockets.size(); i++) {
            opts.add(new Option(i, "Sprocket " + sprockets.get(i), "number", -1));
        }
        final int[] sel = askSelect("choose_number", "Choose a sprocket", opts, 1, 1, false, assignee);
        return sprockets.get(sel[0]);
    }

    // =====================================================================
    // Helpers (labels / kinds)
    // =====================================================================

    private static String saKind(final SpellAbility sa) {
        if (sa.isLandAbility()) { return "land"; }
        if (sa.isSpell()) { return "spell"; }
        return "ability";
    }

    private static String describeSa(final SpellAbility sa) {
        final Card hc = sa.getHostCard();
        final String name = hc != null ? hc.getName() : "?";
        if (sa.isLandAbility()) {
            return "Play land: " + name;
        }
        if (sa.isSpell()) {
            String mc = "";
            if (hc != null && hc.getManaCost() != null) {
                mc = hc.getManaCost().toString().trim();
            }
            return "Cast " + name + (mc.isEmpty() ? "" : " {" + mc + "}");
        }
        String desc = sa.toUnsuppressedString();
        if (desc == null || desc.isEmpty()) {
            desc = "Activate ability";
        }
        return name + " — " + desc;
    }

    private static String entityKind(final GameEntity e) {
        if (e instanceof Card) {
            final Card c = (Card) e;
            if (c.isPlaneswalker()) { return "planeswalker"; }
            if (c.isCreature()) { return "creature"; }
            if (c.isLand()) { return "land"; }
            return "card";
        }
        if (e instanceof Player) { return "player"; }
        return "entity";
    }
}
