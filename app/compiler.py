from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Awaitable, Callable

from app.ast_validator import validate_ruleset
from app.contracts import CompilationError, CompiledRule, CompiledRuleset


_QUOTE_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\'\\]*(?:\\.[^\'\\]*)*)\'')
_DECISIONS = ("DECLINE", "HOLD", "APPROVE")
_CACHE: dict[str, CompiledRuleset] = {}

LlmFallbackFn = Callable[[dict[str, Any]], Awaitable[CompiledRuleset | None] | CompiledRuleset | None]


def _ruleset_cache_key(raw: dict[str, Any]) -> str:
    canonical = json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_quoted_literals(text: str) -> tuple[str, list[str]]:
    literals: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        val = match.group(1) if match.group(1) is not None else match.group(2)
        val = val.encode("utf-8").decode("unicode_escape") if "\\" in val else val
        idx = len(literals)
        literals.append(val)
        return f" __QLIT_{idx}__ "

    masked = _QUOTE_RE.sub(_repl, text)
    return masked, literals


def _restore_literal(token: str, literals: list[str]) -> Any:
    m = re.fullmatch(r"__qlit_(\d+)__", token.strip().lower())
    if m:
        idx = int(m.group(1))
        if 0 <= idx < len(literals):
            return literals[idx]
    return _parse_scalar(token)


def _parse_scalar(raw_val: str) -> Any:
    s = raw_val.strip()
    low = s.lower()
    if low in ("true",):
        return True
    if low in ("false",):
        return False
    if low in ("null", "none", "missing"):
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?\d+\.\d+", s):
        return float(s)
    return s


def _parse_list_items(raw_list: str, literals: list[str]) -> list[Any]:
    inner = raw_list.strip()
    if (inner.startswith("[") and inner.endswith("]")) or (inner.startswith("(") and inner.endswith(")")):
        inner = inner[1:-1]
    parts = [p.strip() for p in re.split(r",|\bor\b", inner, flags=re.IGNORECASE) if p.strip()]
    return [_restore_literal(p, literals) for p in parts]


