"""Safe AST-based arithmetic calculator tool (no eval/exec) with ToolLedger recording."""

from __future__ import annotations

import ast
import math
from typing import Optional, Sequence

from report_agent.toolkit.envelope import ToolLedger, ToolResult, get_standard_caveats

MAX_EXPR_LENGTH = 500
MAX_AST_DEPTH = 32
_ALLOWED_FUNCS: frozenset[str] = frozenset({"round", "abs"})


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


def safe_eval_expr(expression: str) -> float:
    """Safely evaluate an arithmetic expression using Python AST (never eval())."""
    if not isinstance(expression, str) or not expression.strip():
        raise CalcError("Biểu thức tính toán rỗng.")
    if len(expression) > MAX_EXPR_LENGTH:
        raise CalcError(f"Biểu thức vượt quá độ dài tối đa {MAX_EXPR_LENGTH} ký tự.")

    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"Lỗi cú pháp biểu thức: {exc.msg}.") from exc

    _check_depth(tree)
    result = _eval_node(tree)
    if math.isnan(result) or math.isinf(result):
        raise CalcError("Kết quả phép tính không hữu hạn (NaN/Inf).")
    return 0.0 if result == 0.0 else float(result)


def calc(
    expression: str,
    inputs: Optional[Sequence[str]] = None,
    *,
    ledger: Optional[ToolLedger] = None,
) -> ToolResult:
    """Compute a derived numeric value safely via AST and record it in ToolLedger."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    input_ids = [str(item) for item in (inputs or [])]
    params = {"expression": expression, "inputs": input_ids}
    definitions = ["Hỗ trợ +, -, *, /, dấu ngoặc (), round(x[, n]), abs(x). Parse bằng AST, cấm eval()."]
    caveats = get_standard_caveats()

    try:
        value = safe_eval_expr(expression)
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

    result = ToolResult(
        status="ok",
        call_id=call_id,
        tool="calc",
        params=params,
        data={
            "expression": expression,
            "result": value,
            "inputs": input_ids,
        },
        definitions=definitions,
        caveats=caveats,
        row_count=1,
        truncated=False,
    )
    if ledger is not None:
        ledger.record(result)
    return result
