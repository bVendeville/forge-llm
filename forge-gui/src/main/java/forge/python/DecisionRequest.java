package forge.python;

import java.util.ArrayList;
import java.util.List;

/**
 * Describes a decision the Forge engine is currently waiting on. Built on the
 * game thread by {@link PlayerControllerBridge} and handed to the Python side
 * through {@link DecisionChannel}. The Python side reads it via getters, picks
 * an answer, and replies with a {@link DecisionResponse} carrying option
 * indices / a number / a flag.
 */
public class DecisionRequest {
    private final String type;
    private final int playerId;
    private final String prompt;
    private final int min;
    private final int max;
    private final boolean optional;
    private final List<Option> options;
    private final List<Option> extraOptions;
    private final int sourceCardId;
    private final String sourceName;
    private String rejectionReason = "";
    private int attempt = 0;

    public DecisionRequest(String type, int playerId, String prompt, int min, int max,
                           boolean optional, List<Option> options, List<Option> extraOptions,
                           int sourceCardId, String sourceName) {
        this.type = type == null ? "" : type;
        this.playerId = playerId;
        this.prompt = prompt == null ? "" : prompt;
        this.min = min;
        this.max = max;
        this.optional = optional;
        this.options = options == null ? new ArrayList<Option>() : options;
        this.extraOptions = extraOptions == null ? new ArrayList<Option>() : extraOptions;
        this.sourceCardId = sourceCardId;
        this.sourceName = sourceName == null ? "" : sourceName;
    }

    /**
     * Decision category. One of: "priority", "target", "declare_attackers",
     * "declare_blockers", "mulligan", "choose_cards", "choose_entity",
     * "choose_number", "confirm", "choose_mode", "choose_starting_player".
     */
    public String getType() { return type; }

    /** Id of the player who must make the decision. */
    public int getPlayerId() { return playerId; }

    /** Human readable prompt. */
    public String getPrompt() { return prompt; }

    /** Minimum number of options to choose (0 = may choose none). */
    public int getMin() { return min; }

    /** Maximum number of options to choose. */
    public int getMax() { return max; }

    /** Whether the decision may be declined / yields an empty selection. */
    public boolean isOptional() { return optional; }

    /** Primary list of choosable options. */
    public List<Option> getOptions() { return options; }

    /**
     * Secondary option list, used by combat: for "declare_attackers" these are
     * the possible defenders; for "declare_blockers" these are the attackers
     * that may be blocked. Empty for other decision types.
     */
    public List<Option> getExtraOptions() { return extraOptions; }

    /** Id of the card that triggered this decision, or -1. */
    public int getSourceCardId() { return sourceCardId; }

    /** Name of the source card / effect, or empty string. */
    public String getSourceName() { return sourceName; }

    /**
     * When non-empty, the previous answer to <em>this same decision</em> was
     * rejected as invalid for this reason, and the engine is asking again. The
     * AI is never consulted; it is the orchestrator's job to decide what to do
     * (re-ask the model, log, escalate, ...).
     */
    public String getRejectionReason() { return rejectionReason; }

    /** How many times this decision has already been asked (0 on the first ask). */
    public int getAttempt() { return attempt; }

    /** Set by the bridge when re-asking after an invalid answer. */
    public void setRejection(String reason, int attempt) {
        this.rejectionReason = reason == null ? "" : reason;
        this.attempt = attempt;
    }

    public int getOptionCount() { return options.size(); }

    @Override
    public String toString() {
        return "DecisionRequest{" + type + " p" + playerId + " '" + prompt + "' "
                + options.size() + " options, " + min + ".." + max + (optional ? " optional" : "") + "}";
    }
}
