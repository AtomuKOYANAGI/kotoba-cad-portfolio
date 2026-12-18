"""Local browser adapter for the terminal detail workflow."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Empty, SimpleQueue
from secrets import token_urlsafe
import sys
from threading import Lock, Thread
from urllib.parse import urlsplit
import webbrowser

from .detail_mesh import preview_models
from .drawing import DrawingError
from .model_detail import _source


ASSETS = Path(__file__).with_name("detail_ui")
STATIC = {
    "": ("index.html", "text/html; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "viewer.js": ("viewer.js", "text/javascript; charset=utf-8"),
}


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class DetailBrowser:
    def __init__(self):
        self.lock = Lock()
        self.inputs = SimpleQueue()
        self.round_actions = SimpleQueue()
        self.continuation = None
        self.state = {"phase": "working", "messages": [], "turn": 0, "mesh_version": 0}
        self.mesh = b"{}"
        self.source_drawings = {}
        self.source_models = {}
        self.last_plan = None
        self.source_error = None

    def display(self, message):
        prefix = {"Groq": "assistant", "確認": "confirm"}
        label, separator, body = message.partition("> ")
        role = prefix.get(label) if separator else None
        with self.lock:
            self.state["messages"].append({"role": role or "system", "text": body if role else message})

    def load_source(self, data, name, *, rebuilding, saves_dwg):
        with self.lock:
            self.state.update(source=name, rebuilding=rebuilding, saves_dwg=saves_dwg)
        self.source_drawings, _, previous = _source(data)
        self.last_plan = None
        self.source_error = None
        self.source_models = {}
        try:
            self.source_models = preview_models(self.source_drawings, previous.get("outputs", {}))
        except (ValueError, RuntimeError) as error:
            self.source_error = str(error)
        self._publish_mesh(self.source_models, None, self.source_error)

    def _publish_mesh(self, before, after, error):
        with self.lock:
            version = self.state["mesh_version"] + 1
            self.mesh = _json({"version": version, "before": before, "after": after})
            self.state["mesh_version"] = version
            self.state["preview_error"] = error

    def show_plan(self, result):
        drawings = result["evaluation"]["drawings"]
        detail = result["detail"]
        changes = [item for item in detail["items"] if item["status"] == "applied"]
        if drawings != self.last_plan:
            after, error = None, self.source_error
            if not error:
                try:
                    after = self.source_models if drawings == self.source_drawings else preview_models(
                        drawings, detail["outputs"]
                    )
                except (ValueError, RuntimeError) as failure:
                    error = str(failure)
            self._publish_mesh(self.source_models, after, error)
            self.last_plan = drawings
        with self.lock:
            self.state.update(revision=detail["revision"], changes=changes)

    def wait_for_input(self, confirmation):
        with self.lock:
            self.state.update(phase="ready", confirmation=confirmation, turn=self.state["turn"] + 1)

    def submit(self, text, turn):
        with self.lock:
            if self.state["phase"] != "ready" or turn != self.state["turn"]:
                return False
            self.state.update(phase="working", confirmation="")
            self.state["messages"].append({"role": "user", "text": text})
            self.inputs.put(text)
            return True

    def read(self):
        return _read_queue(self.inputs)

    def finish(self, result, *, continuation=None):
        with self.lock:
            self.continuation = continuation
            self.state.update(phase="done", confirmation="", result=result, can_resume=continuation is not None,
                              turn=self.state["turn"] + 1)

    def end_round(self, turn, *, resume):
        with self.lock:
            if (self.state["phase"] != "done" or turn != self.state["turn"]
                    or (resume and self.continuation is None)):
                return False
            self.state.update(phase="working" if resume else "closed", can_resume=False)
            if resume:
                self.state.update(result=None, changes=[], revision=None)
            return True

    def wait_after_round(self):
        return _read_queue(self.round_actions)


def _read_queue(queue):
    while True:
        try:
            return queue.get(timeout=0.25)
        except Empty:
            pass


def _handler(browser, route):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, status, content=b"", content_type="application/json; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(content)

        def _endpoint(self):
            host = f"127.0.0.1:{self.server.server_port}"
            path = urlsplit(self.path).path
            if self.headers.get("Host") != host or not path.startswith(route):
                return None
            return path.removeprefix(route)

        def do_GET(self):
            endpoint = self._endpoint()
            if endpoint in STATIC:
                filename, media = STATIC[endpoint]
                self._reply(200, (ASSETS / filename).read_bytes(), media)
            elif endpoint in {"state", "mesh"}:
                with browser.lock:
                    body = _json(browser.state) if endpoint == "state" else browser.mesh
                self._reply(200, body)
            else:
                self._reply(404)

        def do_POST(self):
            endpoint = self._endpoint()
            if endpoint not in {"input", "close", "resume"}:
                self._reply(404)
                return
            if (self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                    or self.headers.get_content_type() != "application/json"):
                self._reply(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 20_000:
                    raise ValueError
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, UnicodeError, RecursionError):
                self._reply(400)
                return
            turn = data.get("turn")
            if type(turn) is not int:
                self._reply(400)
                return
            if endpoint != "input":
                resume = endpoint == "resume"
                if not browser.end_round(turn, resume=resume):
                    self._reply(409, b"{}")
                    return
                try:
                    self._reply(200, b"{}")
                finally:
                    browser.round_actions.put(browser.continuation if resume else None)
                return
            message = data.get("text")
            if not isinstance(message, str) or not message.strip() or len(message) > 4000:
                self._reply(400)
                return
            self._reply(200 if browser.submit(message.strip(), turn) else 409, b"{}")

    return Handler


def serve_detail(run, options):
    browser = DetailBrowser()
    route = f"/{token_urlsafe(24)}/"
    with ThreadingHTTPServer(("127.0.0.1", 0), _handler(browser, route)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}{route}"
        print(f"詳細化プレビュー {url}", file=sys.stderr, flush=True)
        print("ブラウザーの「ローカル画面を閉じる」または Ctrl+C で終了します。", file=sys.stderr, flush=True)
        try:
            try:
                webbrowser.open(url)
            except (OSError, webbrowser.Error):
                pass
            while options is not None:
                try:
                    code = run(options, browser=browser)
                except (OSError, ValueError) as error:
                    print(error, file=sys.stderr, flush=True)
                    browser.finish({"status": "error", "error": str(error)},
                                   continuation=options if options.in_place else None)
                    code = 2
                options = browser.wait_after_round()
            return code
        except KeyboardInterrupt:
            return 130
        finally:
            server.shutdown()
            thread.join()
