package forge.python;

/**
 * The Python side's answer to a {@link DecisionRequest}. A single class covers
 * all decision types; the bridge interprets the relevant field based on the
 * request type:
 * <ul>
 *   <li>selection decisions read {@link #getIndices()} (indices into the
 *       request's option list; empty means pass / choose none);</li>
 *   <li>combat decisions read {@link #getPairs()} (a flat array of index pairs
 *       [a0,b0,a1,b1,...]);</li>
 *   <li>number decisions read {@link #getNumber()};</li>
 *   <li>yes/no decisions read {@link #getFlag()}.</li>
 * </ul>
 */
public class DecisionResponse {
    private int[] indices = new int[0];
    private int[] pairs = new int[0];
    private int number = 0;
    private boolean flag = false;
    private String text = "";

    public DecisionResponse() {}

    public int[] getIndices() { return indices; }
    public void setIndices(int[] indices) { this.indices = indices == null ? new int[0] : indices; }

    public int[] getPairs() { return pairs; }
    public void setPairs(int[] pairs) { this.pairs = pairs == null ? new int[0] : pairs; }

    public int getNumber() { return number; }
    public void setNumber(int number) { this.number = number; }

    public boolean getFlag() { return flag; }
    public void setFlag(boolean flag) { this.flag = flag; }

    /** Free-text answer (e.g. naming a card). Empty string means "no answer". */
    public String getText() { return text; }
    public void setText(String text) { this.text = text == null ? "" : text; }

    // ---- Convenience factories (used from Python or Java) ----------------

    public static DecisionResponse pass() {
        return new DecisionResponse();
    }

    public static DecisionResponse select(int... indices) {
        DecisionResponse r = new DecisionResponse();
        r.setIndices(indices);
        return r;
    }

    public static DecisionResponse ofNumber(int number) {
        DecisionResponse r = new DecisionResponse();
        r.setNumber(number);
        return r;
    }

    public static DecisionResponse ofFlag(boolean flag) {
        DecisionResponse r = new DecisionResponse();
        r.setFlag(flag);
        return r;
    }

    public static DecisionResponse ofPairs(int... pairs) {
        DecisionResponse r = new DecisionResponse();
        r.setPairs(pairs);
        return r;
    }
}
