"""本地麻将牌谱分析工具 HTTP 服务（零第三方依赖）。"""

from __future__ import annotations

import argparse
import json
import mimetypes
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from core import engine, parser, replay

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DEFAULT_DATA_DIR = Path(r"E:\ai\mahjong\out")

_game_cache: dict[str, tuple[float, dict]] = {}


def get_game(path: str, text: str | None = None) -> dict:
    if text is not None:
        return parser.load_game(path or "upload.json", text)
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"牌谱文件不存在：{p}")
    stat = p.stat()
    key = str(p.resolve())
    cached = _game_cache.get(key)
    if cached and cached[0] == stat.st_mtime:
        return cached[1]
    game = parser.load_game(p)
    _game_cache[key] = (stat.st_mtime, game)
    return game


class Handler(BaseHTTPRequestHandler):
    server_version = "MahjongAna/1.0"

    def log_message(self, fmt: str, *args):
        print(f"[HTTP] {fmt % args}")

    def _send(self, status: int, body, content_type: str = "application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return obj

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/models":
                return self._send(200, {"models": engine.list_models()})
            if path == "/api/files":
                query = parse_qs(parsed.query)
                folder = Path(query.get("dir", [""])[0] or str(DEFAULT_DATA_DIR))
                if not folder.is_dir():
                    return self._send(200, {"dir": str(folder), "files": [],
                                            "error": "目录不存在"})
                files = []
                for p in sorted(folder.rglob("*")):
                    if (p.is_file() and p.suffix.lower() in (".json", ".mjson")
                            and p.name.lower() != "meta.json"):
                        files.append({"name": p.name, "size": p.stat().st_size,
                                      "path": str(p)})
                return self._send(200, {"dir": str(folder), "files": files})
            if path == "/api/health":
                return self._send(200, {"ok": True})
            return self._serve_static(path)
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, {"error": str(exc)})

    def _serve_static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return self._send(404, {"error": "页面不存在"}, "text/plain; charset=utf-8")
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix.lower() in (".svg", ".svgz"):
            content_type = "image/svg+xml"
        if content_type.startswith("text/") or content_type in ("application/javascript",):
            content_type += "; charset=utf-8"
        return self._send(200, target.read_bytes(), content_type)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._json_body()
            if parsed.path == "/api/load":
                game = get_game(body.get("path", ""), body.get("text"))
                timeline = replay.build_timeline(game)
                return self._send(200, {
                    "source": game["source"],
                    "source_label": game["source_label"],
                    "players": game["players"],
                    "final_scores": game["final_scores"],
                    "meta": game["meta"],
                    "kyokus": [{k: v for k, v in k.items() if k != "events"}
                               for k in game["kyokus"]],
                    "timeline": timeline,
                })
            if parsed.path == "/api/analyze":
                path = body.get("path", "")
                text = body.get("text")
                game = get_game(path, text)
                seat = int(body.get("seat", 0))
                models = body.get("models") or []
                if not isinstance(models, list) or not models:
                    models = [engine.list_models()[0]["name"]]
                max_options = max(1, min(10, int(body.get("max_options", 5))))
                timeline = replay.build_timeline(game)
                lookup = {(t["kyoku_index"], t["ply"]): t for t in timeline}
                results = {}
                for name in models:
                    result = engine.analyze(game, seat, str(name), max_options)
                    for d in result["decisions"]:
                        snap = lookup.get((d["kyoku_index"], d["ply"]), {})
                        d["hand"] = snap.get("hands", [])[seat] if snap.get("hands") else None
                        d["dora"] = snap.get("dora", [])
                        d["scores"] = snap.get("scores", [])
                    results[str(name)] = result
                return self._send(200, {
                    "source": game["source"],
                    "source_label": game["source_label"],
                    "players": game["players"],
                    "final_scores": game["final_scores"],
                    "kyokus": [{k: v for k, v in k.items() if k != "events"}
                               for k in game["kyokus"]],
                    "timeline": timeline,
                    "seat": seat,
                    "models": results,
                })
            return self._send(404, {"error": "接口不存在"})
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, {"error": f"{type(exc).__name__}: {exc}"})


def main():
    global DEFAULT_DATA_DIR
    parser_args = argparse.ArgumentParser(description="本地麻将牌谱分析工具")
    parser_args.add_argument("--host", default="127.0.0.1")
    parser_args.add_argument("--port", type=int, default=8765)
    parser_args.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    args = parser_args.parse_args()
    DEFAULT_DATA_DIR = Path(args.data_dir)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"麻将牌谱分析工具已启动：http://{args.host}:{args.port}/")
    print(f"默认牌谱目录：{DEFAULT_DATA_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
