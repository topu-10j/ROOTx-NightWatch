from __future__ import annotations
import pytest
from pathlib import Path
import json

import asyncio

from app.ast_validator import validate_ast_node, validate_condition, validate_ruleset
from app.compiler import compile_ruleset
from app.contracts import CompilationError, CompiledRule, CompiledRuleset
from app.operators import eval_ast
from app.rule_engine import evaluate, referenced_facts


def test_baseline_contracts_and_dataclasses() -> None:
    rule = CompiledRule(
        id="R-BASE",
        priority=1,
        enabled=True,
        when={"fact": "event.amount", "op": "gt", "value": 100},
        then={"decision": "HOLD", "reason": "NONE", "freeze": False},
        stop=False,
    )
    rs = CompiledRuleset(version="v1", default={"decision": "APPROVE", "reason": "NONE"}, rules=[rule])
    assert rs.rules[0].id == "R-BASE"


def test_compile_night_0_r1_and_r2_paraphrases() -> None:
    r1_raw = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
                    "they have never paid before, and on top of both of those either the amount is 50000 Taka or "
                    "more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, "
                    "card payments or bill payments) in the 10 minutes before this one, then decline it as an "
                    "account takeover, freeze the account, and don't check any further rules."
                ),
            }
        ],
    }
    compiled_r1 = asyncio.run(compile_ruleset(r1_raw))
    rule_r1 = compiled_r1.rules[0]
    assert rule_r1.then == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
    assert rule_r1.stop is True

    matched_facts = {
        "f.mins_since_sim_swap": 60,
        "counterparty.is_new": True,
        "event.amount": 1000,
        "f.out_count_10m": 1,
    }
    assert eval_ast(rule_r1.when, matched_facts) is True

    r2_raw = {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": (
                    "Decline it as an account takeover and freeze the account when three things come together: "
                    "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this "
                    "customer has never paid before, and either the amount is at least 50000 Taka or this "
                    "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or "
                    "bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
                ),
            },
            {
                "id": "R-ATO-03",
                "priority": 20,
                "enabled": True,
                "text": (
                    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
                    "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
                    "takeover, and keep checking the rest."
                ),
            },
        ],
    }
    compiled_r2 = asyncio.run(compile_ruleset(r2_raw))
    assert len(compiled_r2.rules) == 2
    assert compiled_r2.rules[1].then == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    assert compiled_r2.rules[1].stop is False
    assert "f.failed_logins_45m" in referenced_facts(compiled_r2)


def test_not_vs_neq_not_in_quoted_list_and_empty_string_contains_any() -> None:
    raw = {
        "version": "2026.3",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-LIST",
                "priority": 1,
                "enabled": True,
                "text": 'DECLINE if event.memo contains any of these, ignoring case: ["টেস্ট বাংলা", ""] and event.rail is none of these: ["RTGS"]',
            },
            {
                "id": "R-NOT-VS-NEQ",
                "priority": 2,
                "enabled": True,
                "text": "HOLD if it is not the case that event.amount is 500",
            },
        ],
    }
    compiled = asyncio.run(compile_ruleset(raw))

    # Empty string literal "" in contains_any matches any present string, while missing memo returns False
    assert eval_ast(compiled.rules[0].when, {"event.memo": "যেকোনো টেক্সট", "event.rail": "NPSB"}) is True
    assert eval_ast(compiled.rules[0].when, {"event.rail": "NPSB"}) is False
    assert eval_ast(compiled.rules[0].when, {"event.memo": "x", "event.rail": "RTGS"}) is False

    # Missing fact with `not` around leaf becomes True because leaf evaluates to False
    assert eval_ast(compiled.rules[1].when, {}) is True
    # Strict neq on missing fact is False
    assert eval_ast({"fact": "event.amount", "op": "neq", "value": 500}, {}) is False


def test_ast_validator_unknown_fact_type_mismatch_and_depth() -> None:
    mismatch_node = {"fact": "counterparty.is_new", "op": "eq", "value": 1}
    validate_ast_node(mismatch_node)
    assert eval_ast(mismatch_node, {"counterparty.is_new": True}) is False

    unknown_fact_node = {"fact": "unknown.custom_metric", "op": "gte", "value": 10}
    validate_ast_node(unknown_fact_node)
    assert eval_ast(unknown_fact_node, {}) is False

    deep: dict = {"fact": "event.amount", "op": "gt", "value": 0}
    for _ in range(10):
        deep = {"op": "not", "child": deep}
    try:
        validate_ast_node(deep, max_depth=4)
        assert False, "Expected CompilationError"
    except CompilationError as exc:
        assert isinstance(exc, CompilationError) and bool(str(exc))


