"""
Puzzle evaluation track: run an LLM (or a baseline) on Forge's bundled puzzles
and record, per puzzle, whether it was solved, how many illegal answers it gave,
and every decision it made.

Run from the repository root with the JPype venv::

    PY=/home/benjamin/work/vens/llamagic_venv/bin/python

    # Forge AI baseline on all 345 "win this turn" puzzles (no LLM needed)
    $PY -m python_wrapper.eval_puzzles --backend forge-ai --out runs/puzzles_forge_ai

    # A model served by vLLM / LM Studio / llama.cpp (OpenAI-compatible API)
    $PY -m python_wrapper.eval_puzzles --backend openai \\
        --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct \\
        --out runs/puzzles_qwen7b

Outputs (in ``--out``)::

    run.json                  run configuration (args, git commit, Forge version, puzzle ids)
    results.jsonl             one line per puzzle (see RESULT FIELDS below)
    decisions/<id>.jsonl      one line per agent call (prompt, reply, rejection...)
    summary.json              solve rate overall and per difficulty, illegal-answer rate

Re-running with the same ``--out`` skips puzzles already in results.jsonl
(``--no-resume`` to start over).

RESULT FIELDS (results.jsonl)
    puzzle_id, name, goal, turns, difficulty      puzzle metadata
    status        solved | failed | stuck | decision_cap | timeout | error
    solved        bool (status == "solved"): the engine declared the solver the winner
    n_calls       agent calls (LLM requests), including re-asks after rejections
    n_decisions   distinct engine decisions answered
    n_rejections  answers rejected as illegal/unparsable (each re-asked)
    max_attempts_on_one_decision
    wall_s, end_turn, end_reason, solver_life, opponent_life, error
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import threading
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "python_wrapper"

from .puzzles import PuzzleGame, PuzzleInfo, list_puzzles, PRESETS, DIFFICULTY_ORDER
from .llm_agent import LLMAgent
from .action_space import normalize_action_space


class _Abort(Exception):
    """Raised inside the agent to stop a puzzle (stuck / cap / timeout)."""

    def __init__(self, status: str, detail: str = ""):
        super().__init__(detail or status)
        self.status = status
        self.detail = detail


@dataclass
class PuzzleRunConfig:
    action_space: Optional[str] = None  # "constrained" (default; legal moves listed) | "unconstrained"
    blind: Optional[bool] = None        # deprecated alias: True = "unconstrained"
    mana: str = "auto"                  # "auto" | "ask"
    max_rejections: int = 20            # rejections on ONE decision before "stuck"
    max_calls: int = 300                # agent calls per puzzle before "decision_cap"
    timeout_s: float = 1800.0           # wall clock per puzzle before "timeout"
    log_prompts: bool = True            # store full prompts in decisions/*.jsonl
    include_log: bool = True            # recent game-log lines in the prompt
    oracle: bool = True                 # oracle-text appendix in the prompt


    def __post_init__(self):
        self.action_space = normalize_action_space(self.action_space, self.blind)
        # kept in sync (and written to run.json) for readers of older logs
        self.blind = self.action_space == "unconstrained"


@dataclass
class _Recorder:
    """Wraps an agent; counts calls/rejections and logs every exchange."""
    agent: Callable
    cfg: PuzzleRunConfig
    log_fh: Optional[object] = None
    t0: float = field(default_factory=time.time)
    n_calls: int = 0
    n_rejections: int = 0
    max_attempt: int = 0
    seqs: set = field(default_factory=set)
    _pending: Optional[dict] = None

    def on_exchange(self, prompt: str, reply: str) -> None:
        if self._pending is not None:
            self._pending["prompt"] = prompt if self.cfg.log_prompts else None
            self._pending["reply"] = reply

    def __call__(self, game, d) -> None:
        if d.rejection_reason:
            self.n_rejections += 1
        self.max_attempt = max(self.max_attempt, d.attempt)
        if d.attempt >= self.cfg.max_rejections:
            raise _Abort("stuck", f"{d.attempt} rejections on one {d.type.value} decision; "
                                  f"last reason: {d.rejection_reason}")
        if self.n_calls >= self.cfg.max_calls:
            raise _Abort("decision_cap", f"{self.n_calls} agent calls")
        if time.time() - self.t0 > self.cfg.timeout_s:
            raise _Abort("timeout", f"{time.time() - self.t0:.0f}s")
        self.seqs.add(game._decision_seq)
        rec = {
            "call": self.n_calls,
            "decision_seq": game._decision_seq,
            "t": round(time.time() - self.t0, 3),
            "type": d.type.value,
            "player_id": d.player_id,
            "attempt": d.attempt,
            "previous_rejection": d.rejection_reason or None,
            "decision_prompt": d.prompt,
            "source": d.source_name or None,
            "n_options": len(d.options),
        }
        self._pending = rec
        self.n_calls += 1
        t = time.time()
        try:
            self.agent(game, d)
        finally:
            rec["latency_s"] = round(time.time() - t, 3)
            rec["advanced"] = game._decision_seq != rec["decision_seq"]
            self._pending = None
            if self.log_fh is not None:
                self.log_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self.log_fh.flush()


def make_llm_agent(complete: Callable[[str], str], briefing: str,
                   cfg: PuzzleRunConfig, recorder_ref: list) -> LLMAgent:
    """An LLMAgent whose prompts start with the puzzle statement."""
    def complete_with_goal(prompt: str) -> str:
        return complete(briefing + "\n\n" + prompt)

    def on_exchange(prompt, reply):
        if recorder_ref:
            recorder_ref[0].on_exchange(briefing + "\n\n" + prompt, reply)

    # max_attempts=None: no orchestrator fallback; a looping model is scored
    # "stuck" by the recorder instead of being rescued.
    return LLMAgent(complete_with_goal, include_log=cfg.include_log,
                    oracle=cfg.oracle, on_exchange=on_exchange, max_attempts=None)


def run_puzzle(pz: PuzzleInfo,
               complete: Optional[Callable[[str], str]] = None,
               cfg: Optional[PuzzleRunConfig] = None,
               decisions_path: Optional[Path] = None,
               agent_factory: Optional[Callable] = None) -> dict:
    """
    Run one puzzle and return its result record.

    Args:
        pz: the puzzle.
        complete: ``prompt -> reply`` LLM function. ``None`` = Forge AI solves
            it (baseline; no decisions are logged).
        cfg: run settings.
        decisions_path: where to write the per-call JSONL log.
        agent_factory: advanced: ``(game, briefing) -> agent`` to evaluate a
            custom agent instead of :class:`LLMAgent`.
    """
    cfg = cfg or PuzzleRunConfig()
    t0 = time.time()
    res = {"puzzle_id": pz.id, "name": pz.name, "goal": pz.goal, "turns": pz.turns,
           "difficulty": pz.difficulty, "human_control": pz.human_control}
    if complete is not None or agent_factory is not None:
        res["action_space"] = cfg.action_space
    game = None
    rec = None
    fh = None
    try:
        game = PuzzleGame()
        if complete is None and agent_factory is None:
            game.start_puzzle(pz, solver="ai", wait=False)
            if not game.wait_until_over(cfg.timeout_s):
                raise _Abort("timeout", f"Forge AI did not finish within {cfg.timeout_s:.0f}s")
        else:
            game.start_puzzle(pz, solver="python")
            game.set_action_space(cfg.action_space)
            if cfg.mana != "auto":
                game.set_mana_mode(cfg.mana)
            ref: list = []
            if agent_factory is not None:
                agent = agent_factory(game, game.briefing)
            else:
                agent = make_llm_agent(complete, game.briefing, cfg, ref)
            if decisions_path is not None:
                decisions_path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(decisions_path, "w", encoding="utf-8")
            rec = _Recorder(agent, cfg, log_fh=fh, t0=t0)
            ref.append(rec)
            game.play(rec)
        out = game.outcome()
        res["status"] = "solved" if out["solved"] else "failed"
        res["error"] = out.get("error")
        if res["error"]:
            res["status"] = "error"
    except _Abort as e:
        res["status"] = e.status
        res["error"] = e.detail
        if game is not None:
            game.abandon()
    except Exception as e:  # engine or backend failure: keep going
        res["status"] = "error"
        res["error"] = f"{type(e).__name__}: {e}"
        res["traceback"] = traceback.format_exc(limit=8)
        if game is not None and game._bridge is not None:
            game.abandon()
    finally:
        if fh is not None:
            fh.close()
    res["solved"] = res["status"] == "solved"
    if game is not None and game._java_game is not None:
        try:
            o = game.outcome()
            res.update(end_turn=o["turn"], end_reason=o["end_reason"],
                       solver_life=o["solver_life"], opponent_life=o["opponent_life"])
        except Exception:
            pass
    if rec is not None:
        res.update(n_calls=rec.n_calls, n_decisions=len(rec.seqs),
                   n_rejections=rec.n_rejections,
                   max_attempts_on_one_decision=rec.max_attempt)
    res["wall_s"] = round(time.time() - t0, 2)
    return res


# ---------------------------------------------------------------------------
# Batch runner
# ---------------------------------------------------------------------------

def summarize(results: List[dict]) -> dict:
    """Solve rate overall / per difficulty / per status, illegal-answer rate."""
    def block(rs):
        n = len(rs)
        solved = sum(r["solved"] for r in rs)
        calls = sum(r.get("n_calls", 0) for r in rs)
        rej = sum(r.get("n_rejections", 0) for r in rs)
        return {"n": n, "solved": solved,
                "solve_rate": round(solved / n, 4) if n else None,
                "n_calls": calls, "n_rejections": rej,
                "rejection_rate": round(rej / calls, 4) if calls else None}
    by_diff = defaultdict(list)
    by_status = defaultdict(int)
    for r in results:
        by_diff[r.get("difficulty") or "?"].append(r)
        by_status[r["status"]] += 1
    order = {d: i for i, d in enumerate(DIFFICULTY_ORDER)}
    return {"overall": block(results),
            "by_difficulty": {d: block(by_diff[d])
                              for d in sorted(by_diff, key=lambda x: order.get(x, 99))},
            "by_status": dict(by_status)}


def _git_commit() -> Optional[str]:
    try:
        root = Path(__file__).resolve().parent.parent
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return None


def make_complete(args) -> Optional[Callable[[str], str]]:
    from . import local_llm
    b = args.backend
    if b == "forge-ai":
        return None
    if b == "openai":
        return local_llm.openai_compat_complete(
            base_url=args.base_url, model=args.model,
            api_key=args.api_key or os.environ.get("OPENAI_API_KEY"),
            temperature=args.temperature, max_tokens=args.max_tokens)
    if b == "ollama":
        return local_llm.ollama_complete(model=args.model, temperature=args.temperature)
    if b == "transformers":
        return local_llm.transformers_complete(args.model, temperature=args.temperature,
                                               max_new_tokens=args.max_tokens)
    raise SystemExit(f"unknown backend {b}")


def run_batch(puzzles: List[PuzzleInfo], complete: Optional[Callable[[str], str]],
              out_dir: Path, cfg: PuzzleRunConfig, meta: Optional[dict] = None,
              resume: bool = True, verbose: bool = True, workers: int = 1) -> dict:
    """Run many puzzles, appending to ``out_dir/results.jsonl``; returns the summary.

    ``workers > 1`` plays that many puzzles at the same time in this JVM, one
    Python thread each (all sharing ``complete``, which must be thread-safe, as
    :func:`local_llm.openai_compat_complete` is). results.jsonl is then in
    completion order, not puzzle order; summary.json is unaffected.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    res_path = out_dir / "results.jsonl"
    done: Dict[str, dict] = {}
    if resume and res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                done[r["puzzle_id"]] = r
    elif res_path.exists():
        res_path.unlink()
    from .forge_bridge import ForgeBridge
    run_meta = dict(meta or {})
    run_meta.update(
        started=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        git_commit=_git_commit(),
        config=cfg.__dict__,
        puzzle_ids=[p.id for p in puzzles],
    )
    run_meta["forge_jars"] = [os.path.basename(j) for j in ForgeBridge.find_forge_jars()]
    (out_dir / "run.json").write_text(json.dumps(run_meta, indent=2, default=str))

    todo = [(i, pz) for i, pz in enumerate(puzzles, 1) if pz.id not in done]
    lock = threading.Lock()

    with open(res_path, "a", encoding="utf-8") as fh:
        def one(item) -> None:
            i, pz = item
            dpath = out_dir / "decisions" / f"{pz.id}.jsonl" if complete is not None else None
            r = run_puzzle(pz, complete, cfg, decisions_path=dpath)
            with lock:
                done[pz.id] = r
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                fh.flush()
                if verbose:
                    extra = ""
                    if "n_calls" in r:
                        extra = f" calls={r['n_calls']} rejected={r['n_rejections']}"
                    print(f"[{i}/{len(puzzles)}] {pz.id:<14} {pz.difficulty:<9} "
                          f"{r['status']:<12} {r['wall_s']:>6.1f}s{extra}"
                          + (f"  ({r['error'][:80]})" if r.get("error") else ""), flush=True)

        if workers <= 1:
            for item in todo:
                one(item)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for f in [pool.submit(one, item) for item in todo]:
                    f.result()
    results = [done[p.id] for p in puzzles if p.id in done]
    summary = summarize(results)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sel = ap.add_argument_group("puzzle selection")
    sel.add_argument("--preset", default="win-this-turn", choices=sorted(PRESETS),
                     help="named puzzle set (default: win-this-turn = goal Win, 1 turn)")
    sel.add_argument("--ids", nargs="*", help="only these puzzle ids (e.g. PS_GRN1 PS_M193)")
    sel.add_argument("--difficulty", nargs="*", help="e.g. Common Uncommon")
    sel.add_argument("--limit", type=int, help="first N puzzles after filtering")
    sel.add_argument("--puzzle-dir", help="folder of .pzl files (default: Forge's)")

    be = ap.add_argument_group("solver backend")
    be.add_argument("--backend", default="forge-ai",
                    choices=["forge-ai", "openai", "ollama", "transformers"])
    be.add_argument("--model", default="", help="model name / id")
    be.add_argument("--base-url", default="http://localhost:8000/v1", help="openai backend URL")
    be.add_argument("--api-key", default=None, help="openai backend key (else $OPENAI_API_KEY)")
    be.add_argument("--temperature", type=float, default=0.0)
    be.add_argument("--max-tokens", type=int, default=1024)

    rc = ap.add_argument_group("run settings")
    rc.add_argument("--out", required=True, help="output folder")
    rc.add_argument("--action-space", default=None, choices=["constrained", "unconstrained"],
                    help="constrained (default): legal moves listed; unconstrained: "
                         "moves hidden, proposed by id/name and corrected")
    rc.add_argument("--blind", action="store_true",
                    help="deprecated alias of --action-space unconstrained")
    rc.add_argument("--mana", default="auto", choices=["auto", "ask"])
    rc.add_argument("--max-rejections", type=int, default=20,
                    help="rejections on one decision before the puzzle counts as 'stuck'")
    rc.add_argument("--max-calls", type=int, default=300)
    rc.add_argument("--timeout", type=float, default=1800.0, help="seconds per puzzle")
    rc.add_argument("--no-prompts", action="store_true", help="don't store prompts in the logs")
    rc.add_argument("--no-resume", action="store_true")
    rc.add_argument("--workers", type=int, default=1,
                    help="puzzles played at the same time (one thread each, one JVM); "
                         "with vLLM, 8-16 keeps the GPU busy")
    args = ap.parse_args(argv)

    puzzles = list_puzzles(directory=args.puzzle_dir, preset=args.preset,
                           difficulty=args.difficulty, ids=args.ids)
    if args.limit:
        puzzles = puzzles[:args.limit]
    if not puzzles:
        raise SystemExit("no puzzle matches the selection")

    from . import boot
    boot()
    cfg = PuzzleRunConfig(action_space=normalize_action_space(
                              args.action_space, True if args.blind else None),
                          mana=args.mana,
                          max_rejections=args.max_rejections, max_calls=args.max_calls,
                          timeout_s=args.timeout, log_prompts=not args.no_prompts)
    complete = make_complete(args)
    meta = {k: v for k, v in vars(args).items() if k != "api_key"}
    summary = run_batch(puzzles, complete, Path(args.out), cfg, meta=meta,
                        resume=not args.no_resume, workers=args.workers)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
