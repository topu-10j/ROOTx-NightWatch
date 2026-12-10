from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Awaitable, Callable

from app.ast_validator import OFFICIAL_REASON_CODES, validate_ruleset
from app.contracts import CompilationError, CompiledRule, CompiledRuleset


_QUOTE_RE = re.compile(
    r'"([^"\\]*(?:\\.[^"\\]*)*)"'
    r"|(?<!\w)'([^'\\]*(?:\\.[^'\\]*)*)'(?!\w)"
)
_DECISIONS = ("DECLINE", "HOLD", "APPROVE")
_REASON_PHRASES: list[tuple[str, str]] = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]
_CACHE: dict[str, CompiledRuleset] = {}

LlmFallbackFn = Callable[[dict[str, Any]], Awaitable[CompiledRuleset | None] | CompiledRuleset | None]


def _ruleset_cache_key(raw: dict[str, Any]) -> str:
    canonical = json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_quoted_literals(text: str) -> tuple[str, list[str]]:
    literals: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        val = match.group(1) if match.group(1) is not None else match.group(2)
        idx = len(literals)
        literals.append(val)
        return f" __QLIT_{idx}__ "

    masked = _QUOTE_RE.sub(_repl, text)
    return masked, literals


PUBLISHED_FEATURE_ALIASES = {
    "card 30m": "f.card_30m",
    "card cnt 5m": "f.card_cnt_5m",
    "card count 10m": "f.card_count_10m",
    "card txn 15m": "f.card_txn_15m",
    "card max 120m": "f.card_max_120m",
    "card max 30m": "f.card_max_30m",
    "small card 10m": "f.small_card_10m",
    "agents 90m": "f.agents_90m",
    "bills 20m": "f.bills_20m",
    "cash count 60m": "f.cash_count_60m",
    "cash max 45m": "f.cash_max_45m",
    "cashouts 10m": "f.cashouts_10m",
    "dev big 60m": "f.dev_big_60m",
    "dev fail 30m": "f.dev_fail_30m",
    "dev people 60m": "f.dev_people_60m",
    "devices 60m": "f.devices_60m",
    "failed 25m": "f.failed_25m",
    "last memo": "f.last_memo",
    "last out memo": "f.last_out_memo",
    "last reset method": "f.last_reset_method",
    "mins since device change": "f.mins_since_device_change",
    "mins since fail": "f.mins_since_fail",
    "mins since login": "f.mins_since_login",
    "mins since out": "f.mins_since_out",
    "mins since reset": "f.mins_since_reset",
    "mins since sim swap": "f.mins_since_sim_swap",
    "new device": "f.new_device",
    "cust amt 60m": "f.cust_amt_60m",
    "out cnt 60m": "f.out_cnt_60m",
    "out new sum 90m": "f.out_new_sum_90m",
    "out sum 30m inc": "f.out_sum_30m_inc",
    "tr max 60m": "f.tr_max_60m",
    "cp senders 30m": "f.cp_senders_30m",
    "payers 60m": "f.payers_60m",
    "senders 15m": "f.senders_15m",
    "senders to cp 60m": "f.senders_to_cp_60m",
}

_FACT_PHRASES = {
    "amount": "event.amount",
    "memo": "event.memo",
    "customer segment": "event.customer.segment",
    "rail": "event.rail",
    "transfer rail": "event.rail",
    "account balance": "account.balance",
    "hour in dhaka": "txn.hour",
}

_WINDOWED_COUNTS = {
    ("card payments", "card"): {5: "card_cnt_5m", 10: "card_count_10m",
                               15: "card_txn_15m", 30: "card_30m"},
    ("bill payments", "account"): {20: "bills_20m"},
    ("mfs cash-outs", "account"): {10: "cashouts_10m"},
    ("mfs cash-outs", "customer"): {60: "cash_count_60m"},
    ("failed logins", "device"): {30: "dev_fail_30m"},
    ("failed logins", "customer"): {
        **{w: f"failed_logins_{w}m" for w in (20, 30, 45, 60)}, 25: "failed_25m",
    },
    ("outgoing payments", "account"): {
        **{w: f"out_count_{w}m" for w in (10, 15, 20, 25, 30)}, 60: "out_cnt_60m",
    },
}


