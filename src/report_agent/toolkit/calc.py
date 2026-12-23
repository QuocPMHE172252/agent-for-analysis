"""Safe AST-based arithmetic calculator tool (no eval/exec) with ToolLedger recording."""

from __future__ import annotations

import ast
import math
from typing import Literal, Optional, Sequence

from report_agent.toolkit.envelope import ToolLedger, ToolResult, get_standard_caveats

MAX_EXPR_LENGTH = 500
MAX_AST_DEPTH = 32
_ALLOWED_FUNCS: frozenset[str] = frozenset({"round", "abs"})
_COMMON_FORMULA_CONSTANTS: frozenset[float] = frozenset({0.0, 1.0, 2.0, 7.0, 14.0, 25.0, 50.0, 100.0})


class CalcError(ValueError):
    """Raised when a calc expression is invalid or uses disallowed syntax."""


def _check_depth(node: ast.AST, depth: int = 0) -> None:
    if depth > MAX_AST_DEPTH:
        raise CalcError(f"Biểu thức quá sâu (vượt quá độ sâu tối đa {MAX_AST_DEPTH}).")
    for child in ast.iter_child_nodes(node):
        _check_depth(child, depth + 1)


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError(f"Chỉ cho phép hằng số int/float (không hỗ trợ {type(node.value).__name__}).")
        val = float(node.value)
        if math.isnan(val) or math.isinf(val):
            raise CalcError("Không cho phép giá trị NaN hoặc Infinity.")
        return val

    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise CalcError(f"Toán tử một ngôi không được hỗ trợ: {type(node.op).__name__}.")

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0.0:
                raise CalcError("Lỗi chia cho 0 trong biểu thức calc.")
            return left / right
        raise CalcError(
            f"Toán tử hai ngôi không được hỗ trợ: {type(node.op).__name__} (chỉ cho phép +, -, *, /)."
        )

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
            raise CalcError("Chỉ cho phép gọi hàm round() hoặc abs().")
        if node.keywords:
            raise CalcError("Không cho phép keyword arguments trong calc().")
        func_name = node.func.id
        if func_name == "abs":
            if len(node.args) != 1:
                raise CalcError("Hàm abs() nhận đúng 1 đối số.")
            return float(abs(_eval_node(node.args[0])))
        # round(x) or round(x, ndigits)
        if len(node.args) not in (1, 2):
            raise CalcError("Hàm round() nhận 1 hoặc 2 đối số.")
        target = _eval_node(node.args[0])
        if len(node.args) == 1:
            return float(round(target))
        ndigits_val = _eval_node(node.args[1])
        if not ndigits_val.is_integer():
            raise CalcError("Đối số thứ 2 của round() phải là số nguyên.")
        ndigits = int(ndigits_val)
        if ndigits < -6 or ndigits > 12:
            raise CalcError("Đối số ndigits của round() phải nằm trong [-6, 12].")
        return float(round(target, ndigits))

    raise CalcError(f"Cú pháp không được phép trong calc(): {type(node).__name__}.")


def _parse_expr_tree(expression: str) -> tuple[str, ast.Expression]:
    """Validate and parse an arithmetic expression into an AST without evaluating."""
    if not isinstance(expression, str) or not expression.strip():
        raise CalcError("Biểu thức tính toán rỗng.")
    cleaned = expression.strip()
    if len(expression) > MAX_EXPR_LENGTH:
        raise CalcError(f"Biểu thức vượt quá độ dài tối đa {MAX_EXPR_LENGTH} ký tự.")

    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"Lỗi cú pháp biểu thức: {exc.msg}.") from exc

    _check_depth(tree)
    return cleaned, tree


def safe_eval_expr(expression: str) -> float:
    """Safely evaluate an arithmetic expression using Python AST (never eval())."""
    _, tree = _parse_expr_tree(expression)
    result = _eval_node(tree)
    if math.isnan(result) or math.isinf(result):
        raise CalcError("Kết quả phép tính không hữu hạn (NaN/Inf).")
    return 0.0 if result == 0.0 else float(result)