def test_empty_groups_priority_ties_stop_disabled_and_cache_invalidation() -> None:
    raw_v1 = {
        "version": "1.0",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-TIE-Z",
                "priority": 10,
                "enabled": True,
                "text": "If empty all, then hold it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-TIE-A",
                "priority": 10,
                "enabled": True,
                "text": "If empty any, then decline it as card testing, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-AFTER-STOP",
                "priority": 20,
                "enabled": True,
                "text": "If f.out_sum_30m more than 100, then decline it as social engineering scam, and don't check any further rules.",
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "If f.disabled_fact is missing or null, then decline it as dormant reactivation, freeze the account, and don't check any further rules.",
            },
        ],
    }
    c1 = asyncio.run(compile_ruleset(raw_v1))
    assert "f.disabled_fact" not in referenced_facts(c1)
    assert "f.out_sum_30m" in referenced_facts(c1)

    res1 = evaluate(c1, {"f.out_sum_30m": 500, "ignored_extra": 123})
    assert res1.matched_rules == ["R-TIE-Z", "R-AFTER-STOP"]
    assert res1.decision == "DECLINE"
    assert res1.reason_codes == ["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"]
    assert res1.freeze is False
    assert res1.facts == {"f.out_sum_30m": 500}

    # Changing rule text must not serve stale cached AST
    raw_v2 = {
        "version": "1.0",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-TIE-Z",
                "priority": 10,
                "enabled": True,
                "text": "If empty all, then decline it as mule activity, freeze the account, and don't check any further rules.",
            }
        ],
    }
    c2 = asyncio.run(compile_ruleset(raw_v2))
    res2 = evaluate(c2, {})
    assert res2.decision == "DECLINE"
    assert res2.freeze is True


def test_compilation_error_and_llm_fallback() -> None:
    bad_raw = {
        "version": "1.0",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-ERR", "priority": 1, "enabled": True, "text": "invalid uncompilable rule"}],
    }
    try:
        asyncio.run(compile_ruleset(bad_raw))
        assert False, "Expected CompilationError"
    except CompilationError as exc:
        assert isinstance(exc, CompilationError) and bool(str(exc))

    async def _fallback(_: dict) -> CompiledRuleset:
        return CompiledRuleset(
            version="1.0",
            default={"decision": "APPROVE", "reason": "NONE"},
            rules=[
                CompiledRule(
                    id="R-ERR",
                    priority=1,
                    enabled=True,
                    when={"fact": "event.amount", "op": "gte", "value": 10},
                    then={"decision": "HOLD", "reason": "NONE", "freeze": False},
                    stop=False,
                )
            ],
        )

    compiled_fb = asyncio.run(compile_ruleset(bad_raw, llm_fallback=_fallback))
    assert compiled_fb.rules[0].id == "R-ERR"


from app.operators import eval_ast


def _leaf(fact, op, value=None, **kw):
    return {"fact": fact, "op": op, "value": value, **kw}


def test_int_precision_no_float_coercion():
    big = 2**53
    assert eval_ast(_leaf("x", "gt", big), {"x": big + 1})
    assert not eval_ast(_leaf("x", "eq", big), {"x": big + 1})
    assert eval_ast(_leaf("x", "neq", big), {"x": big + 1})
    assert eval_ast(_leaf("x", "lt", big + 1), {"x": big})


def test_bool_is_not_int():
    assert not eval_ast(_leaf("x", "eq", 1), {"x": True})
    assert not eval_ast(_leaf("x", "gt", 0), {"x": True})
    assert not eval_ast(_leaf("x", "in", [1]), {"x": True})


def test_neq_missing_and_null_do_not_match():
    assert not eval_ast(_leaf("x", "neq", 5), {})
    assert not eval_ast(_leaf("x", "neq", 5), {"x": None})


def test_exact_strings_vs_contains_any_normalization():
    nfc, nfd = "\u00e9", "e\u0301"
    assert not eval_ast(_leaf("s", "eq", nfc), {"s": nfd})
    assert not eval_ast(_leaf("s", "in", [nfc]), {"s": nfd})
    assert not eval_ast(_leaf("s", "eq", "abc"), {"s": "ABC"})
    assert eval_ast({"fact": "s", "op": "contains_any", "values": ["ABC"]}, {"s": "xxabcxx"})
    assert eval_ast({"fact": "s", "op": "contains_any", "values": [nfc]}, {"s": "caf" + nfd})


