"""
LLM vs Forge AI on the seeded cells of the evaluation harness.

Plays exactly the cells of :mod:`python_wrapper.eval.ai_baseline` (same
rotation, deck pairs, both seat assignments, both starting seats, same seeds)
with an LLM in one seat and the Forge AI in the other, so each LLM game can be
compared with the Forge AI's game on the identical deal (the duplicate design,
see docs/EVAL.md).

Many games run at once in ONE JVM, one Python thread per game, all sending
their requests to the same OpenAI-compatible server (vLLM, LM Studio,
llama.cpp-server...). vLLM batches concurrent requests, so throughput grows
almost linearly with ``--workers`` until the GPU saturates.

Usage (from the repository root, after building Forge, with a model served on
port 8000)::

    PY=/home/benjamin/work/vens/llamagic_venv/bin/python
    $PY -m python_wrapper.eval.llm_eval --rotation m19-welcome --seeds 2 \\
        --base-url http://localhost:8000/v1 --model gemma-4-e4b \\
        --action-space constrained --workers 16 \\
        --out eval_runs/llm_gemma-4-e4b_m19_constrained

Outputs (in ``--out``)::

    run.json                 run configuration (args, git commit, Forge jars)
    results.jsonl            one line per game (fields: see docs/EVAL.md)
    decisions/<game>.jsonl   one line per LLM-seat agent call (prompt, reply, ...)

The run is resumable: games already in results.jsonl are skipped, so stop it
with Ctrl+C and rerun the same command (``--no-resume`` starts over).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .ai_baseline import cells, game_key
from .decksets import ROTATIONS, deck_path


class _Abort(Exception):
    """Raised inside the agent to end a game early (timeout / call cap / shutdown)."""

    def __init__(self, status: str, detail: str = ""):
        super().__init__(detail or status)
        self.status = status
        self.detail = detail


class _GameRun:
    """State shared between a game's thread and the watchdog."""

    def __init__(self, cell: Dict, llm_seat: int, cfg: argparse.Namespace):
        self.cell = cell
        self.llm_seat = llm_seat
        self.cfg = cfg
        self.game = None
        self.t0 = time.time()
        self.abort_status: Optional[str] = None   # set by the watchdog
        self.done = threading.Event()
        # counters
        self.n_calls = 0              # LLM requests
        self.n_agent_calls = 0        # agent invocations (LLM requests + stuck-guard fallbacks)
        self.n_rejections = 0
        self.n_fallbacks = 0
        self.max_attempt = 0
        self.seqs = set()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.llm_seconds = 0.0
        self.record: Optional[Dict] = None

    def check(self) -> None:
        if self.abort_status is not None:
            raise _Abort(self.abort_status)
        if self.n_calls >= self.cfg.max_calls:
            raise _Abort("call_cap", f"{self.n_calls} LLM calls")


def result_key(rotation: str, cell: Dict, llm_seat: int) -> str:
    return f"{game_key(rotation, cell)}|llm{llm_seat}"