def _segment_tolerance(seg: Optional[str], value: float) -> float:
    """Compute rounding/display half-ULP tolerance from a numeric literal's source text."""
    if seg:
        s = seg.strip().lstrip("+-")
        if "e" in s.lower():
            return max(abs(value) * 1e-6, 1e-9)
        if "." in s:
            decimals = len(s.split(".", 1)[1])
            return 0.5 * (10.0 ** (-decimals)) + 1e-9
        return 0.5 + 1e-9
    return 1e-6


def _extract_operand_constants(
    node: ast.AST,
    source: str,
) -> list[tuple[float, float, Optional[str]]]:
    """Extract (signed_value, half_ulp_tol, source_segment) for operand numeric constants in AST.

    Skips the second argument (`ndigits`) of `round(x, ndigits)` because it is a precision parameter,
    not a data operand.
    """
    out: list[tuple[float, float, Optional[str]]] = []

    def _walk(cur: ast.AST) -> None:
        if isinstance(cur, ast.Expression):
            _walk(cur.body)
            return
        if isinstance(cur, ast.UnaryOp) and isinstance(cur.op, (ast.UAdd, ast.USub)):
            if isinstance(cur.operand, ast.Constant) and not isinstance(cur.operand.value, bool) and isinstance(cur.operand.value, (int, float)):
                raw_val = float(cur.operand.value)
                signed_val = -raw_val if isinstance(cur.op, ast.USub) else +raw_val
                seg = ast.get_source_segment(source, cur)
                out.append((signed_val, _segment_tolerance(seg, signed_val), seg))
                return
            _walk(cur.operand)
            return
        if isinstance(cur, ast.Constant):
            if not isinstance(cur.value, bool) and isinstance(cur.value, (int, float)):
                val = float(cur.value)
                seg = ast.get_source_segment(source, cur)
                out.append((val, _segment_tolerance(seg, val), seg))
            return
        if isinstance(cur, ast.BinOp):
            _walk(cur.left)
            _walk(cur.right)
            return
        if isinstance(cur, ast.Call):
            if isinstance(cur.func, ast.Name) and cur.func.id == "round" and len(cur.args) >= 1:
                _walk(cur.args[0])
                return
            for arg in cur.args:
                _walk(arg)

    _walk(node)
    return out


def _constant_matches_inputs(
    val: float,
    tol: float,
    seg: Optional[str],
    input_raw_values: list[float],
    input_tokens: set[str],
) -> bool:
    if seg is not None and seg.strip() in input_tokens:
        return True
    is_unsigned = seg is None or not seg.strip().startswith(("-", "+"))
    for raw in input_raw_values:
        if abs(val - raw) <= tol:
            return True
        if is_unsigned and abs(val - abs(raw)) <= tol:
            return True
        if abs(raw) <= 1.0:
            scaled = raw * 100.0
            if abs(val - scaled) <= tol:
                return True
            if is_unsigned and abs(val - abs(scaled)) <= tol:
                return True
    return False


def _eval_unrounded_with_subst(node: ast.AST, subst_by_abs: dict[float, float]) -> float:
    """Evaluate AST ignoring round() wrappers and substituting matched ledger constants by abs value."""
    if isinstance(node, ast.Expression):
        return _eval_unrounded_with_subst(node.body, subst_by_abs)
    if isinstance(node, ast.Constant):
        val = float(node.value)
        abs_val = abs(val)
        if abs_val in subst_by_abs:
            rep = subst_by_abs[abs_val]
            return -rep if val < 0 else rep
        return val
    if isinstance(node, ast.UnaryOp):
        operand = _eval_unrounded_with_subst(node.operand, subst_by_abs)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise CalcError(f"Toán tử một ngôi không được hỗ trợ: {type(node.op).__name__}.")
    if isinstance(node, ast.BinOp):
        left = _eval_unrounded_with_subst(node.left, subst_by_abs)
        right = _eval_unrounded_with_subst(node.right, subst_by_abs)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0.0:
                raise ZeroDivisionError("division by zero during sensitivity check")
            return left / right
        raise CalcError(f"Toán tử hai ngôi không được hỗ trợ: {type(node.op).__name__}.")
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "abs":
            return float(abs(_eval_unrounded_with_subst(node.args[0], subst_by_abs)))
        if isinstance(node.func, ast.Name) and node.func.id == "round":
            return _eval_unrounded_with_subst(node.args[0], subst_by_abs)
    raise CalcError(f"Cú pháp không được phép trong calc(): {type(node).__name__}.")


