import math
from typing import Any, Optional


def sanitize_finite_float(value: Any) -> Optional[float]:
    """Convert value to a finite float, returning None for None, booleans, NaN, Inf, or invalid inputs."""
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return numeric
