"""Local viewer server: runs a model and serves its graph with a value on every node.

    python -m atoms_os.modelgraph <model package folder> [--port 8770] [--open] [--no-watch]

The graph is read from the code on every request (function name = node, parameter names = inputs), so the
picture cannot drift from the model. Methods are chosen with Hamilton's ``@config.when`` and listed in the
model's METHODS.

Security: the server binds to 127.0.0.1 only and refuses, before anything runs, a request whose Host header is
not this machine's address and port (DNS rebinding) or whose Origin is another site (cross-site requests).
POSTs must be ``application/json`` (a cross-site HTML form cannot send that without a CORS preflight) and
declare a Content-Length between 0 and 1 MB (checked before the body is read), HEAD is refused, and only a
fixed list of page files is served.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import model as engine

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC = {"/index.html", "/results.html", "/sweep.js"}
MAX_BODY = 1_000_000  # bytes; a run request is a few kB


def files_signature(folder, suffixes, skip=("__pycache__", ".git", ".atoms")):
    """Hash of the names and modification times of the files with these suffixes under ``folder``."""
    h = hashlib.sha256()
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in files:
            if os.path.splitext(name)[1] in suffixes:
                f = Path(root) / name
                found.append((f.relative_to(folder).as_posix(), f))
    for rel, f in sorted(found):
        h.update(f"{rel}:{f.stat().st_mtime_ns}".encode())
    return h.hexdigest()[:16]


class App:
    """What one server holds: the model (loaded in the background), its load error, and a version stamp
    that open pages poll so they reload themselves when the model or the page files change."""

    def __init__(self, target):
        self.target = target
        self.model = None
        self.load_error = None
        self.ready = threading.Event()
        self.lock = threading.RLock()  # one model run at a time: external tools and solvers need not be thread-safe
        self.version = str(time.time_ns())

    def load(self):
        try:
            m = engine.Model(self.target)
            with self.lock:
                self.model, self.load_error = m, None
        except Exception as e:  # shown in the page, not hidden
            with self.lock:
                self.model, self.load_error = None, f"{type(e).__name__}: {e}"
        self.version = str(time.time_ns())
        self.ready.set()

    def reload(self):
        """Read the model's files again (after an edit): forget the imported package, then load it anew."""
        with self.lock:
            name = self.model.mod.__name__ if self.model else engine.module_name_for(self.target)
            engine.unload(name)
            self.load()


class Handler(SimpleHTTPRequestHandler):
    app: App = None  # set on the subclass that make_server creates

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def guess_type(self, path):  # ES modules need a JavaScript type; some Windows registries say text/plain
        return "text/javascript" if str(path).endswith(".js") else super().guess_type(path)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # an open window must never keep an old copy
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def _trusted(self):
        """Only this machine's own pages may talk to the server. A forged Host (DNS rebinding) or a page from
        another site (cross-site request) is refused before anything runs."""
        port = self.server.server_address[1]
        ours = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in ours:
            self.send_error(403, "Host not allowed")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin.removeprefix("http://") not in ours:
            self.send_error(403, "Origin not allowed")
            return False
        return True

    def do_HEAD(self):  # the pages never use HEAD
        self.send_error(405)

    def do_GET(self):
        if not self._trusted():
            return
        path = self.path.split("?", 1)[0]  # pages are requested with query strings (results.html?block=...)
        if path == "/api/version":  # open pages poll this and reload themselves when it changes
            return self._json({"version": files_signature(STATIC_DIR, {".html", ".js", ".css"}) + "-" + self.app.version})
        if path == "/":
            self.path = "/index.html"
            return super().do_GET()
        if path in STATIC:
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        # Check the declared length before reading anything: a negative length would make read() wait for the
        # client to close the connection, and a huge one would hold the body in memory.
        try:
            length = int(self.headers.get("Content-Length", "0").strip() or 0)
        except ValueError:
            self.close_connection = True
            return self.send_error(400, "bad Content-Length")
        if length < 0:
            self.close_connection = True
            return self.send_error(400, "bad Content-Length")
        if length > MAX_BODY:
            self.close_connection = True
            return self.send_error(413, "request too large")
        raw = self.rfile.read(length)  # read before any refusal: an unread body makes Windows reset the connection
        if not self._trusted():
            return
        if self.path not in ("/api/run", "/api/sweep", "/api/results"):
            return self.send_error(404)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.send_error(415, "JSON only")
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "bad JSON"}, 400)
        if not self.app.ready.wait(timeout=300):
            return self._json({"error": "The model is still loading. Try again in a moment."})
        with self.app.lock:
            if self.app.load_error:
                return self._json({"error": f"The model failed to load: {self.app.load_error}"})
            return self._post_model(self.app.model, body)

    def _post_model(self, model, body):
        cfg = model.config(body.get("config"))
        if self.path == "/api/sweep":
            from . import sweep  # imports numpy and pymoo; only needed for sweeps
            try:
                ranges = {k: tuple(float(x) for x in v) for k, v in body.get("ranges", {}).items()}
                fixed = {k: float(v) for k, v in body.get("inputs", {}).items() if k not in ranges}
                return self._json(sweep.run_sweep(model, cfg, fixed, ranges, body.get("objectives", {})))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)})
        if self.path == "/api/results":
            try:
                return self._json(engine.results(model, cfg, body.get("inputs", {}), body.get("block", "")))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"})
        try:
            graph = engine.describe(model, cfg)
        except Exception as e:  # a method that does not build is shown, not hidden
            return self._json({"error": f"Graph does not build: {type(e).__name__}: {e}"})
        self._json({"graph": graph, **engine.run(model, cfg, body.get("inputs", {}))})


def make_server(target, port=8770, *, load_now=False):
    """A server for one model on 127.0.0.1. ``port=0`` lets the OS pick a free port.

    The socket is bound first so a browser can connect at once; the model (and Hamilton) loads in a
    background thread unless ``load_now`` is set. Returns (server, app)."""
    app = App(target)
    handler = type("ModelGraphHandler", (Handler,), {"app": app})
    srv = ThreadingHTTPServer(("127.0.0.1", port), partial(handler, directory=str(STATIC_DIR)))
    if load_now:
        app.load()
    else:
        threading.Thread(target=app.load, daemon=True).start()
    return srv, app


def watch(app, stop, interval=1.0):
    """Reload the model when a .py or .json file in its folder changes (the open page then reloads too)."""
    app.ready.wait()
    folder = app.model.folder if app.model else None
    if folder is None:
        return
    last = files_signature(folder, {".py", ".json"})
    while not stop.wait(interval):
        try:
            now = files_signature(folder, {".py", ".json"})
        except OSError:  # a file being written right now
            continue
        if now != last:
            time.sleep(0.3)  # let the writer finish
            last = files_signature(folder, {".py", ".json"})
            app.reload()


def serve(target, port=8770, open_browser=False, watch_files=True):
    srv, app = make_server(target, port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Model graph: {url}  (model: {target})  Ctrl+C to stop.", flush=True)
    stop = threading.Event()
    if watch_files:
        threading.Thread(target=watch, args=(app, stop), daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