def _is_self_canceling(tree: ast.Expression, matched_abs_values: set[float]) -> bool:
    """Return True if perturbing matched ledger operands does not change the unrounded output."""
    if not matched_abs_values:
        return True
    try:
        base_val = _eval_unrounded_with_subst(tree, {})
    except (ZeroDivisionError, CalcError):
        return False

    sorted_vals = sorted(matched_abs_values)
    trials = (
        (1.137, 0.071, 0.319, 0.173),
        (1.293, 0.053, 0.613, 0.211),
    )
    for mult_base, mult_step, add_base, add_step in trials:
        subst = {
            v: v * (mult_base + mult_step * idx) + (add_base + add_step * idx)
            for idx, v in enumerate(sorted_vals)
        }
        try:
            perturbed_val = _eval_unrounded_with_subst(tree, subst)
        except ZeroDivisionError:
            continue
        except CalcError:
            return False
        if abs(perturbed_val - base_val) > 1e-9:
            return False
        return True
    return False


def _classify_calc_origin(
    tree: ast.Expression,
    source: str,
    input_ids: list[str],
    ledger: Optional[ToolLedger],
) -> Literal["derived_from_ledger", "constant_only"]:
    """Classify whether a calc expression genuinely derives from valid ToolLedger inputs."""
    if ledger is None or not input_ids:
        return "constant_only"

    input_raw_values: list[float] = []
    input_tokens: set[str] = set()
    has_valid_entry = False
    for cid in input_ids:
        entry = ledger.get_entry(cid)
        if entry is None or entry.status != "ok":
            continue
        if entry.tool == "calc" and entry.origin == "constant_only":
            continue
        has_valid_entry = True
        excluded_paths = set(entry.excluded_number_paths)
        for num in entry.numbers:
            if excluded_paths and num.path in excluded_paths:
                continue
            input_raw_values.append(num.raw)
            input_tokens.update(num.formatted_variants)

    if not has_valid_entry or not input_raw_values:
        return "constant_only"

    constants = _extract_operand_constants(tree, source)
    matched_nontrivial_abs: set[float] = set()
    for val, tol, seg in constants:
        abs_val = abs(val)
        if abs_val in _COMMON_FORMULA_CONSTANTS:
            continue
        if _constant_matches_inputs(val, tol, seg, input_raw_values, input_tokens):
            matched_nontrivial_abs.add(abs_val)

    if not matched_nontrivial_abs:
        return "constant_only"

    if _is_self_canceling(tree, matched_nontrivial_abs):
        return "constant_only"

    return "derived_from_ledger"


