"""modelgraph: a first-principles system model where one function is one physical quantity.

The model is code (a package of Apache Hamilton blocks). The graph, the values on every node, the method
choices, the sweeps and the Pareto fronts are all read from that code, so the picture never drifts from it.

    from atoms_os.modelgraph import Model, describe, run
    m = Model("examples/modelgraph/demo_satellite")
    cfg = m.config()                    # default method for every setting
    print(run(m, cfg)["values"])        # every input and output, by name

Needs the optional extra: pip install "atoms-os[modelgraph]" (sf-hamilton, numpy, pymoo).
Hamilton is imported only when a model loads, so importing this package is cheap.
"""
from .model import Model, common_block, describe, module_name_for, results, run

__all__ = ["Model", "common_block", "describe", "module_name_for", "results", "run"]