def _file_name(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", key).strip("_")


def _play_one(run: _GameRun, out_dir: Path) -> Dict:
    """Play one cell on the calling thread and return its result record."""
    from .. import ForgeGame, LLMAgent, StuckDecisionError
    from ..game_interface import load_deck
    from ..local_llm import openai_compat_complete

    cfg = run.cfg
    cell = run.cell
    seat = run.llm_seat
    rec = dict(cell)
    rec.update(rotation=cfg.rotation, llm_seat=seat, model=cfg.model,
               action_space=cfg.action_space, mana=cfg.mana,
               llm_deck=cell[f"seat{seat}"], opp_deck=cell[f"seat{1 - seat}"])

    def on_usage(u: Dict) -> None:
        run.prompt_tokens += int(u.get("prompt_tokens") or 0)
        run.completion_tokens += int(u.get("completion_tokens") or 0)

    http_complete = openai_compat_complete(
        base_url=cfg.base_url, model=cfg.model,
        api_key=cfg.api_key or os.environ.get("OPENAI_API_KEY"),
        temperature=cfg.temperature, max_tokens=cfg.max_tokens,
        timeout=cfg.request_timeout, on_usage=on_usage)

    def complete(prompt: str) -> str:
        run.check()
        t = time.time()
        reply = http_complete(prompt)
        run.llm_seconds += time.time() - t
        run.n_calls += 1
        run.check()   # the game may have been stopped while we waited
        return reply

    pending: List[Optional[Dict]] = [None]

    def on_exchange(prompt: str, reply: str) -> None:
        if pending[0] is not None:
            pending[0]["prompt"] = None if cfg.no_prompts else prompt
            pending[0]["reply"] = reply

    inner = LLMAgent(complete, include_log=not cfg.no_log, oracle=not cfg.no_oracle,
                     on_exchange=on_exchange, max_attempts=cfg.max_attempts)

    dpath = out_dir / "decisions" / (_file_name(result_key(cfg.rotation, cell, seat)) + ".jsonl")
    dpath.parent.mkdir(parents=True, exist_ok=True)
    fh = open(dpath, "w", encoding="utf-8")

    def agent(game, d) -> None:
        run.check()
        if d.rejection_reason:
            run.n_rejections += 1
        run.max_attempt = max(run.max_attempt, d.attempt)
        fallback = cfg.max_attempts is not None and d.attempt >= cfg.max_attempts
        if fallback:
            run.n_fallbacks += 1
        run.seqs.add(game._decision_seq)
        line = {
            "call": run.n_agent_calls,
            "decision_seq": game._decision_seq,
            "t": round(time.time() - run.t0, 3),
            "turn": _turn(game),
            "type": d.type.value,
            "attempt": d.attempt,
            "previous_rejection": d.rejection_reason or None,
            "decision_prompt": d.prompt,
            "source": d.source_name or None,
            "n_options": len(d.options),
            "stuck_guard": fallback,
        }
        pending[0] = line
        run.n_agent_calls += 1
        t = time.time()
        try:
            inner(game, d)
        finally:
            line["latency_s"] = round(time.time() - t, 3)
            line["advanced"] = game._decision_seq != line["decision_seq"]
            pending[0] = None
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            fh.flush()

    names = ["P0", "P1"]
    status, error = "finished", None
    try:
        game = ForgeGame()
        run.game = game
        game.create_game(load_deck(deck_path(cell["seat0"])), load_deck(deck_path(cell["seat1"])),
                         names[0], names[1], python_controls=(seat == 0, seat == 1),
                         seed=int(cell["seed"]), starting_seat=int(cell["starting_seat"]))
        game.set_action_space(cfg.action_space)
        if cfg.mana != "auto":
            game.set_mana_mode(cfg.mana)
        game.play(agent)
        if run.abort_status is not None:
            status = run.abort_status
        elif game.decision_cap_reached:
            status = "decision_cap"
        else:
            err = game.get_error()
            if err:
                status, error = "error", str(err)
    except _Abort as e:
        status, error = e.status, e.detail or None
    except StuckDecisionError as e:
        status, error = "stuck", str(e)
    except Exception as e:   # backend or engine failure: record it, keep the run going
        status, error = "error", f"{type(e).__name__}: {e}"
        rec["traceback"] = traceback.format_exc(limit=8)
    finally:
        fh.close()
        g = run.game
        if g is not None and g._bridge is not None and not g._bridge.isGameOver():
            g._bridge.abortAsDraw()

    winner_seat = None
    turns = None
    g = run.game
    if g is not None and g._java_game is not None:
        outcome = g._java_game.getOutcome()
        if outcome is not None:
            turns = int(outcome.getLastTurnNumber())
            wp = outcome.getWinningPlayer()
            if wp is not None and status == "finished":
                winner_seat = names.index(str(wp.getPlayer().getName()))
        if turns is None:
            turns = _turn(g)
    rec.update(
        status=status,
        error=error,
        timed_out=status == "timeout",
        winner_seat=winner_seat,
        winner=None if winner_seat is None else cell[f"seat{winner_seat}"],
        llm_won=None if winner_seat is None else winner_seat == seat,
        turns=turns,
        seconds=round(time.time() - run.t0, 2),
        n_calls=run.n_calls,
        n_agent_calls=run.n_agent_calls,
        n_decisions=len(run.seqs),
        n_rejections=run.n_rejections,
        n_stuck_guard=run.n_fallbacks,
        max_attempts_on_one_decision=run.max_attempt,
        prompt_tokens=run.prompt_tokens,
        completion_tokens=run.completion_tokens,
        llm_seconds=round(run.llm_seconds, 2),
    )
    return rec


def _turn(game) -> Optional[int]:
    try:
        return int(game._java_game.getPhaseHandler().getTurn())
    except Exception:
        return None


def _git_commit() -> Optional[str]:
    try:
        root = Path(__file__).resolve().parent.parent.parent
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return None


def run(cfg: argparse.Namespace) -> List[Dict]:
    from .. import boot
    from ..forge_bridge import ForgeBridge
    boot()

    decks = ROTATIONS[cfg.rotation]
    for d in decks:
        deck_path(d)  # fail fast on a missing file
    seeds = list(range(cfg.first_seed, cfg.first_seed + cfg.seeds))
    seats = [0, 1] if cfg.llm_seat == "both" else [int(cfg.llm_seat)]
    out = Path(cfg.out)
    out.mkdir(parents=True, exist_ok=True)
    res_path = out / "results.jsonl"
    if not cfg.resume and res_path.exists():
        res_path.unlink()
    done = set()
    if res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                for k in ("model", "action_space", "mana"):
                    if r.get(k) != getattr(cfg, k):
                        raise SystemExit(
                            f"{res_path} holds games with {k}={r.get(k)!r}, not "
                            f"{getattr(cfg, k)!r}: use another --out (or --no-resume)")
                done.add(result_key(r["rotation"], r, r["llm_seat"]))
    todo = [(c, s) for c in cells(decks, seeds) for s in seats
            if result_key(cfg.rotation, c, s) not in done]
    if cfg.limit is not None:
        todo = todo[:cfg.limit]

    meta = {k: v for k, v in vars(cfg).items() if k != "api_key"}
    meta.update(started=time.strftime("%Y-%m-%dT%H:%M:%S%z"), git_commit=_git_commit(),
                forge_jars=[os.path.basename(j) for j in ForgeBridge.find_forge_jars()])
    (out / "run.json").write_text(json.dumps(meta, indent=2, default=str))

    total = len(todo)
    print(f"{cfg.rotation}: {len(decks)} decks, {cfg.seeds} seeds, LLM seat {cfg.llm_seat}, "
          f"{total} games to play ({len(done)} already in {res_path}), "
          f"{cfg.workers} at a time", flush=True)

    lock = threading.Lock()
    running: List[_GameRun] = []
    results: List[Dict] = []
    t_start = time.time()

    def worker(run_: _GameRun) -> None:
        try:
            rec = _play_one(run_, out)
        except Exception as e:  # should not happen; never lose a slot silently
            rec = dict(run_.cell, rotation=cfg.rotation, llm_seat=run_.llm_seat,
                       status="error", error=f"{type(e).__name__}: {e}")
        run_.record = rec
        if rec.get("status") == "interrupted":
            run_.done.set()   # not recorded: replayed on resume
            return
        with lock:
            with res_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            results.append(rec)
            n = len(results)
            el = time.time() - t_start
            print(f"[{n}/{total}] {rec['llm_deck']} vs {rec['opp_deck']} seed={rec['seed']} "
                  f"start={rec['starting_seat']} -> {rec['status']}"
                  f"{'' if rec.get('llm_won') is None else (' LLM won' if rec['llm_won'] else ' LLM lost')}"
                  f" turns={rec.get('turns')} calls={rec.get('n_calls')} {rec.get('seconds')}s"
                  f"  | {n / el * 3600:.1f} games/h", flush=True)
        run_.done.set()

    try:
        while todo or running:
            while todo and len(running) < cfg.workers:
                c, s = todo.pop(0)
                r = _GameRun(c, s, cfg)
                th = threading.Thread(target=worker, args=(r,), daemon=True,
                                      name=f"game-{_file_name(result_key(cfg.rotation, c, s))}")
                running.append(r)
                th.start()
            for r in running:
                if (r.abort_status is None and not r.done.is_set()
                        and time.time() - r.t0 > cfg.time_limit):
                    # Stop it even if it is the Forge AI's turn (no agent call to
                    # raise from): ending the game wakes the waiting Python thread.
                    r.abort_status = "timeout"
                    g = r.game
                    if g is not None and g._bridge is not None:
                        g._bridge.abortAsDraw()
            running = [r for r in running if not r.done.is_set()]
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("interrupted: unfinished games are not recorded and will be replayed on resume",
              flush=True)
        for r in running:
            r.abort_status = "interrupted"
            if r.game is not None and r.game._bridge is not None:
                r.game._bridge.abortAsDraw()
        raise
    return results


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_argument_group("cells (same meaning as ai_baseline)")
    g.add_argument("--rotation", required=True, choices=sorted(ROTATIONS))
    g.add_argument("--seeds", type=int, default=1,
                   help="number of seeds (each seed = 4 games per deck pair and LLM seat)")
    g.add_argument("--first-seed", type=int, default=1)
    g.add_argument("--llm-seat", default="0", choices=["0", "1", "both"],
                   help="seat the LLM pilots (the other is the Forge AI). The cells already "
                        "swap the decks between seats, so 0 covers every deck on the play "
                        "and on the draw; 'both' doubles the games")
    g.add_argument("--limit", type=int, default=None, help="play at most this many games")

    b = ap.add_argument_group("model (OpenAI-compatible server)")
    b.add_argument("--base-url", default="http://localhost:8000/v1")
    b.add_argument("--model", required=True, help="served model name")
    b.add_argument("--api-key", default=None, help="else $OPENAI_API_KEY; not needed for vLLM")
    b.add_argument("--temperature", type=float, default=0.0)
    b.add_argument("--max-tokens", type=int, default=1024)
    b.add_argument("--request-timeout", type=float, default=600.0, help="seconds per HTTP request")

    r = ap.add_argument_group("run settings")
    r.add_argument("--out", required=True, help="output folder")
    r.add_argument("--action-space", default="constrained", choices=["constrained", "unconstrained"],
                   help="constrained: legal moves listed; unconstrained: moves hidden, "
                        "proposed by id/name and corrected")
    r.add_argument("--mana", default="auto", choices=["auto", "ask"])
    r.add_argument("--workers", type=int, default=8,
                   help="games played at the same time (one Python thread each, one JVM)")
    r.add_argument("--time-limit", type=float, default=3600.0,
                   help="seconds before a game is stopped (status 'timeout', no winner)")
    r.add_argument("--max-calls", type=int, default=3000,
                   help="LLM requests per game before it is stopped (status 'call_cap')")
    r.add_argument("--max-attempts", type=int, default=20,
                   help="rejections on one decision before the orchestrator's stuck-guard "
                        "answers it (pass or first legal option); 0 disables the guard")
    r.add_argument("--no-log", action="store_true", help="leave recent game-log lines out of prompts")
    r.add_argument("--no-oracle", action="store_true", help="leave the oracle-text appendix out of prompts")
    r.add_argument("--no-prompts", action="store_true", help="don't store prompts in decisions/")
    r.add_argument("--no-resume", dest="resume", action="store_false")
    return ap


def main(argv=None) -> int:
    cfg = build_parser().parse_args(argv)
    if cfg.max_attempts == 0:
        cfg.max_attempts = None
    try:
        run(cfg)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