def calc(
    expression: Optional[str] = None,
    inputs: Optional[Sequence[str]] = None,
    *,
    expressions: Optional[dict[str, str]] = None,
    ledger: Optional[ToolLedger] = None,
) -> ToolResult:
    """Compute one or a batch of derived numeric values safely via AST and record in ToolLedger."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    input_ids = [str(item) for item in (inputs or [])]
    has_single = expression is not None and bool(str(expression).strip())
    has_batch = expressions is not None
    params = {
        "expression": expression,
        "expressions": dict(expressions) if isinstance(expressions, dict) else expressions,
        "inputs": input_ids,
    }
    definitions = [
        "Hỗ trợ +, -, *, /, dấu ngoặc (), round(x[, n]), abs(x). Parse bằng AST, cấm eval(). "
        "Hỗ trợ chế độ đơn lẻ (`expression`) hoặc batch (`expressions={name: expr}`)."
    ]
    caveats: list[str] = []

    if has_single and has_batch:
        result = ToolResult(
            status="error",
            call_id=call_id,
            tool="calc",
            params=params,
            error="Chỉ truyền `expression` đơn lẻ HOẶC `expressions` dạng batch, không truyền cả hai.",
            definitions=definitions,
            caveats=caveats,
        )
        if ledger is not None:
            ledger.record(result)
        return result

    if not has_single and not has_batch:
        result = ToolResult(
            status="error",
            call_id=call_id,
            tool="calc",
            params=params,
            error="Phải truyền `expression` hoặc `expressions` (dict không rỗng) cho calc().",
            definitions=definitions,
            caveats=caveats,
        )
        if ledger is not None:
            ledger.record(result)
        return result

    if has_batch:
        if not isinstance(expressions, dict) or not expressions:
            result = ToolResult(
                status="error",
                call_id=call_id,
                tool="calc",
                params=params,
                error="Tham số `expressions` phải là dict không rỗng dạng {tên_chỉ_số: biểu_thức}.",
                definitions=definitions,
                caveats=caveats,
            )
            if ledger is not None:
                ledger.record(result)
            return result

        results_map: dict[str, float] = {}
        origins_map: dict[str, Literal["derived_from_ledger", "constant_only"]] = {}
        for raw_key, raw_expr in expressions.items():
            key = str(raw_key).strip()
            if not key:
                result = ToolResult(
                    status="error",
                    call_id=call_id,
                    tool="calc",
                    params=params,
                    error="Tên khóa trong `expressions` không được rỗng.",
                    definitions=definitions,
                    caveats=caveats,
                )
                if ledger is not None:
                    ledger.record(result)
                return result
            try:
                cleaned_expr, tree = _parse_expr_tree(raw_expr)
                value = _eval_node(tree)
                if math.isnan(value) or math.isinf(value):
                    raise CalcError("Kết quả phép tính không hữu hạn (NaN/Inf).")
                value = 0.0 if value == 0.0 else float(value)
            except CalcError as exc:
                result = ToolResult(
                    status="error",
                    call_id=call_id,
                    tool="calc",
                    params=params,
                    error=f"Lỗi ở biểu thức '{key}': {exc}",
                    definitions=definitions,
                    caveats=caveats,
                )
                if ledger is not None:
                    ledger.record(result)
                return result

            results_map[key] = value
            origins_map[key] = _classify_calc_origin(tree, cleaned_expr, input_ids, ledger)

        unique_origins = set(origins_map.values())
        if unique_origins == {"derived_from_ledger"}:
            overall_origin = "derived_from_ledger"
        elif unique_origins == {"constant_only"}:
            overall_origin = "constant_only"
        else:
            overall_origin = "mixed"

        result = ToolResult(
            status="ok",
            call_id=call_id,
            tool="calc",
            params=params,
            data={
                "results": results_map,
                "origins": origins_map,
                "origin": overall_origin,
                "inputs": input_ids,
            },
            definitions=definitions,
            caveats=caveats,
            row_count=len(results_map),
            truncated=False,
        )
        if ledger is not None:
            ledger.record(result)
        return result

    assert expression is not None
    try:
        cleaned_expr, tree = _parse_expr_tree(expression)
        value = _eval_node(tree)
        if math.isnan(value) or math.isinf(value):
            raise CalcError("Kết quả phép tính không hữu hạn (NaN/Inf).")
        value = 0.0 if value == 0.0 else float(value)
    except CalcError as exc:
        result = ToolResult(
            status="error",
            call_id=call_id,
            tool="calc",
            params=params,
            error=str(exc),
            definitions=definitions,
            caveats=caveats,
        )
        if ledger is not None:
            ledger.record(result)
        return result

    origin = _classify_calc_origin(tree, cleaned_expr, input_ids, ledger)

    result = ToolResult(
        status="ok",
        call_id=call_id,
        tool="calc",
        params=params,
        data={
            "expression": expression,
            "result": value,
            "inputs": input_ids,
            "origin": origin,
        },
        definitions=definitions,
        caveats=caveats,
        row_count=1,
        truncated=False,
    )
    if ledger is not None:
        ledger.record(result)
    return result
