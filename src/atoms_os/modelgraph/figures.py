"""Plots and tables a block shows in its Results window.

A block file may define ``_results(v)`` (the leading underscore keeps it out of the Hamilton graph). ``v`` holds
every input and computed number of the current run. It returns a list made with ``plot()`` and ``table()``;
the page draws them with Plotly.
"""


def plot(title, traces, x_title, y_title, note="", layout=None):
    """One chart: Plotly traces plus axis titles; ``layout`` adds or overrides Plotly layout keys."""
    lay = {"xaxis": {"title": {"text": x_title}}, "yaxis": {"title": {"text": y_title}}}
    for k, val in (layout or {}).items():
        lay[k] = {**lay.get(k, {}), **val} if isinstance(val, dict) else val
    return {"type": "plot", "title": title, "data": traces, "layout": lay, "note": note}


def table(title, columns, rows, note=""):
    """One table: column titles and rows of numbers or text."""
    return {"type": "table", "title": title, "columns": columns, "rows": rows, "note": note}


def check_rows(pairs):
    """Rows of a 'model vs published value' table from (label, value as printed in the source, model value).

    The printed decimals set the tolerance: 'match' within half a unit of the last digit ('98.2' accepts
    98.15 to 98.25), 'last digit' within one unit (a rounding difference), otherwise 'DIFFERS'."""
    rows = []
    for label, printed, model in pairs:
        decimals = len(printed.split(".")[1]) if "." in printed else 0
        unit, err = 10 ** -decimals, abs(model - float(printed))
        status = "match" if err <= 0.5 * unit + 1e-9 else "last digit" if err < unit else "DIFFERS"
        rows.append([label, printed, round(model, decimals + 2), status])
    return rows