def _described_count(phrase: str) -> str | None:
    match = re.fullmatch(
        r"(?:the\s+)?(?:number|count)\s+of\s+(?:(?:earlier|previous)\s+)?"
        r"(card payments|bill payments|mfs cash-outs|failed logins|outgoing payments)"
        r"(?:\s*\([^)]*\))?\s+(?:on|by|from|of|for)\s+"
        r"(?:this|the same)\s+(account|card|customer|device)\s+in\s+the\s+"
        r"(\d+)\s+minutes?\s+before\s+this\s+(?:one|event)",
        phrase,
    )
    if not match:
        return None
    events, scope, minutes = match.groups()
    name = _WINDOWED_COUNTS.get((events, scope), {}).get(int(minutes))
    return f"f.{name}" if name is not None else None


def _map_published_feature_phrase(raw_fact: str) -> str:
    raw_fact = _normalize_f_fact(raw_fact)
    cleaned = re.sub(r"^(?:the\s+)?(?:feature\s+)?", "", raw_fact.strip().lower())
    cleaned = re.sub(r"[_\s]+", " ", cleaned).strip()
    if cleaned.startswith("f "):
        return "f." + cleaned[2:].replace(" ", "_")
    if cleaned.startswith("f."):
        return _normalize_f_fact(cleaned)
    if cleaned in _FACT_PHRASES:
        return _FACT_PHRASES[cleaned]
    if cleaned in PUBLISHED_FEATURE_ALIASES:
        return PUBLISHED_FEATURE_ALIASES[cleaned]
    count = _described_count(cleaned)
    if count is not None:
        return count
    for w in (20, 30, 45, 60):
        if cleaned in (f"failed logins {w}m", f"failed logins in {w} minutes"):
            return f"f.failed_logins_{w}m"
    for w in (10, 15, 20, 25, 30):
        if cleaned in (f"out count {w}m", f"outgoing count {w}m"):
            return f"f.out_count_{w}m"
    for w in (15, 30, 60, 90):
        if cleaned in (f"out sum {w}m", f"outgoing sum {w}m"):
            return f"f.out_sum_{w}m"
    return raw_fact.strip()


def _comparison_fact(phrase: str) -> str:
    resolved = _map_published_feature_phrase(phrase)
    return re.sub(r"[^a-z0-9_.]+", "_", resolved).strip("_")


def _restore_literal(token: str, literals: list[str]) -> Any:
    s = token.strip()
    m = re.search(r"__qlit_(\d+)__", s, flags=re.IGNORECASE)
    if m:
        idx = int(m.group(1))
        if 0 <= idx < len(literals):
            return literals[idx]

    # Strip trailing unit words like "taka" or "minutes" after a number
    s = re.sub(r"\s+or_(?:more|less)$", "", s, flags=re.IGNORECASE).strip()
    m_num_unit = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(?:taka|minutes?|mins?|hours?|hrs?|days?)", s, flags=re.IGNORECASE)
    if m_num_unit:
        s = m_num_unit.group(1)

    return _parse_scalar(s)


def _parse_scalar(raw_val: str) -> Any:
    s = raw_val.strip()
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none", "missing"):
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?\d+\.\d+", s):
        return float(s)
    return s


def _restore_operand(fact: str, token: str, literals: list[str]) -> Any:
    value = _restore_literal(token, literals)
    if fact in {
        "event.type", "event.rail", "event.customer.segment", "event.entry_mode", "event.verdict",
    } and isinstance(value, str) and not re.search(r"__qlit_\d+__", token, re.IGNORECASE):
        return value.upper()
    return value


def _parse_list_items(raw_list: str, literals: list[str], fact: str = "") -> list[Any]:
    inner = re.sub(r"^(?:of\s+)?(?:these\s*:?\s*)?", "", raw_list.strip(), flags=re.IGNORECASE)
    if (inner.startswith("[") and inner.endswith("]")) or (inner.startswith("(") and inner.endswith(")")):
        inner = inner[1:-1].strip()
    if re.fullmatch(r"(?:an?\s+)?empty list(?: of values)?(?:, which is (?:always|never) true)?",
                    inner, flags=re.IGNORECASE):
        return []
    parts = [p.strip() for p in re.split(r",", inner) if p.strip()]
    return [_restore_operand(fact, p, literals) for p in parts]