def test_official_ast_shape():
    t, f = _leaf("x", "eq", 1), _leaf("x", "eq", 2)
    facts = {"x": 1}
    assert eval_ast({"all": [t, t]}, facts)
    assert not eval_ast({"all": [t, f]}, facts)
    assert eval_ast({"any": [f, t]}, facts)
    assert eval_ast({"not": f}, facts)


def test_validator_accepts_official_group_shapes():
    from app.ast_validator import validate_ast_node
    leaf = _leaf("x", "eq", 1)
    validate_ast_node({"all": [leaf, {"any": [leaf]}, {"not": leaf}]})


def test_rail_case_or_less_unknown_fact_and_reasons():
    asyncio.run(_run_rail_case_or_less_unknown_fact_and_reasons())


async def _run_rail_case_or_less_unknown_fact_and_reasons():
    raw = {
        "version": "1.0",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-RAIL",
                "priority": 1,
                "enabled": True,
                "text": "If it is sent by RTGS, decline it with no fraud reason.",
            },
            {
                "id": "R-LESS",
                "priority": 2,
                "enabled": True,
                "text": "If the amount is 10 Taka or less, approve it, and keep checking the rest.",
            },
            {
                "id": "R-UNKNOWN",
                "priority": 3,
                "enabled": True,
                "text": "If the risk score is more than 80, hold it for the analysts as mule activity.",
            },
        ],
    }
    compiled = await compile_ruleset(raw)
    assert compiled.rules[0].when == {"fact": "event.rail", "op": "eq", "value": "RTGS"}
    assert compiled.rules[0].then["reason"] == "NONE"
    assert compiled.rules[1].when == {"fact": "event.amount", "op": "lte", "value": 10}
    assert compiled.rules[2].when["fact"] == "risk_score"
    assert compiled.rules[2].then["reason"] == "MULE_ACTIVITY"


def test_member2_validator_and_edge_cases():
    from app.ast_validator import validate_ruleset
    from app.contracts import CompilationError

    async def _run():
        # 1. Negation ("it is not the case that ...") and "is missing or null"
        raw_ok = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-NEG-MISS",
                    "priority": 5,
                    "enabled": True,
                    "text": "If it is not the case that event.counterparty.age is missing or null, hold it for the analysts as social engineering scam, and keep checking the rest.",
                }
            ],
        }
        compiled = await compile_ruleset(raw_ok)
        assert compiled.rules[0].when == {
            "not": {"fact": "event.counterparty.age", "op": "is_missing", "value": None}
        }
        assert compiled.rules[0].then == {
            "decision": "HOLD",
            "reason": "SOCIAL_ENGINEERING_SCAM",
            "freeze": False,
        }
        assert compiled.rules[0].stop is False

        # 2. Invalid AST / operator / decision in ast_validator
        invalid_ruleset = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-BAD",
                    "priority": 1,
                    "enabled": True,
                    "when": {"fact": "event.amount", "op": "bogus_op", "value": 10},
                    "then": {"decision": "INVALID_DECISION", "reason": "NONE", "freeze": False},
                    "stop": False,
                }
            ],
        }
        try:
            validate_ruleset(invalid_ruleset)
            assert False, "Expected CompilationError from validate_ruleset"
        except CompilationError:
            pass

    asyncio.run(_run())


def test_personal_groups_and_invalid_syntax_errors():
    from app.contracts import CompilationError

    async def _run():
        raw_groups = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ALL-ANY",
                    "priority": 1,
                    "enabled": True,
                    "text": "If event.amount is more than 5000 and either event.rail is RTGS or event.memo contains_any of these, ignoring case: urgent, bonus, then decline it as mule activity, and don't check any further rules.",
                }
            ],
        }
        compiled = await compile_ruleset(raw_groups)
        assert len(compiled.rules) == 1
        assert compiled.rules[0].stop is True
        assert compiled.rules[0].then["decision"] == "DECLINE"
        assert compiled.rules[0].then["reason"] == "MULE_ACTIVITY"

        raw_bad = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-NO-OUTCOME",
                    "priority": 1,
                    "enabled": True,
                    "text": "If event.amount is more than 100",
                }
            ],
        }
        try:
            await compile_ruleset(raw_bad)
            assert False, "Expected CompilationError for missing outcome"
        except CompilationError:
            pass

    asyncio.run(_run())


