"""Dependency-free parser shared by remote calibration and platform diagnostics."""


def parse_prometheus(text: str, wanted: tuple[str, ...]) -> dict[str, float]:
    """Return the wanted series from an exposition payload, summing their labels.

    Labelled series are summed per name because the question is how much of a thing
    is retained in total, not per function; a per-function breakdown would grow with
    the name history the campaign is trying to prove bounded. Series absent from the
    payload are simply absent from the result: a profile that never loaded a module
    has no such population, and inventing a zero would claim an observation that was
    never made.
    """
    totals: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        head, _, value = line.rpartition(" ")
        name = head.split("{", 1)[0].strip() or head.strip()
        if name not in wanted:
            continue
        try:
            totals[name] = totals.get(name, 0.0) + float(value)
        except ValueError:
            continue
    return totals
