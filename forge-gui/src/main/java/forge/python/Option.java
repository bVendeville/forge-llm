package forge.python;

/**
 * A single selectable option surfaced to the Python side as part of a
 * {@link DecisionRequest}. Options are plain data holders read from Python via
 * JPype getters; the Java bridge keeps the real game objects keyed by
 * {@link #getIndex()} so the response only needs to carry indices.
 */
public class Option {
    private final int index;
    private final String label;
    private final String kind;
    private final int gameId;
    private final String zone;

    public Option(int index, String label, String kind, int gameId, String zone) {
        this.index = index;
        this.label = label == null ? "" : label;
        this.kind = kind == null ? "" : kind;
        this.gameId = gameId;
        this.zone = zone == null ? "" : zone;
    }

    public Option(int index, String label, String kind, int gameId) {
        this(index, label, kind, gameId, "");
    }

    /** Stable index used by the Python side to refer back to this option. */
    public int getIndex() { return index; }

    /** Human readable description (card name, ability text, "Pass", ...). */
    public String getLabel() { return label; }

    /**
     * Coarse classification of the option: "pass", "spell", "land", "ability",
     * "card", "player", "planeswalker", "attacker", "defender", "blocker", ...
     */
    public String getKind() { return kind; }

    /** Underlying game object id (card id or player id), or -1 if not applicable. */
    public int getGameId() { return gameId; }

    /** Zone the option's card lives in, when relevant (else empty string). */
    public String getZone() { return zone; }

    @Override
    public String toString() {
        return index + ":" + label + " [" + kind + (gameId >= 0 ? "#" + gameId : "") + "]";
    }
}