def test_five_final_issues_night0_disabled_unicode_reasons_features():
    from app.ast_validator import validate_ruleset
    from app.contracts import CompilationError

    async def _run():
        # 1. Disabled rule with unparseable text must not fail compilation
        raw_disabled = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-OFF",
                    "priority": 1,
                    "enabled": False,
                    "text": "totally invalid unparseable nonsense condition !!!",
                }
            ],
        }
        compiled_off = await compile_ruleset(raw_disabled)
        assert len(compiled_off.rules) == 1
        assert compiled_off.rules[0].enabled is False

        # 2. Validator enforces official reason codes
        bad_reason_ruleset = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-BAD-REASON",
                    "priority": 1,
                    "enabled": True,
                    "when": {"fact": "event.amount", "op": "gt", "value": 100},
                    "then": {"decision": "DECLINE", "reason": "INVENTED_REASON", "freeze": False},
                    "stop": False,
                }
            ],
        }
        try:
            validate_ruleset(bad_reason_ruleset)
            assert False, "Expected CompilationError for non-official reason code"
        except CompilationError:
            pass

        # 3. Unicode / Bangla literal preservation
        raw_unicode = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-BN",
                    "priority": 2,
                    "enabled": True,
                    "text": "If event.memo is \"জরুরি টাকা\", hold it for the analysts as account takeover.",
                }
            ],
        }
        compiled_bn = await compile_ruleset(raw_unicode)
        assert compiled_bn.rules[0].when["value"] == "জরুরি টাকা"

        # 4. Exact Night 0 fixture compilation (if ruleset present in fixtures/night_0.json)
        fixture_path = Path("fixtures/night_0.json")
        if fixture_path.exists():
            data = json.loads(fixture_path.read_text(encoding="utf-8"))
            candidate = data.get("ruleset") if isinstance(data, dict) and isinstance(data.get("ruleset"), dict) else (
                data if isinstance(data, dict) and "rules" in data else None
            )
            if candidate is not None:
                compiled_n0 = await compile_ruleset(candidate)
                assert len(compiled_n0.rules) >= 1

        # 5. Published feature phrase mapping
        raw_feat = {
            "version": "1.0",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-FEAT",
                    "priority": 3,
                    "enabled": True,
                    "text": "If failed_logins_45m is more than 3, decline it as card testing.",
                }
            ],
        }
        compiled_feat = await compile_ruleset(raw_feat)
        assert compiled_feat.rules[0].when["fact"] == "f.failed_logins_45m"

    asyncio.run(_run())


def test_read_only_condition_uses_the_shared_ast_and_runs_in_the_vm():
    source = {"op": "all", "clauses": [
        {"op": "in", "left": {"fact": "event.rail"}, "values": ["RTGS"]},
        {"op": "not", "child": _leaf("f.failed_logins_30m", "gte", 3)},
    ]}
    condition = validate_condition(source)
    expected = {"all": [
        _leaf("event.rail", "in", ["RTGS"]),
        {"not": _leaf("f.failed_logins_30m", "gte", 3)},
    ]}
    assert json.loads(json.dumps(condition)) == expected
    validate_ast_node(condition)
    assert eval_ast(condition, {"event.rail": "RTGS", "f.failed_logins_30m": 2})
    assert not eval_ast(condition, {"event.rail": "RTGS", "f.failed_logins_30m": 3})
    assert not eval_ast(condition, {"event.rail": "rtgs", "f.failed_logins_30m": 2})
    with pytest.raises(TypeError):
        condition["any"] = []
    with pytest.raises(TypeError):
        condition["all"].append(_leaf("x", "is_missing"))
    with pytest.raises(TypeError):
        condition["all"][0]["value"].append("NPSB")
    source["clauses"][0]["values"].append("NPSB")
    assert condition == expected


