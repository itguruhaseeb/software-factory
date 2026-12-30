"""A one-page view of a sample ledger, so the factory's harness has a running app to photograph.

Run it with `./init.sh serve`. Each feature module shows up on the page once a builder has made it.
"""
from __future__ import annotations

import html
import importlib
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

from .ledger import parse_line, total

SAMPLE = """2026-01-03,Food,12.50
2026-01-05,Rent,900
2026-01-09,food ,8.25
2026-01-14,Travel,140
2026-01-20,Books,31.90
2026-02-02,Food,19.10"""


def _section(title: str, body: str) -> str:
    return f"<section><h2>{html.escape(title)}</h2>{body}</section>"


def _table(rows) -> str:
    cells = "".join(f"<tr><td>{html.escape(str(a))}</td><td class=n>{html.escape(str(b))}</td></tr>" for a, b in rows)
    return f"<table>{cells}</table>"


def render() -> str:
    entries = [parse_line(line) for line in SAMPLE.splitlines()]
    parts = [_section("Entries", _table((f"{e.day} {e.category.strip()}", e.amount) for e in entries)
                      + f"<p>Total: <b>{total(entries)}</b></p>")]
    try:
        categories = importlib.import_module("tally.categories")
        parts.append(_section("Totals for each category", _table(categories.by_category(entries).items())))
    except ImportError:
        parts.append(_section("Totals for each category", "<p class=todo>Not built yet.</p>"))
    try:
        dates = importlib.import_module("tally.dates")
        jan = dates.between(entries, "2026-01-01", "2026-01-31")
        parts.append(_section("January only", _table((f"{e.day} {e.category.strip()}", e.amount) for e in jan)))
    except ImportError:
        parts.append(_section("January only", "<p class=todo>Not built yet.</p>"))
    try:
        top = importlib.import_module("tally.top")
        parts.append(_section("Largest two categories", _table(top.top_categories(entries, 2))))
    except ImportError:
        parts.append(_section("Largest two categories", "<p class=todo>Not built yet.</p>"))
    style = ("body{font:15px/1.5 system-ui,sans-serif;margin:32px;color:#1a1a1a;background:#f7f7f5}"
             "section{background:#fff;border:1px solid #e5e5e5;border-radius:10px;padding:14px 18px;margin:0 0 14px;"
             "max-width:520px}h1{font-size:22px}h2{font-size:15px;margin:0 0 8px}table{border-collapse:collapse;width:100%}"
             "td{padding:4px 0;border-bottom:1px solid #eee}.n{text-align:right}.todo{color:#a15c00}")
    return (f"<!doctype html><html><head><meta charset=utf-8><title>tally</title><style>{style}</style></head>"
            f"<body><h1>tally: a small expense ledger</h1>{''.join(parts)}</body></html>")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = render().encode() if self.path in ("/", "/index.html") else b"not found"
        self.send_response(200 if self.path in ("/", "/index.html") else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a) -> None:
        pass


def main() -> None:
    port = int(os.environ.get("PORT", "8765"))
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
