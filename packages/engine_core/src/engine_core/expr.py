from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

MAX_EXPR_LENGTH = 256
MAX_NESTING_DEPTH = 16

_BARE_PARAM_RE = re.compile(r"^\$([a-z][a-z0-9_]*)$")

_TOKEN_SPEC = re.compile(
    r"""
    (?P<WS>\s+)
    | (?P<NUMBER>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
    | (?P<PARAM>\$[a-zA-Z_][a-zA-Z0-9_]*)
    | (?P<IDENT>[a-zA-Z_][a-zA-Z0-9_]*)
    | (?P<POW>\*\*)
    | (?P<OP>[+\-*/(),])
    | (?P<BAD>.)
    """,
    re.VERBOSE,
)


class ExprError(ValueError):
    """Structured expression evaluation error (E_EXPR or E_MODEL_PARAM)."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    pos: int


def _tokenize(src: str) -> list[_Token]:
    tokens: list[_Token] = []
    for m in _TOKEN_SPEC.finditer(src):
        kind = m.lastgroup
        val = m.group()
        if kind == "WS":
            continue
        if kind == "BAD":
            raise ExprError("E_EXPR", f"unexpected character {val!r} at position {m.start()}")
        tokens.append(_Token(kind=kind or "BAD", value=val, pos=m.start()))
    tokens.append(_Token(kind="EOF", value="", pos=len(src)))
    return tokens


def _call_function(name: str, args: list[float]) -> float:
    if name == "abs":
        if len(args) != 1:
            raise ExprError("E_EXPR", f"abs() takes 1 argument, got {len(args)}")
        return abs(args[0])
    if name == "sqrt":
        if len(args) != 1:
            raise ExprError("E_EXPR", f"sqrt() takes 1 argument, got {len(args)}")
        if args[0] < 0.0:
            raise ExprError("E_EXPR", f"sqrt() domain error for {args[0]}")
        return math.sqrt(args[0])
    if name == "sin":
        if len(args) != 1:
            raise ExprError("E_EXPR", f"sin() takes 1 argument, got {len(args)}")
        return math.sin(args[0])
    if name == "cos":
        if len(args) != 1:
            raise ExprError("E_EXPR", f"cos() takes 1 argument, got {len(args)}")
        return math.cos(args[0])
    if name == "radians":
        if len(args) != 1:
            raise ExprError("E_EXPR", f"radians() takes 1 argument, got {len(args)}")
        return math.radians(args[0])
    if name == "min":
        if len(args) < 2:
            raise ExprError("E_EXPR", f"min() takes at least 2 arguments, got {len(args)}")
        return min(args)
    if name == "max":
        if len(args) < 2:
            raise ExprError("E_EXPR", f"max() takes at least 2 arguments, got {len(args)}")
        return max(args)
    if name == "clamp":
        if len(args) != 3:
            raise ExprError("E_EXPR", f"clamp() takes 3 arguments (x, lo, hi), got {len(args)}")
        x, lo, hi = args
        if lo > hi:
            raise ExprError("E_EXPR", f"clamp() requires lo <= hi, got {lo} > {hi}")
        return max(lo, min(hi, x))
    if name == "lerp":
        if len(args) != 3:
            raise ExprError("E_EXPR", f"lerp() takes 3 arguments (a, b, t), got {len(args)}")
        a, b, t = args
        return a + (b - a) * t
    raise ExprError("E_EXPR", f"unknown function '{name}'")


class _Parser:
    def __init__(self, tokens: list[_Token], params: dict[str, Any]) -> None:
        self.tokens = tokens
        self.params = params
        self.idx = 0
        self.depth = 0

    def _peek(self) -> _Token:
        return self.tokens[self.idx]

    def _consume(self, expected_kind: str | None = None, expected_val: str | None = None) -> _Token:
        tok = self.tokens[self.idx]
        if expected_kind is not None and tok.kind != expected_kind:
            raise ExprError("E_EXPR", f"expected {expected_kind}, got {tok.value!r} at pos {tok.pos}")
        if expected_val is not None and tok.value != expected_val:
            raise ExprError("E_EXPR", f"expected {expected_val!r}, got {tok.value!r} at pos {tok.pos}")
        self.idx += 1
        return tok

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_NESTING_DEPTH:
            raise ExprError(
                "E_EXPR",
                f"expression nesting depth exceeds limit of {MAX_NESTING_DEPTH}",
            )

    def _exit(self) -> None:
        self.depth -= 1

    def parse(self) -> float:
        val = self._parse_add()
        if self._peek().kind != "EOF":
            tok = self._peek()
            raise ExprError("E_EXPR", f"unexpected token {tok.value!r} at position {tok.pos}")
        if not math.isfinite(val):
            raise ExprError("E_EXPR", "expression produced a non-finite result")
        return float(val)

    def _parse_add(self) -> float:
        val = self._parse_mul()
        while self._peek().kind == "OP" and self._peek().value in ("+", "-"):
            op = self._consume().value
            rhs = self._parse_mul()
            val = val + rhs if op == "+" else val - rhs
        return val

    def _parse_mul(self) -> float:
        val = self._parse_unary()
        while self._peek().kind == "OP" and self._peek().value in ("*", "/"):
            op = self._consume().value
            rhs = self._parse_unary()
            if op == "*":
                val = val * rhs
            else:
                if rhs == 0.0:
                    raise ExprError("E_EXPR", "division by zero")
                val = val / rhs
        return val

    def _parse_unary(self) -> float:
        if self._peek().kind == "OP" and self._peek().value == "-":
            self._consume()
            return -self._parse_unary()
        return self._parse_power()

    def _parse_power(self) -> float:
        base = self._parse_primary()
        if self._peek().kind == "POW":
            self._consume()
            exp = self._parse_unary()
            try:
                res = base**exp
            except (ZeroDivisionError, OverflowError, ValueError) as exc:
                raise ExprError("E_EXPR", f"power error: {exc}") from exc
            if isinstance(res, complex) or not math.isfinite(res):
                raise ExprError("E_EXPR", "power expression produced a non-finite or complex result")
            return float(res)
        return base

    def _parse_primary(self) -> float:
        tok = self._peek()
        if tok.kind == "NUMBER":
            self._consume()
            return float(tok.value)

        if tok.kind == "PARAM":
            self._consume()
            pname = tok.value[1:]
            if pname not in self.params:
                raise ExprError("E_EXPR", f"unknown parameter '${pname}'")
            pval = self.params[pname]
            if isinstance(pval, bool) or not isinstance(pval, (int, float)):
                raise ExprError(
                    "E_MODEL_PARAM",
                    f"parameter '${pname}' is not numeric (got {type(pval).__name__})",
                )
            return float(pval)

        if tok.kind == "IDENT":
            self._consume()
            if self._peek().kind == "OP" and self._peek().value == "(":
                self._enter()
                self._consume("OP", "(")
                args: list[float] = []
                if not (self._peek().kind == "OP" and self._peek().value == ")"):
                    args.append(self._parse_add())
                    while self._peek().kind == "OP" and self._peek().value == ",":
                        self._consume("OP", ",")
                        args.append(self._parse_add())
                self._consume("OP", ")")
                self._exit()
                return _call_function(tok.value, args)
            if tok.value == "pi":
                return math.pi
            raise ExprError("E_EXPR", f"unknown identifier '{tok.value}'")

        if tok.kind == "OP" and tok.value == "(":
            self._enter()
            self._consume("OP", "(")
            val = self._parse_add()
            self._consume("OP", ")")
            self._exit()
            return val

        raise ExprError("E_EXPR", f"unexpected token {tok.value!r} at position {tok.pos}")


def eval_number_expr(value: Any, params: dict[str, Any]) -> float:
    """Evaluate a numeric literal, bare $param, or expression string."""
    if isinstance(value, bool):
        raise ExprError("E_EXPR", "boolean value is not allowed in a numeric field")
    if isinstance(value, (int, float)):
        fval = float(value)
        if not math.isfinite(fval):
            raise ExprError("E_EXPR", "non-finite numeric literal")
        return fval
    if not isinstance(value, str):
        raise ExprError("E_EXPR", f"expected number or expression string, got {type(value).__name__}")

    expr = value.strip()
    if not expr:
        raise ExprError("E_EXPR", "empty expression")
    if len(expr) > MAX_EXPR_LENGTH:
        raise ExprError("E_EXPR", f"expression exceeds {MAX_EXPR_LENGTH} character limit")

    tokens = _tokenize(expr)
    return _Parser(tokens, params).parse()


def eval_int_expr(value: Any, params: dict[str, Any]) -> int:
    """Evaluate an integer field; reject non-whole-number results with E_EXPR."""
    fval = eval_number_expr(value, params)
    rounded = round(fval)
    if abs(fval - rounded) > 1e-9:
        raise ExprError("E_EXPR", f"integer field requires a whole number, got {fval}")
    return int(rounded)


def resolve_typed_value(
    value: Any,
    expected_type: str,
    params: dict[str, Any],
    param_types: dict[str, str],
) -> Any:
    """Substitute a bare $param into non-numeric fields (color, bool, enum) or return literal."""
    if isinstance(value, str):
        m = _BARE_PARAM_RE.match(value.strip())
        if m:
            pname = m.group(1)
            if pname not in params:
                raise ExprError("E_EXPR", f"unknown parameter '${pname}'")
            actual_type = param_types.get(pname)
            if actual_type != expected_type:
                raise ExprError(
                    "E_MODEL_PARAM",
                    f"parameter '${pname}' has type '{actual_type}', expected '{expected_type}'",
                )
            return params[pname]
    return value