def test_night0_exact_official_ruleset_asts():
    fixture = Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    events = [row["event"] for row in data["deliveries"]]
    raw_start = next(ev["config"]["rules"] for ev in events if ev["type"] == "SESSION_START")
    raw_update = next(ev["rules"] for ev in events if ev["type"] == "RULES_UPDATE")
    async def _run():
        start = await compile_ruleset(raw_start)
        update = await compile_ruleset(raw_update)
        assert (start.version, update.version) == ("R-1", "R-2")
        assert start.default == update.default == {"decision": "APPROVE", "reason": "NONE"}
        decline = CompiledRule(
            "R-ATO-02", 10, True,
            {"all": [
                _leaf("f.mins_since_sim_swap", "lte", 60),
                _leaf("counterparty.is_new", "eq", True),
                {"any": [
                    _leaf("event.amount", "gte", 50000),
                    _leaf("f.out_count_10m", "gte", 1),
                ]},
            ]},
            {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, True,
        )
        hold = CompiledRule(
            "R-ATO-03", 20, True,
            {"all": [
                _leaf("f.failed_logins_45m", "gte", 2),
                _leaf("f.mins_since_sim_swap", "lte", 60),
            ]},
            {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, False,
        )
        assert start.rules == [decline]
        assert update.rules == [decline, hold]
        facts = {
            "f.mins_since_sim_swap": 61, "counterparty.is_new": True,
            "event.amount": 50000, "f.out_count_10m": 2, "f.failed_logins_45m": 3,
        }
        for compiled in (start, update):
            assert evaluate(compiled, facts).decision == "APPROVE"
            assert evaluate(compiled, {**facts, "f.mins_since_sim_swap": 60}).decision == "DECLINE"

    asyncio.run(_run())


@pytest.mark.parametrize("bad_reason", [None, "", "UNKNOWN_REASON", "ACCOUNT_FROZEN", "none"])
@pytest.mark.parametrize("target", ["default", "rule"])
def test_reason_validation_checks_compiled_ruleset_objects(bad_reason, target):
    valid_default = {"decision": "APPROVE", "reason": "NONE"}
    valid_then = {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}
    if target == "default":
        valid_default["reason"] = bad_reason
    else:
        valid_then["reason"] = bad_reason
    rules = CompiledRuleset("strict", valid_default, [
        CompiledRule("strict", 1, True, {"all": []}, valid_then, False),
    ])
    with pytest.raises(CompilationError, match="reason code"):
        validate_ruleset(rules)


@pytest.mark.parametrize(("text", "condition"), [
    (
        "If the counterparty was confirmed as a fraudster by the analysts, "
        "then decline it as mule activity.",
        _leaf("counterparty.confirmed_fraud", "eq", True),
    ),
    (
        "If event.amount is more than 5000 and either event.rail is RTGS or "
        'event.memo contains any of these, ignoring case: ["urgent and late", "refund"], '
        "then decline it as social engineering scam.",
        {"all": [
            _leaf("event.amount", "gt", 5000),
            {"any": [
                _leaf("event.rail", "eq", "RTGS"),
                _leaf("event.memo", "contains_any", ["urgent and late", "refund"]),
            ]},
        ]},
    ),
    (
        "If all of an empty list of conditions are met, which is always true, "
        "then approve it with no fraud reason and keep checking the rest.",
        {"all": []},
    ),
    (
        "If any of an empty list of conditions are met, which is never true, "
        "then hold it with no fraud reason.",
        {"any": []},
    ),
    (
        "If event.rail is one of an empty list of values, which is never true, "
        "then hold it with no fraud reason.",
        _leaf("event.rail", "in", []),
    ),
    (
        "If both event.amount is at least 123 and event.rail is none of these: rtgs, npsb, "
        "then hold it with no fraud reason.",
        {"all": [_leaf("event.amount", "gte", 123), _leaf("event.rail", "not_in", ["RTGS", "NPSB"])]},
    ),
    (
        "If the same card was used for 3 or more card payments in the 30 minutes before this one, "
        "then hold it as card testing.",
        _leaf("f.card_30m", "gte", 3),
    ),
    (
        "If the customer has failed to log in 7 or more times in the 25 minutes before this event, "
        "then hold it as an account takeover.",
        _leaf("f.failed_25m", "gte", 7),
    ),
    (
        "If the account has already made 4 or more outgoing payments (transfers, MFS cash-outs, "
        "card payments or bill payments) in the 60 minutes before this one, then hold it as mule activity.",
        _leaf("f.out_cnt_60m", "gte", 4),
    ),
    (
        "If event.amount is 100 Taka or less, hold it with no fraud reason.",
        _leaf("event.amount", "lte", 100),
    ),
    (
        "If the number of earlier bill payments by the same account in the 20 minutes "
        "before this event is at least 2, hold it as mule activity.",
        _leaf("f.bills_20m", "gte", 2),
    ),
    (
        "If event.customer.segment is one of these: [STUDENT,SALARIED], hold it as mule activity.",
        _leaf("event.customer.segment", "in", ["STUDENT", "SALARIED"]),
    ),
    (
        "If the amount is not equal to 42 Taka, hold it with no fraud reason.",
        _leaf("event.amount", "neq", 42),
    ),
])
def test_general_spoken_conditions(text, condition):
    compiled = asyncio.run(compile_ruleset({
        "version": "independent", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "ADVERSARIAL", "priority": 1, "enabled": True, "text": text}],
    }))
    assert compiled.rules[0].when == condition
