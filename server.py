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
                self._send(200, engine.graph_info())  # 毎回 settings.yaml と graphs/*.yaml を読み直す
            except Exception as ex:  # noqa: BLE001
                self._send(500, {"error": f"設定（settings.yaml / graphs/）の読み込みに失敗: {ex}"})
        elif self.path == "/api/status":
            st = engine.status_snapshot()
            try:
                st["features"] = engine.features_view()
            except Exception as ex:  # noqa: BLE001
                st["features_error"] = f"features.yaml の読み込みに失敗: {ex}"
            self._send(200, st)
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

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_POST(self):
        if self.path == "/api/run":      # {"only": "機能id"} で1機能だけ。省略で作れる機能を全部
            self._send(200, {"started": engine.run_async(self._body().get("only"))})
        elif self.path == "/api/reset":  # {"id": "機能id"} で1機能だけ。省略で全部
            self._send(200, {"reset": engine.reset(self._body().get("id"))})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"viewer: http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
