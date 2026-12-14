"""Canonical rounding, Python primitive coercion, and Vietnamese display formatting."""

from __future__ import annotations

import math
from typing import Any, Literal, Optional, Union

import numpy as np

NM_STR = "n/m"
NA_STR = "n/a"


def to_py_float(value: Any, *, allow_none: bool = True) -> Optional[float]:
    """Convert numeric values (including NumPy scalars) to finite native Python float."""
    if value is None:
        if allow_none:
            return None
        raise ValueError("None value is not allowed here.")
    if isinstance(value, bool):
        raise TypeError(f"Boolean value cannot be coerced to float: {value!r}")
    if isinstance(value, (int, float, np.integer, np.floating)):
        result = float(value)
    else:
        raise TypeError(f"Unsupported numeric type for float coercion: {type(value).__name__}")
    if math.isnan(result) or math.isinf(result):
        raise ValueError(f"Non-finite float not allowed: {value!r}")
    return 0.0 if result == 0.0 else result


def to_py_int(value: Any) -> int:
    """Convert integer-like values (including NumPy integers) to native Python int."""
    if isinstance(value, bool):
        raise TypeError(f"Boolean value cannot be coerced to int: {value!r}")
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        fval = to_py_float(value, allow_none=False)
        assert fval is not None
        if not fval.is_integer():
            raise ValueError(f"Non-integer float cannot be coerced to int: {value!r}")
        return int(fval)
    raise TypeError(f"Unsupported numeric type for int coercion: {type(value).__name__}")


def safe_div(numerator: Any, denominator: Any, *, scale: float = 1.0) -> Optional[float]:
    """Safely divide two finite numbers, returning None when denominator is zero."""
    num = to_py_float(numerator, allow_none=False)
    den = to_py_float(denominator, allow_none=False)
    sc = to_py_float(scale, allow_none=False)
    assert num is not None and den is not None and sc is not None
    if den == 0.0:
        return None
    res = (num / den) * sc
    if math.isnan(res) or math.isinf(res):
        raise ValueError("Division produced non-finite float.")
    return 0.0 if res == 0.0 else float(res)


def pct_change(w1: Optional[Any], w2: Optional[Any]) -> Optional[float]:
    """Compute week-over-week percentage change ((W2 - W1) / W1 * 100)."""
    if w1 is None or w2 is None:
        return None
    v1 = to_py_float(w1, allow_none=False)
    v2 = to_py_float(w2, allow_none=False)
    assert v1 is not None and v2 is not None
    if v1 == 0.0:
        return None
    res = ((v2 - v1) / v1) * 100.0
    return 0.0 if res == 0.0 else float(res)


def round_half_even(value: Any, ndigits: int = 0) -> Union[int, float]:
    """Round using Python built-in round() (half-even) with negative-zero normalization."""
    val = to_py_float(value, allow_none=False)
    assert val is not None
    if ndigits == 0:
        return int(round(val))
    rounded = float(round(val, ndigits))
    return 0.0 if rounded == 0.0 else rounded


def compute_direction(
    value: Optional[Any], *, flat_epsilon: float = 1e-9
) -> Optional[Literal["up", "down", "flat"]]:
    """Return 'up', 'down', or 'flat' from a numeric delta, or None if value is None."""
    if value is None:
        return None
    val = to_py_float(value, allow_none=False)
    assert val is not None
    if abs(val) <= flat_epsilon:
        return "flat"
    return "up" if val > 0.0 else "down"


def _rounded_float(value: Any, decimals: int) -> float:
    rounded = float(round_half_even(value, decimals))
    return 0.0 if rounded == 0.0 else rounded


def format_int(value: Optional[Any], *, none_str: str = NM_STR) -> str:
    """Format an integer or float rounded half-even with thousands commas."""
    if value is None:
        return none_str
    rounded = round_half_even(value, 0)
    return f"{int(rounded):,}"


def format_decimal(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format a decimal value rounded half-even without trailing negative zero."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, decimals)
    return f"{rounded:.{decimals}f}"


def format_duration_sec(value: Optional[Any], *, none_str: str = NA_STR) -> str:
    """Format duration in seconds to 1 decimal place with 's' suffix."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, 1)
    return f"{rounded:.1f}s"


def format_pct(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format an unsigned level percentage (CTR, CTP, View Share, Exit View)."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, decimals)
    return f"{rounded:.{decimals}f}%"


def format_signed_pct(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format a signed percentage change for tables and chart labels (+3.77%, -5.60%)."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, decimals)
    if rounded == 0.0:
        return f"{0.0:.{decimals}f}%"
    if rounded > 0.0:
        return f"+{rounded:.{decimals}f}%"
    return f"{rounded:.{decimals}f}%"


def format_abs_pct(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format an unsigned magnitude percentage for prose after 'tăng'/'giảm'."""
    if value is None:
        return none_str
    rounded = abs(_rounded_float(value, decimals))
    return f"{rounded:.{decimals}f}%"


def format_signed_pp(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format a signed percentage-point contribution (-1.53pp, +1.65pp)."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, decimals)
    if rounded == 0.0:
        return f"{0.0:.{decimals}f}pp"
    if rounded > 0.0:
        return f"+{rounded:.{decimals}f}pp"
    return f"{rounded:.{decimals}f}pp"


def format_abs_pp(value: Optional[Any], decimals: int = 2, *, none_str: str = NM_STR) -> str:
    """Format an unsigned magnitude percentage-point delta for prose."""
    if value is None:
        return none_str
    rounded = abs(_rounded_float(value, decimals))
    return f"{rounded:.{decimals}f}pp"


def format_ratio_x(value: Optional[Any], decimals: int = 2, *, none_str: str = NA_STR) -> str:
    """Format a multiplier/efficiency ratio with 'x' suffix (e.g. 0.08x, 5.78x)."""
    if value is None:
        return none_str
    rounded = _rounded_float(value, decimals)
    return f"{rounded:.{decimals}f}x"


def resolve_pc_mob_phase(
    pc_click_wow: Optional[float],
    mob_click_wow: Optional[float],
    *,
    flat_eps: float = 0.5,
) -> tuple[str, str]:
    """Classify PC vs Mobile WoW phase alignment into (phase_code, Vietnamese headline)."""
    if pc_click_wow is None or mob_click_wow is None:
        return "mixed", "So sánh Biến động PC vs Mobile"
    pc = to_py_float(pc_click_wow, allow_none=False)
    mob = to_py_float(mob_click_wow, allow_none=False)
    assert pc is not None and mob is not None
    if abs(pc) <= flat_eps and abs(mob) <= flat_eps:
        return "flat", "Ổn định Đồng pha PC & Mobile"
    if (pc > 0.0 and mob < 0.0) or (pc < 0.0 and mob > 0.0):
        return "divergent", "Lệch pha PC vs Mobile"
    if pc > 0.0 and mob > 0.0:
        return "sync_up", "Đồng pha Tăng PC & Mobile"
    if pc < 0.0 and mob < 0.0:
        return "sync_down", "Đồng pha Giảm PC & Mobile"
    return "mixed", "So sánh Biến động PC vs Mobile"