def _split_top_level(expr: str, sep_word: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    i = 0
    start = 0
    low = expr.lower()
    sep_len = len(sep_word)

    while i < len(expr):
        ch = expr[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and low.startswith(sep_word, i):
            before_ok = i == 0 or not (low[i - 1].isalnum() or low[i - 1] == "_")
            after_pos = i + sep_len
            after_ok = after_pos >= len(low) or not (low[after_pos].isalnum() or low[after_pos] == "_")
            if before_ok and after_ok:
                parts.append(expr[start:i].strip())
                i = after_pos
                start = i
                continue
        i += 1

    parts.append(expr[start:].strip())
    return [p for p in parts if p]


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        wraps_all = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def _extract_outcome(text_norm: str) -> tuple[str, str, bool]:
    # Ignore window tokens like "30m" or "60m" so "m" never collides with keywords
    cleaned_for_outcome = re.sub(r"\b\d+\s*m\b", " ", text_norm)

    decision: str | None = None
    for d in _DECISIONS:
        if re.search(rf"\b{d.lower()}\b", cleaned_for_outcome):
            decision = d
            break

    if decision is None:
        raise CompilationError("Unable to determine rule decision (DECLINE/HOLD/APPROVE)")

    freeze = bool(re.search(r"\bfreeze\b", cleaned_for_outcome))

    reason = f"RULE_{decision}"
    m_reason = re.search(r"\breason(?:\s+code)?\s*(?:is|=|:)?\s*([a-z0-9_-]+)\b", cleaned_for_outcome)
    if m_reason:
        reason = m_reason.group(1).upper()
    else:
        m_code = re.search(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b", cleaned_for_outcome)
        if m_code and m_code.group(1).upper() not in ("DECLINE", "HOLD", "APPROVE", "FREEZE"):
            reason = m_code.group(1).upper()

    return decision, reason, freeze


def _parse_condition_clause(clause: str, literals: list[str]) -> dict[str, Any]:
    s = _strip_outer_parens(clause)
    low = s.lower()

    if not s or low in ("empty all", "empty_all", "empty", "none", "true", "always"):
        return {"op": "all", "clauses": []}
    if low in ("empty any", "empty_any", "false", "never"):
        return {"op": "any", "clauses": []}

    # Negation wrapper: "not <expr>"
    m_not = re.match(r"^not\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"op": "not", "child": _parse_condition_clause(m_not.group(1), literals)}

    # Explicit group header: "all of: ..." / "any of: ..."
    m_hdr = re.match(r"^(all|any)(?:\s+of)?\s*[:(]\s*(.+?)\s*\)?$", s, flags=re.IGNORECASE)
    if m_hdr:
        grp_op = m_hdr.group(1).lower()
        body = _strip_outer_parens(m_hdr.group(2))
        if not body or body.lower() in ("empty", "none"):
            return {"op": grp_op, "clauses": []}
        sep_word = "and" if grp_op == "all" else "or"
        sub_parts = _split_top_level(body, sep_word)
        if len(sub_parts) > 1:
            return {"op": grp_op, "clauses": [_parse_condition_clause(p, literals) for p in sub_parts]}
        return {"op": grp_op, "clauses": [_parse_condition_clause(body, literals)]}

    # Top-level boolean combinators: "or" first (lower precedence), then "and"
    or_parts = _split_top_level(s, "or")
    if len(or_parts) > 1:
        return {"op": "any", "clauses": [_parse_condition_clause(p, literals) for p in or_parts]}

    and_parts = _split_top_level(s, "and")
    if len(and_parts) > 1:
        return {"op": "all", "clauses": [_parse_condition_clause(p, literals) for p in and_parts]}

    # is_missing
    m_missing = re.match(r"^([a-z0-9_.]+)\s+(?:is\s+missing|missing)$", low)
    if m_missing:
        return {"op": "is_missing", "fact": m_missing.group(1)}

    # contains_any
    m_contains = re.match(r"^([a-z0-9_.]+)\s+contains[_\s]+any\s+(.+)$", low)
    if m_contains:
        fact_name = m_contains.group(1)
        items = _parse_list_items(m_contains.group(2), literals)
        return {"op": "contains_any", "fact": fact_name, "values": items}

    # in / not in list
    m_in = re.match(r"^([a-z0-9_.]+)\s+(not\s+in|in)\s+(.+)$", low)
    if m_in:
        fact_name = m_in.group(1)
        negated = m_in.group(2).startswith("not")
        items = _parse_list_items(m_in.group(3), literals)
        node = {"op": "in", "fact": fact_name, "values": items}
        return {"op": "not", "child": node} if negated else node

    # Symbolic & word comparison operators
    op_patterns: list[tuple[str, str]] = [
        (r"^([a-z0-9_.]+)\s*(?:>=|at\s+least|gte)\s*(.+)$", "gte"),
        (r"^([a-z0-9_.]+)\s*(?:<=|at\s+most|lte)\s*(.+)$", "lte"),
        (r"^([a-z0-9_.]+)\s*(?:!=|<>|not\s+equal(?:\s+to)?|neq)\s*(.+)$", "neq"),
        (r"^([a-z0-9_.]+)\s*(?:==|=|equals?|eq|is)\s*(.+)$", "eq"),
        (r"^([a-z0-9_.]+)\s*(?:>|greater\s+than|above|over|gt)\s*(.+)$", "gt"),
        (r"^([a-z0-9_.]+)\s*(?:<|less\s+than|below|under|lt)\s*(.+)$", "lt"),
    ]
    for pattern, op_name in op_patterns:
        m_cmp = re.match(pattern, low)
        if m_cmp:
            fact_name = m_cmp.group(1)
            rhs = _restore_literal(m_cmp.group(2), literals)
            return {
                "op": op_name,
                "left": {"fact": fact_name},
                "right": rhs,
            }

    raise CompilationError(f"Unsupported rule condition syntax: {clause!r}")


def _compile_single_rule(raw_rule: Any, index: int) -> CompiledRule:
    if not isinstance(raw_rule, dict):
        raise CompilationError(f"Rule at index {index} must be an object")

    rule_id = raw_rule.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise CompilationError(f"Rule at index {index} missing valid string 'id'")

    priority = raw_rule.get("priority", 100)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise CompilationError(f"Rule {rule_id!r} has invalid 'priority'")

    enabled = raw_rule.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CompilationError(f"Rule {rule_id!r} has invalid 'enabled' flag")

    stop = raw_rule.get("stop", False)
    if not isinstance(stop, bool):
        raise CompilationError(f"Rule {rule_id!r} has invalid 'stop' flag")

    if isinstance(raw_rule.get("when"), dict) and isinstance(raw_rule.get("then"), dict):
        return CompiledRule(
            id=rule_id.strip(),
            priority=priority,
            enabled=enabled,
            when=raw_rule["when"],
            then=raw_rule["then"],
            stop=stop,
        )

    text = raw_rule.get("text") or raw_rule.get("rule") or raw_rule.get("description")
    if not isinstance(text, str) or not text.strip():
        raise CompilationError(f"Rule {rule_id!r} missing rule text or AST")

    masked, literals = _extract_quoted_literals(text)
    norm = re.sub(r"\s+", " ", masked.strip().lower())

    decision, reason, freeze = _extract_outcome(norm)

    cond_part = norm
    if re.search(r"\b(?:if|when)\b", norm):
        parts = re.split(r"\b(?:if|when)\b", norm, maxsplit=1)
        after_if = parts[1].strip()
        after_if = re.split(r"\b(?:then\s+)?(?:decline|hold|approve)\b", after_if, maxsplit=1)[0].strip()
        after_if = re.sub(r"[,;]+$", "", after_if).strip()
        cond_part = after_if
    else:
        cond_part = re.sub(r"\b(?:decline|hold|approve)\b", " ", cond_part)
        cond_part = re.sub(r"\bfreeze\b", " ", cond_part)
        cond_part = re.sub(r"\breason(?:\s+code)?\s*(?:is|=|:)?\s*[a-z0-9_-]+\b", " ", cond_part)
        cond_part = re.sub(r"\s+", " ", cond_part).strip(" ,;")

    when_ast = _parse_condition_clause(cond_part, literals)
    then_ast = {
        "decision": decision,
        "reason": reason,
        "freeze": freeze,
    }
    return CompiledRule(
        id=rule_id.strip(),
        priority=priority,
        enabled=enabled,
        when=when_ast,
        then=then_ast,
        stop=stop,
    )


async def compile_ruleset(
    raw: dict[str, Any],
    *,
    llm_fallback: LlmFallbackFn | None = None,
) -> CompiledRuleset:
    if not isinstance(raw, dict):
        raise CompilationError("Ruleset payload must be a JSON object")

    version = raw.get("version", "1.0")
    if not isinstance(version, str) or not version.strip():
        raise CompilationError("Ruleset 'version' must be a non-empty string")

    default = raw.get("default")
    if not isinstance(default, dict):
        raise CompilationError("Ruleset 'default' must be an object")

    raw_rules = raw.get("rules", [])
    if not isinstance(raw_rules, list):
        raise CompilationError("Ruleset 'rules' must be a list")

    cache_key = _ruleset_cache_key(raw)
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    try:
        compiled_rules = [_compile_single_rule(r, idx) for idx, r in enumerate(raw_rules)]
        ruleset = CompiledRuleset(
            version=version.strip(),
            default=dict(default),
            rules=compiled_rules,
        )
        validate_ruleset(ruleset)
        _CACHE[cache_key] = ruleset
        return ruleset
    except CompilationError as primary_err:
        if llm_fallback is not None:
            fallback_res = llm_fallback(raw)
            if hasattr(fallback_res, "__await__"):
                fallback_res = await fallback_res  # type: ignore[misc]
            if isinstance(fallback_res, CompiledRuleset):
                validate_ruleset(fallback_res)
                _CACHE[cache_key] = fallback_res
                return fallback_res
        raise primary_err