def _split_top_level(expr: str, sep_pattern: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    i = 0
    start = 0
    regex = re.compile(sep_pattern, flags=re.IGNORECASE)

    while i < len(expr):
        ch = expr[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            m = regex.match(expr, i)
            if m:
                parts.append(expr[start:i].strip())
                i = m.end()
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


def _extract_outcome_and_stop(text_norm: str) -> tuple[str, str, bool, bool]:
    cleaned = re.sub(r"\b\d+\s*m\b", " ", text_norm)

    decision: str | None = None
    for d in _DECISIONS:
        if re.search(rf"\b{d.lower()}\b", cleaned):
            decision = d
            break

    if decision is None:
        raise CompilationError("Unable to determine rule decision (DECLINE/HOLD/APPROVE)")

    freeze = bool(re.search(r"\bfreeze\s+the\s+account\b|\bfreeze\b", cleaned))

    if re.search(r"\bdon'?t\s+check\s+any\s+further\s+rules\b|\bstop\b", cleaned):
        stop = True
    elif re.search(r"\bkeep\s+checking\s+the\s+rest\b", cleaned):
        stop = False
    else:
        stop = False

    reason = "NONE"
    # Explicit reason codes must be official; do not silently convert an
    # unsupported code to NONE.
    m_reason = re.search(
        r"\breason(?:\s+code)?\s*(?:is|=|:)?\s*([a-z0-9_-]+)\b",
        re.sub(r"\bno fraud reason\b", "", cleaned),
    )
    if m_reason:
        candidate = m_reason.group(1).upper()
        if candidate not in OFFICIAL_REASON_CODES:
            raise CompilationError(f"Unsupported reason code: {candidate}")
        reason = candidate
    else:
        for phrase, code in _REASON_PHRASES:
            if phrase in cleaned:
                reason = code
                break
        else:
            m_code = re.search(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b", cleaned)
            if m_code and m_code.group(1).upper() in OFFICIAL_REASON_CODES:
                reason = m_code.group(1).upper()

    return decision, reason, freeze, stop


def _map_natural_phrase_to_leaf(clause: str, literals: list[str]) -> dict[str, Any] | None:
    s = re.sub(r"\s+once\s+that\s+matches.*$", "", clause.strip(), flags=re.IGNORECASE).rstrip(". ,;")
    low = s.lower()

    # "the same card was used for <N> or more card payments in the <W> minutes before this one"
    m_card = re.match(
        r"^(?:(?:the\s+same|this)\s+card\s+was\s+used\s+for\s+|there\s+(?:are|were)\s+)(\d+)\s+or\s+more\s+card\s+payments?\s+in\s+the\s+(\d+)\s+minutes?\s+before\s+(?:this\s+one|this\s+event)$",
        low,
    )
    if m_card:
        cnt, win = int(m_card.group(1)), int(m_card.group(2))
        fact = {5: "f.card_cnt_5m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(
            win, f"f.card_count_{win}m",
        )
        return {"fact": _normalize_f_fact(_map_published_feature_phrase(fact)), "op": "gte", "value": cnt}

    # "it is sent by RTGS" / "sent by ATAS"
    m_rail = re.match(r"^(?:it\s+is\s+)?sent\s+by\s+(.+)$", s, flags=re.IGNORECASE)
    if m_rail:
        raw_rail = m_rail.group(1).strip()
        val = _restore_literal(raw_rail, literals)
        if isinstance(val, str) and not re.search(r"__qlit_\d+__", raw_rail, flags=re.IGNORECASE):
            val = val.upper()
        return {"fact": _normalize_f_fact("event.rail"), "op": "eq", "value": val}

    # "the customer segment is one of these: ..."
    m_seg_in = re.match(r"^(?:the\s+)?customer\s+segment\s+is\s+(?:one\s+of|in)\s+(.+)$", low)
    if m_seg_in:
        return {
            "fact": "event.customer.segment", "op": "in",
            "value": _parse_list_items(m_seg_in.group(1), literals, "event.customer.segment"),
        }

    # "the memo contains any of these, ignoring case: ..."
    m_memo_ci = re.match(
        r"^(?:the\s+)?memo\s+contains[\s_]+any(?:\s+of\s+these,?\s+ignoring\s+case:?|\s+ignoring\s+case:?)?\s+(.+)$",
        low,
    )
    if m_memo_ci:
        return {"fact": _normalize_f_fact("event.memo"), "op": "contains_any", "value": _parse_list_items(m_memo_ci.group(1), literals)}

    # "the account balance is less/more/at least ... than <N> taka"
    m_bal = re.match(
        r"^(?:the\s+)?account\s+balance\s+is\s+(more\s+than|greater\s+than|less\s+than|at\s+least|no\s+more\s+than|at\s+most)\s+(.+)$",
        low,
    )
    if m_bal:
        pred = m_bal.group(1)
        op = "gte" if "at least" in pred else ("lte" if ("no more" in pred or "at most" in pred) else ("gt" if ("more" in pred or "greater" in pred) else "lt"))
        return {"fact": _normalize_f_fact("account.balance"), "op": op, "value": _restore_literal(m_bal.group(2), literals)}

    # "the amount is <val> or more / or less" (with optional units like Taka / minutes)
    m_amt_bound = re.match(
        r"^(?:the\s+)?amount\s+is\s+(.+?)\s+or[ _](more|less)$",
        low,
    )
    if m_amt_bound:
        op = "gte" if m_amt_bound.group(2) == "more" else "lte"
        return {"fact": _normalize_f_fact("event.amount"), "op": op, "value": _restore_literal(m_amt_bound.group(1), literals)}

    # "the amount is <pred> <val>"
    m_amt_cmp = re.match(
        r"^(?:the\s+)?amount\s+is\s+(more\s+than|greater\s+than|less\s+than|at\s+least|no\s+more\s+than|at\s+most)\s+(.+)$",
        low,
    )
    if m_amt_cmp:
        pred = m_amt_cmp.group(1)
        op = "gte" if "at least" in pred else ("lte" if ("no more" in pred or "at most" in pred) else ("gt" if ("more" in pred or "greater" in pred) else "lt"))
        return {"fact": _normalize_f_fact("event.amount"), "op": op, "value": _restore_literal(m_amt_cmp.group(2), literals)}

    # "the hour in dhaka is at least / more than / less than <N>"
    m_hr = re.match(
        r"^(?:the\s+)?hour(?:\s+in\s+dhaka)?\s+is\s+(more\s+than|greater\s+than|less\s+than|at\s+least|no\s+more\s+than|at\s+most)\s+(.+)$",
        low,
    )
    if m_hr:
        pred = m_hr.group(1)
        op = "gte" if "at least" in pred else ("lte" if ("no more" in pred or "at most" in pred) else ("gt" if ("more" in pred or "greater" in pred) else "lt"))
        return {"fact": _normalize_f_fact("txn.hour"), "op": op, "value": _restore_literal(m_hr.group(2), literals)}

    # "the payee is a confirmed fraudster"
    if re.fullmatch(
        r"(?:the\s+)?(?:payee|counterparty)\s+(?:"
        r"is\s+(?:a\s+)?confirmed\s+fraudster|"
        r"(?:is|was|has\s+been)\s+confirmed\s+as\s+(?:a\s+)?fraudster"
        r"(?:\s+by\s+(?:the\s+)?(?:bank['’]s\s+)?analysts)?)",
        low,
    ):
        return {"fact": _normalize_f_fact("counterparty.confirmed_fraud"), "op": "eq", "value": True}

    # "whether the payee is new equals the number 1" / "the payee is new"
    m_new_eq = re.match(r"^(?:whether\s+(?:the\s+)?(?:payee|counterparty)\s+is\s+new|(?:the\s+)?(?:payee|counterparty)\s+is\s+new)\s+equals?\s+(?:the\s+number\s+)?(.+)$", low)
    if m_new_eq:
        return {"fact": _normalize_f_fact("counterparty.is_new"), "op": "eq", "value": _restore_literal(m_new_eq.group(1), literals)}
    if re.search(r"\b(?:payee|counterparty)\s+is\s+new\b", low):
        return {"fact": _normalize_f_fact("counterparty.is_new"), "op": "eq", "value": True}

    # generic "<fact_phrase> is missing" or "<fact_phrase> is missing or null"
    m_gen_miss = re.match(r"^(.+?)\s+is\s+missing(?:\s+or\s+(?:null|none))?$", low)
    if m_gen_miss:
        phrase = m_gen_miss.group(1).strip()
        fact_map = {
            "the payee age": "event.counterparty.age",
            "payee age": "event.counterparty.age",
        }
        fact_name = fact_map.get(phrase, phrase.replace(" ", "_"))
        return {"fact": _normalize_f_fact(_map_published_feature_phrase(fact_name)), "op": "is_missing", "value": None}

    # "the customer's SIM was swapped <N> minutes ago or less"
    m_sim = re.match(
        r"^(?:(?:the\s+customer'?s|their)\s+)?(?:latest\s+)?sim\s+(?:was\s+)?swap(?:ped)?\s+(?:was\s+)?(\d+)\s+minutes?\s+ago\s+or\s+less$",
        low,
    )
    if m_sim:
        return {"fact": _normalize_f_fact("f.mins_since_sim_swap"), "op": "lte", "value": int(m_sim.group(1))}

    # "it's a transfer to a payee they have never paid before"
    if re.search(r"\btransfer\b.*\bnever\s+paid\s+before\b", low):
        return {"fact": _normalize_f_fact("counterparty.is_new"), "op": "eq", "value": True}

    # "<N> or more outgoing payments ... in the <W> minutes before this one"
    m_out_cnt = re.match(
        r"^(?:the\s+account\s+has\s+(?:already\s+)?(?:sent|made)\s+|there\s+(?:are|were)\s+)?(\d+)\s+or\s+more\s+outgoing\s+payments?(?:\s*\([^)]*\))?(?:\s+from\s+the\s+same\s+account)?\s+in\s+the\s+(\d+)\s+minutes?\s+before\s+(?:this\s+one|this\s+event)$",
        low,
    )
    if m_out_cnt:
        threshold = int(m_out_cnt.group(1))
        win = int(m_out_cnt.group(2))
        return {"fact": "f.out_cnt_60m" if win == 60 else f"f.out_count_{win}m",
                "op": "gte", "value": threshold}

    # "failed to log in <N> or more times in the <W> minutes before this event"
    m_fail_login = re.match(
        r"^(?:the\s+customer\s+has\s+)?failed\s+to\s+log\s+in\s+(\d+)\s+or\s+more\s+times?\s+in\s+the\s+(\d+)\s+minutes?\s+before\s+(?:this\s+event|this\s+one)$",
        low,
    )
    if m_fail_login:
        threshold = int(m_fail_login.group(1))
        win = int(m_fail_login.group(2))
        return {"fact": "f.failed_25m" if win == 25 else f"f.failed_logins_{win}m",
                "op": "gte", "value": threshold}

    # "the amount is <N> Taka or more" / "at least <N> Taka"
    m_amt_gte = re.match(
        r"^(?:the\s+)?amount\s+is\s+(\d+)\s*(?:taka)?\s+or\s+more$|^at\s+least\s+(\d+)\s*(?:taka)?$",
        low,
    )
    if m_amt_gte:
        val = int(m_amt_gte.group(1) or m_amt_gte.group(2))
        return {"fact": _normalize_f_fact("event.amount"), "op": "gte", "value": val}

    # "the amount is at least <N> Taka"
    m_amt_at_least = re.match(r"^(?:the\s+)?amount\s+is\s+at\s+least\s+(\d+)\s*(?:taka)?$", low)
    if m_amt_at_least:
        return {"fact": _normalize_f_fact("event.amount"), "op": "gte", "value": int(m_amt_at_least.group(1))}

    # "this account already made at least <N> outgoing payment(s) (...) in the <W> minutes before this one"
    m_out_at_least = re.match(
        r"^(?:this|the)\s+account\s+(?:has\s+)?(?:already\s+)?(?:sent|made)\s+at\s+least\s+(\d+)\s+outgoing\s+payments?(?:\s*\([^)]*\))?\s+in\s+the\s+(\d+)\s+minutes?\s+before\s+(?:this\s+one|this\s+event)$",
        low,
    )
    if m_out_at_least:
        threshold, win = map(int, m_out_at_least.groups())
        return {"fact": "f.out_cnt_60m" if win == 60 else f"f.out_count_{win}m",
                "op": "gte", "value": threshold}

    return None


def _parse_condition_clause(clause: str, literals: list[str]) -> dict[str, Any]:
    s = _strip_outer_parens(clause)
    s = re.sub(r"\bon\s+top\s+of\s+(?:both\s+of\s+those|that)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" ,;")
    # protect boundary phrases "or more" / "or less" and "is missing or null" from boolean OR split
    s = re.sub(r"\b(is\s+missing)\s+or\s+(?:null|none)\b", r"\1", s, flags=re.IGNORECASE).strip(" ,;")
    s = re.sub(r"\bor\s+(more|less)\b", r"or_\1", s, flags=re.IGNORECASE).strip(" ,;")
    low = s.lower()

    if not s or low in ("empty all", "empty_all", "empty", "none", "true", "always"):
        return {"all": []}
    if low in ("empty any", "empty_any", "false", "never"):
        return {"any": []}

    empty_group = re.fullmatch(
        r"(all|any)(?: one)? of (?:an? |the )?empty (?:list|group) of conditions"
        r"(?: (?:are|is) met)?(?:, which is (?:always|never) true)?",
        low,
    )
    if empty_group:
        return {empty_group.group(1): []}

    spoken_group = re.fullmatch(
        r"(all of these|any(?: one)? of these|(?:\d+|two|three|four|five|six|seven|eight|nine|ten)"
        r"\s+(?:things|conditions)(?:\s+(?:come together|are met))?)\s*:\s*(.+)",
        s, flags=re.IGNORECASE,
    )
    if spoken_group:
        header, body = spoken_group.groups()
        group = "any" if header.lower().startswith("any") else "all"
        parts = _split_top_level(
            body, r"\s*[,;](?!\s*(?:ignoring\s+case\b|__qlit_\d+__))\s*(?:(?:and|or)\s+)?",
        )
        if len(parts) == 1:
            parts = _split_top_level(body, rf"\s+{'or' if group == 'any' else 'and'}\s+")
        return {group: [_parse_condition_clause(part, literals) for part in parts]}

    if low.startswith("both "):
        return {"all": [_parse_condition_clause(part, literals)
                        for part in _split_top_level(s[5:], r"\s+and\s+")]}

    # Negation wrappers: "it is not the case that ..." or "not ..."
    m_it_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_it_not:
        return {"not": _parse_condition_clause(m_it_not.group(1), literals)}

    m_not = re.match(r"^not\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"not": _parse_condition_clause(m_not.group(1), literals)}

    # Explicit group header: "all of: ..." / "any of: ..."
    m_hdr = re.match(r"^(all|any)(?:\s+of)?\s*[:(]\s*(.+?)\s*\)?$", s, flags=re.IGNORECASE)
    if m_hdr:
        grp_op = m_hdr.group(1).lower()
        body = _strip_outer_parens(m_hdr.group(2))
        if not body or body.lower() in ("empty", "none"):
            return {grp_op: []}
        sep_pat = r"\s+and\s+" if grp_op == "all" else r"\s+or\s+"
        sub_parts = _split_top_level(body, sep_pat)
        if len(sub_parts) > 1:
            return {grp_op: [_parse_condition_clause(p, literals) for p in sub_parts]}
        return {grp_op: [_parse_condition_clause(body, literals)]}

    # "either <A> or <B>"
    m_either = re.match(r"^either\s+(.+)$", s, flags=re.IGNORECASE)
    if m_either:
        or_sub = _split_top_level(m_either.group(1), r"\s+or\s+")
        if len(or_sub) > 1:
            return {"any": [_parse_condition_clause(p, literals) for p in or_sub]}

    # "A and either B or C": split top-level AND first so the either-group stays an any-group
    if re.search(r"\band\s+either\b", s, flags=re.IGNORECASE):
        _and_first = _split_top_level(s, r"\s+and\s+")
        if len(_and_first) > 1:
            return {"all": [_parse_condition_clause(p, literals) for p in _and_first]}

    # Top-level boolean combinators: "or" first (lower precedence), then "and"
    or_parts = _split_top_level(s, r"\s+or\s+")
    if len(or_parts) > 1:
        return {"any": [_parse_condition_clause(p, literals) for p in or_parts]}

    and_parts = _split_top_level(s, r"\s+and\s+")
    if len(and_parts) > 1:
        return {"all": [_parse_condition_clause(p, literals) for p in and_parts]}

    s = re.sub(r"\bor_(more|less)\b", r"or \1", s, flags=re.IGNORECASE).strip(" ,;")
    low = s.lower()
    natural = _map_natural_phrase_to_leaf(s, literals)
    if natural is not None:
        return natural

    # is_missing
    m_missing = re.match(r"^([a-z0-9_.]+)\s+(?:is\s+missing(?:\s+or\s+null)?|missing)$", low)
    if m_missing:
        return {"fact": _normalize_f_fact(m_missing.group(1)), "op": "is_missing", "value": None}

    # contains_any
    m_contains = re.match(
        r"^([a-z0-9_.]+)\s+(?:contains[_\s]+any(?:\s+of\s+these,?\s+ignoring\s+case:?)?|contains_any)\s+(.+)$",
        low,
    )
    if m_contains:
        fact_name = m_contains.group(1)
        items = _parse_list_items(m_contains.group(2), literals)
        return {"fact": _normalize_f_fact(_map_published_feature_phrase(fact_name)), "op": "contains_any", "value": items}

    # in / not_in list
    m_in = re.match(r"^([a-z0-9_.]+)\s+(?:is\s+one\s+of|in)\s+(.+)$", low)
    if m_in:
        fact = _map_published_feature_phrase(m_in.group(1))
        return {"fact": fact, "op": "in", "value": _parse_list_items(m_in.group(2), literals, fact)}

    m_not_in = re.match(r"^([a-z0-9_.]+)\s+(?:is\s+none\s+of|not[_\s]+in)\s+(.+)$", low)
    if m_not_in:
        fact = _map_published_feature_phrase(m_not_in.group(1))
        return {"fact": fact, "op": "not_in", "value": _parse_list_items(m_not_in.group(2), literals, fact)}

    m_nat_bound = re.fullmatch(r"(?:the\s+)?(.+?)\s+is\s+(.+?)\s+or\s+(more|less)", low)
    if m_nat_bound:
        fact = _comparison_fact(m_nat_bound.group(1))
        return {"fact": fact, "op": "gte" if m_nat_bound.group(3) == "more" else "lte",
                "value": _restore_operand(fact, m_nat_bound.group(2), literals)}

    # Symbolic & word comparison operators
    op_patterns: list[tuple[str, str]] = [
        (r"^([a-z0-9_.]+)\s*(?:>=|(?:is\s+)?(?:at\s+least|gte)\b)\s*(.+)$", "gte"),
        (r"^([a-z0-9_.]+)\s*(?:<=|(?:is\s+)?(?:no\s+more\s+than|at\s+most|lte)\b)\s*(.+)$", "lte"),
        (r"^([a-z0-9_.]+)\s*(?:!=|<>|is\s+not\s+equal(?:\s+to)?|is\s+something\s+other\s+than|not\s+equal(?:\s+to)?|neq)\s*(.+)$", "neq"),
        (r"^([a-z0-9_.]+)\s*(?:>|(?:is\s+)?(?:more\s+than|greater\s+than|gt)\b)\s*(.+)$", "gt"),
        (r"^([a-z0-9_.]+)\s*(?:<|(?:is\s+)?(?:less\s+than|lt)\b)\s*(.+)$", "lt"),
        (r"^([a-z0-9_.]+)\s*(?:==|=|(?:is\s+equal\s+to|equals?|eq|is)\b)\s*(.+)$", "eq"),
    ]
    for pattern, op_name in op_patterns:
        m_cmp = re.match(pattern, low)
        if m_cmp:
            fact = _normalize_f_fact(_map_published_feature_phrase(m_cmp.group(1)))
            return {
                "fact": fact,
                "op": op_name,
                "value": _restore_operand(fact, m_cmp.group(2), literals),
            }

    m_nat_cmp = re.match(
        r"^(?:the\s+)?(.+?)\s+is\s+(more\s+than|greater\s+than|less\s+than|at\s+least|no\s+more\s+than|at\s+most)\s+(.+)$",
        low,
    )
    if m_nat_cmp:
        fact = _comparison_fact(m_nat_cmp.group(1))
        pred = m_nat_cmp.group(2)
        op = "gte" if "at least" in pred else ("lte" if ("no more" in pred or "at most" in pred) else ("gt" if ("more" in pred or "greater" in pred) else "lt"))
        return {"fact": fact, "op": op, "value": _restore_operand(fact, m_nat_cmp.group(3), literals)}

    m_nat_eq = re.fullmatch(
        r"(?:the\s+)?(.+?)\s+(is not equal to|is something other than|is equal to|equals?)\s+(.+)",
        low,
    )
    if m_nat_eq:
        phrase, operator, token = m_nat_eq.groups()
        fact = _comparison_fact(phrase)
        token = re.sub(r"^the\s+(?:number|string)\s+", "", token)
        op = "neq" if operator in {"is not equal to", "is something other than"} else "eq"
        return {"fact": fact, "op": op, "value": _restore_operand(fact, token, literals)}

    raise CompilationError(f"Unsupported rule condition syntax: {clause!r}")


def _normalize_f_fact(fact_name: str) -> str:
    if not isinstance(fact_name, str):
        return fact_name
    s = fact_name.strip()
    if s.lower().startswith("f."):
        body = re.sub(r"[\s]+", "_", s[2:].strip().lower())
        body = re.sub(r"_+", "_", body).strip("_")
        return f"f.{body}" if body else s
    return s



def _compile_disabled_rule(raw_rule: dict, idx: int) -> CompiledRule:
    rule_id = str(raw_rule.get("id") or f"rule_{idx + 1}")
    priority = int(raw_rule.get("priority", idx + 1))
    raw_then = raw_rule.get("then") if isinstance(raw_rule.get("then"), dict) else {}
    reason = str(raw_then.get("reason") or "NONE").upper()
    if reason not in OFFICIAL_REASON_CODES:
        raise CompilationError(f"Rule {rule_id!r} has unsupported reason code: {reason}")
    decision = str(raw_then.get("decision") or "APPROVE").upper()
    if decision not in ("DECLINE", "HOLD", "APPROVE"):
        decision = "APPROVE"
    freeze = bool(raw_then.get("freeze", False))
    stop = bool(raw_rule.get("stop", False))
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=False,
        when={"all": []},
        then={"decision": decision, "reason": reason, "freeze": freeze},
        stop=stop,
    )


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

    decision, reason, freeze, parsed_stop = _extract_outcome_and_stop(norm)
    final_stop = stop or parsed_stop

    cond_part = norm
    if re.search(r"\b(?:if|when)\b", norm):
        parts = re.split(r"\b(?:if|when)\b", norm, maxsplit=1)
        after_if = parts[1].strip()
        after_if = re.split(
            r",\s*(?:then\s+)?(?:decline|hold|approve)\b|\bthen\s+(?:decline|hold|approve)\b",
            after_if,
            maxsplit=1,
        )[0].strip()
        after_if = re.sub(r"\bonce\s+that\s+matches\b.*$", "", after_if).strip(" ,;.")
        cond_part = after_if
    else:
        cond_part = re.split(r"\bwhen\b", norm, maxsplit=1)[-1].strip()
        cond_part = re.sub(r"\s+once\s+that\s+matches.*$", "", cond_part).strip(" ,;")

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
        stop=final_stop,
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
        compiled_rules = [
            _compile_disabled_rule(r, idx) if isinstance(r, dict) and r.get("enabled") is False
            else _compile_single_rule(r, idx)
            for idx, r in enumerate(raw_rules)
        ]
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
