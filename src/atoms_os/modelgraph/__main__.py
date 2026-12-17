"""Open the model graph viewer for a model package.

    python -m atoms_os.modelgraph examples/modelgraph/demo_satellite [--port 8770] [--open] [--no-watch]
"""
import argparse

from .server import serve


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m atoms_os.modelgraph", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", help="model package folder, .py file or importable module name")
    ap.add_argument("--port", type=int, default=8770, help="0 = any free port")
    ap.add_argument("--open", action="store_true", help="open the page in the default browser")
    ap.add_argument("--no-watch", action="store_true", help="do not reload the model when its files change")
    a = ap.parse_args(argv)
    serve(a.model, a.port, open_browser=a.open, watch_files=not a.no_watch)


if __name__ == "__main__":
    main()
