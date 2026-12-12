"""Small, declarative visual vocabulary. Never execute submitted HTML or code."""

from math import isfinite


def text(value, limit=400):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or "<" in value
        or ">" in value
    ):
        raise ValueError("Expected a short, plain-text explainer label")
    return value.strip()


def validate_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError("Expected an explainer object")
    kind = spec.get("kind")
    if kind not in ("process", "timeline", "comparison", "population"):
        raise ValueError("Unknown explainer type")
    result = {"kind": kind, "title": text(spec.get("title"), 160)}
    if kind == "population":
        count, total = spec.get("count"), spec.get("total")
        if (
            type(count) is not int
            or type(total) is not int
            or not 0 <= count <= total
            or not 1 <= total <= 10000
        ):
            raise ValueError("Expected a valid count and population")
        result.update(count=count, total=total, label=text(spec.get("label"), 140))
        return result
    rows = spec.get("rows")
    if not isinstance(rows, list) or not 2 <= len(rows) <= 8:
        raise ValueError("Expected 2–8 explainer rows")
    result["rows"] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Expected explainer row object")
        clean = {"label": text(row.get("label"), 120)}
        if kind == "comparison":
            n = row.get("value")
            if type(n) not in (int, float) or not 0 <= n <= 1e12 or not isfinite(n):
                raise ValueError("Invalid comparison value")
            clean["value"] = n
            result["unit"] = text(spec.get("unit"), 40)
        else:
            clean["detail"] = text(row.get("detail"), 600)
        result["rows"].append(clean)
    if kind == "comparison":
        result["maximum"] = max(row["value"] for row in result["rows"]) or 1
    return result


def stories(payload):
    for section in payload.get("sections", []):
        yield from section["items"]
