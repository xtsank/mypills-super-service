"""Deterministic subset of the documented Aloe availability API."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PRODUCTS = [
    {"uuid": "d6301e38-a13a-11e4-96bc-00215e3604a4", "stores": [
        {"store_uuid": "pharmacy-a", "price": 100.50, "available_quantity": 1000},
        {"store_uuid": "pharmacy-b", "price": 120.00, "available_quantity": 1000}]},
    {"uuid": "40611117-5496-11e4-88ae-00215e3604a4", "stores": [
        {"store_uuid": "pharmacy-a", "price": 80.00, "available_quantity": 1000},
        {"store_uuid": "pharmacy-b", "price": 90.00, "available_quantity": 1000}]},
]

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/apt-api/api/availables-by-items" or parse_qs(parsed.query).get("page", ["1"]) != ["1"]:
            self.send_error(404)
            return
        payload = json.dumps({"rows_per_page": 500, "quantity_rows": len(PRODUCTS), "quantity_pages": 1, "page": 1, "key": "av", "list": PRODUCTS}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        pass

ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
