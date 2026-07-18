package forge.python;

import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.TimeUnit;

/**
 * Thread-safe handoff between the Forge game thread (the producer of decision
 * requests) and the controlling Python thread (the consumer that supplies
 * responses).
 *
 * <p>The protocol is strictly alternating: the game thread calls {@link #ask}
 * and blocks until a response arrives; the Python side calls
 * {@link #takeRequest} to learn what is being asked, inspects the game, and
 * calls {@link #submit} to answer. Because the Forge engine is single threaded,
 * only one decision is ever pending, so a single channel serves both players.</p>
 *
 * <p>All blocking happens inside Java {@code SynchronousQueue} operations, which
 * release the Python GIL under JPype &mdash; so the Python main thread can block
 * in {@link #takeRequest} without freezing other Python threads (e.g. an MCP
 * server), and the Java game thread never calls back into Python.</p>
 */
public class DecisionChannel {
    private final SynchronousQueue<DecisionRequest> requests = new SynchronousQueue<>();
    private final SynchronousQueue<DecisionResponse> responses = new SynchronousQueue<>();

    private volatile boolean gameOver = false;
    private volatile DecisionRequest pending = null;
    private volatile Object asker = null;

    // ---- Game-thread side -------------------------------------------------

    /**
     * Called on the Forge game thread. Publishes the request and blocks until
     * the Python side submits a response.
     */
    public DecisionResponse ask(DecisionRequest request) {
        return ask(request, null);
    }

    /**
     * As {@link #ask(DecisionRequest)}, also recording which controller is
     * asking so out-of-process consumers (the remote seat server) can reach
     * the game and the deciding player for rendering.
     */
    public DecisionResponse ask(DecisionRequest request, Object asker0) {
        try {
            if (asker0 != null) {
                asker = asker0;
            }
            pending = request;
            requests.put(request);
            DecisionResponse r = responses.take();
            pending = null;
            return r;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            // Fall back to a pass / empty response so the engine can proceed.
            return DecisionResponse.pass();
        }
    }

    /** The controller that most recently asked (or null). */
    public Object getAsker() { return asker; }

    /** Marks the game as finished and wakes up any waiting consumer. */
    public void markGameOver() {
        gameOver = true;
    }

    // ---- Python (consumer) side ------------------------------------------

    /**
     * Blocks until the engine needs a decision and returns it, or returns
     * {@code null} once the game is over. Polls so the game-over signal is
     * always observed even if no further decisions are produced.
     */
    public DecisionRequest takeRequest() throws InterruptedException {
        while (!gameOver) {
            DecisionRequest r = requests.poll(100, TimeUnit.MILLISECONDS);
            if (r != null) {
                return r;
            }
        }
        // Drain a last request that may have raced with game-over.
        return requests.poll();
    }

    /** Supplies the answer for the currently pending decision. */
    public void submit(DecisionResponse response) throws InterruptedException {
        responses.put(response == null ? DecisionResponse.pass() : response);
    }

    /** Bounded wait for the next request ({@code null} on timeout). */
    public DecisionRequest poll(long millis) throws InterruptedException {
        return requests.poll(millis, TimeUnit.MILLISECONDS);
    }

    public boolean isGameOver() { return gameOver; }

    /** The request currently awaiting a response, or {@code null}. */
    public DecisionRequest getPending() { return pending; }
}
