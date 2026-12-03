"""
Remote game server - host a Forge game that a remote machine plays over HTTP.

This machine runs the engine; the remote machine runs the LLM/orchestrator and
connects with :class:`python_wrapper.remote_client.RemoteForgeGame` (or any
HTTP client). The wire protocol is a thin JSON mirror of the local decision
API, so nothing here adds coupling to Forge itself.

Run::

    /path/to/venv/python -m python_wrapper.remote_server --host 0.0.0.0 \
        --port 8736 --token SECRET

Endpoints (JSON bodies; ``Authorization: Bearer <token>`` when a token is set):

- ``POST /new_game``   {deck, opponent_deck, opponent, action_space, mana_mode, ...}
                        (action_space: "constrained" | "unconstrained"; the
                        deprecated boolean ``blind`` is still accepted)
- ``GET  /decision``   -> the pending decision + a server-built fair prompt
- ``POST /answer``     {kind: select|pairs|number|text|flag|pass|play|choice|
                        pairs_ref|reject, ...} -> applies it, returns the next
                        decision payload (rejections included, never AI-resolved)
- ``GET  /state?viewpoint=N`` -> that player's legal view (omit viewpoint for
                        the omniscient debug view)
- ``GET  /status``     -> one-line summary

Security: there is no TLS. Bind to 127.0.0.1 and use an SSH tunnel, or at
minimum set ``--token`` on a trusted network.
"""

import dataclasses
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import urlparse, parse_qs

from .decisions import Decision


class RemoteGameHost:
    """Owns the single hosted game and serializes access to it."""

    def __init__(self):
        self.game = None
        self.lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------

    def new_game(self, params: dict) -> dict:
        from .forge_bridge import boot
        from .game_interface import ForgeGame
        from .mcp_server import _parse_decklist
        boot()
        deck = _parse_decklist(params.get("deck", "burn"))
        opp_deck = _parse_decklist(params.get("opponent_deck", "bears"))
        opponent = str(params.get("opponent", "ai")).lower()
        controls = (True, opponent != "ai")
        g = ForgeGame().create_game(
            deck, opp_deck,
            str(params.get("your_name", "Remote")),
            str(params.get("opponent_name", "Opponent")),
            python_controls=controls)
        if str(params.get("mana_mode", "auto")) == "ask":
            g.set_mana_mode("ask")
        from .action_space import normalize_action_space
        g.set_action_space(normalize_action_space(params.get("action_space"),
                                                  params.get("blind")))
        self.game = g
        return self.payload()

    # -- wire payloads ---------------------------------------------------

    def payload(self) -> dict:
        """The full current situation, shipped after every request."""
        g = self.game
        if g is None:
            return {"error": "no game in progress; POST /new_game first"}
        d = g.current_decision
        if d is None or g.is_game_over():
            return {
                "game_over": True,
                "winner": g.winner_name,
                "engine_error": g.get_error(),
                "decision": None,
                "prompt": None,
            }
        from .render import build_prompt
        return {
            "game_over": False,
            "winner": None,
            "engine_error": g.get_error(),
            "decision": _decision_to_dict(d),
            "prompt": build_prompt(g, d, include_log=True),
        }

    def answer(self, body: dict) -> dict:
        g = self.game
        if g is None:
            return {"error": "no game in progress; POST /new_game first"}
        if g.current_decision is None:
            return self.payload()
        kind = str(body.get("kind", ""))
        if kind == "select":
            g.respond_select(*[int(i) for i in body.get("indices", [])])
        elif kind == "pairs":
            g.respond_pairs([(int(a), int(b)) for a, b in body.get("pairs", [])])
        elif kind == "number":
            g.respond_number(int(body.get("n", 0)))
        elif kind == "text":
            g.respond_text(str(body.get("text", "")))
        elif kind == "flag":
            g.respond_flag(bool(body.get("value", False)))
        elif kind == "pass":
            g.respond_pass()
        elif kind == "play":
            g.respond_play(_ref(body.get("ref")))
        elif kind == "choice":
            g.respond_choice(*[_ref(r) for r in body.get("refs", [])])
        elif kind == "pairs_ref":
            g.respond_pairs_ref([(_ref(a), _ref(b)) for a, b in body.get("pairs", [])])
        elif kind == "reject":
            g.reject(str(body.get("reason", "rejected by the orchestrator")))
        else:
            return {"error": f"unknown answer kind: {kind!r}"}
        return self.payload()

    def state(self, viewpoint: Optional[int]) -> dict:
        g = self.game
        if g is None:
            return {"error": "no game in progress; POST /new_game first"}
        st = g.get_state(viewpoint=viewpoint)
        return json.loads(json.dumps(st.to_dict(), default=str))

    def status(self) -> dict:
        g = self.game
        if g is None:
            return {"status": "no game"}
        if g.is_game_over():
            return {"status": "game over", "winner": g.winner_name}
        st = g.get_state()
        d = g.current_decision
        return {
            "status": "in progress",
            "turn": st.turn,
            "phase": st.phase.name,
            "life": {p.name: p.life for p in st.players},
            "pending": d.type.value if d else None,
            "pending_player": d.player_id if d else None,
        }


def _ref(x):
    if x is None:
        return None
    s = str(x).strip()
    return int(s) if s.lstrip("-").isdigit() else s


def _decision_to_dict(d: Decision) -> dict:
    dd = dataclasses.asdict(d)
    dd["type"] = d.type.value
    return dd


def make_handler(host: RemoteGameHost, token: Optional[str]):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _authed(self) -> bool:
            if not token:
                return True
            return self.headers.get("Authorization", "") == f"Bearer {token}"

        def _send(self, code: int, obj: dict):
            data = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode())
            except Exception:
                return {}

        def do_GET(self):
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            path = urlparse(self.path)
            try:
                with host.lock:
                    if path.path == "/decision":
                        return self._send(200, host.payload())
                    if path.path == "/state":
                        q = parse_qs(path.query)
                        vp = q.get("viewpoint", [None])[0]
                        return self._send(200, host.state(
                            int(vp) if vp is not None else None))
                    if path.path == "/status":
                        return self._send(200, host.status())
                return self._send(404, {"error": "unknown endpoint"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_POST(self):
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            path = urlparse(self.path)
            body = self._body()
            try:
                with host.lock:
                    if path.path == "/new_game":
                        return self._send(200, host.new_game(body))
                    if path.path == "/answer":
                        return self._send(200, host.answer(body))
                return self._send(404, {"error": "unknown endpoint"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def serve(host_addr: str = "127.0.0.1", port: int = 8736,
          token: Optional[str] = None) -> ThreadingHTTPServer:
    """Create (but do not block on) the HTTP server; call serve_forever()."""
    host = RemoteGameHost()
    httpd = ThreadingHTTPServer((host_addr, port), make_handler(host, token))
    httpd.game_host = host  # for tests / embedding
    return httpd


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Forge MTG remote game server.")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (0.0.0.0 for remote; prefer SSH tunnels)")
    ap.add_argument("--port", type=int, default=8736)
    ap.add_argument("--token", default=None,
                    help="shared secret; clients send Authorization: Bearer <token>")
    args = ap.parse_args()
    httpd = serve(args.host, args.port, args.token)
    print(f"forge-mtg remote server on http://{args.host}:{args.port} "
          f"({'token required' if args.token else 'NO AUTH — trusted networks only'})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
