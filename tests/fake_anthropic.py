"""Faux serveur « API Messages » local : enregistre les requêtes du SDK et renvoie des réponses programmées."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class FakeAnthropic:
    def __init__(self, responses):
        """responses : liste de (status, dict_json, headers) consommée dans l'ordre (la dernière est répétée)."""
        self.responses = list(responses)
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                status, payload, hdr = outer.responses.pop(0) if len(outer.responses) > 1 else outer.responses[0]
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                for k, v in (hdr or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def message(text, stop="end_turn", model="claude-opus-5-5", usage=(1234, 456)):
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": model, "stop_reason": stop, "stop_sequence": None,
            "content": [{"type": "text", "text": text}], "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}}


def error(kind, msg):
    return {"type": "error", "error": {"type": kind, "message": msg}}
