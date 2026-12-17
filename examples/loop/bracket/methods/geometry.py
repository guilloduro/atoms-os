"""Geometry stage of the bracket example: a solid rectangular section, width b and height h (bending about the
axis parallel to b). Standard section properties: A = b h, I = b h^3 / 12, outer fibre c = h / 2."""


def run(inputs: dict) -> dict:
    b = inputs["b"] / 1000.0          # mm -> m
    h = inputs["h"] / 1000.0
    area = b * h
    return {"area": area, "I": b * h ** 3 / 12.0, "c": h / 2.0, "mass": inputs["rho"] * area * inputs["L"]}
