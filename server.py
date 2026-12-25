"""実行状況ビューアのサーバー。  python server.py  →  http://localhost:8765"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import engine

PORT = 8765
VIEWER = Path(__file__).parent / "viewer" / "index.html"
GAME_DIR = Path(__file__).parent / "game"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".png": "image/png", ".svg": "image/svg+xml", ".json": "application/json"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, VIEWER.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/graph":
            try:
                self._send(200, engine.graph_info())  # 毎回 graph.yaml を読み直す
            except Exception as ex:  # noqa: BLE001
                self._send(500, {"error": f"graph.yaml の読み込みに失敗: {ex}"})
        elif self.path == "/api/status":
            self._send(200, engine.status_snapshot())
        elif self.path.startswith("/game/"):
            name = self.path[len("/game/"):].split("?")[0] or "index.html"
            f = (GAME_DIR / name).resolve()
            if GAME_DIR.resolve() in f.parents and f.is_file():
                self._send(200, f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"))
            else:
                self._send(404, "まだゲームがありません。実行して実装させてください。".encode("utf-8"),
                           "text/plain; charset=utf-8")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/run":
            self._send(200, {"started": engine.run_async()})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"viewer: http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
