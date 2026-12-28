"""python -m human_review — 単独利用のローカルレビュー画面。"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from core.human_review import Conflict, Judgment, Reviews, Selection, catalog

ASSETS = Path(__file__).with_name("review_ui")
PAGES = {
    "/": ("index.html", "text/html"),
    "/review.js": ("review.js", "text/javascript"),
    "/proposal.js": ("proposal.js", "text/javascript"),
    "/review.css": ("review.css", "text/css"),
}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value, mime="application/json"):
        body = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") != [host]:
            return self.reply(403, "接続先を確認してください。")
        reviews = self.server.reviews
        try:
            url = urlsplit(self.path)
            if self.command == "POST":
                if self.path != "/api/decisions" or self.headers.get_all("Origin") != ["http://" + host]:
                    return self.reply(403, "起動時のURLから操作してください。")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536 or self.headers.get_content_type() != "application/json":
                    return self.reply(400, "送信形式が不正です。")
                request = Judgment.model_validate_json(self.rfile.read(size))
                return self.reply(201, reviews.save(request))
            if url.path in self.server.pages:
                return self.reply(200, *self.server.pages[url.path])
            if url.path == "/api/runs":
                return self.reply(200, catalog(reviews.runs))
            if url.path == "/api/review":
                selection = Selection.model_validate(dict(parse_qsl(url.query, keep_blank_values=True)))
                return self.reply(200, reviews.load(selection))
            return self.reply(404, "該当なし")
        except Conflict:
            return self.reply(409, "元の記録または判定が変わりました。入力を控えて再読込してください。")
        except (ValueError, KeyError, TypeError):
            return self.reply(400, "入力または保存記録が不正です。対象・理由・修正内容を確認してください。")
        except OSError:
            return self.reply(500, "ファイルを読み書きできません。空き容量と権限を確認してください。")

    do_GET = do_POST = handle_request


def server(reviews, port=0):
    # 起動中にコードが更新されても、古い API と新しい画面を混在させない。
    pages = {url: ((ASSETS / name).read_bytes(), mime) for url, (name, mime) in PAGES.items()}
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.pages = pages
    httpd.reviews = reviews
    return httpd


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with server(Reviews(), args.port) as httpd:
        print(f"http://127.0.0.1:{httpd.server_port}/  終了: Ctrl+C", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
