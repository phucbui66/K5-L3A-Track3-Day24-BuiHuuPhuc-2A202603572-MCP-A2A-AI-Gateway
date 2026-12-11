from __future__ import annotations

from datetime import datetime
from typing import Any

from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter

ISSUES = {
    "canceled_order_paid",
    "unavailable_order_paid",
    "late_delivery_seller",
    "late_delivery_logistics",
    "valid_split_payment",
    "payment_mismatch",
    "duplicate_charge",
    "refund_pending",
    "refund_failed",
    "unsupported_claim",
    "insufficient_evidence",
}


def _money(value: Any) -> float:
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _date(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _rows(data: Any, key: str) -> list[dict[str, Any]]:
    value = data.get(key, []) if isinstance(data, dict) else []
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _policy_value(policy: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in policy:
            return policy[name]
    return None


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Investigate one complaint using scoped MCP evidence only."""
    cid = case["case_id"]
    order_id = (case.get("referenced_order_ids") or [None])[0]
    refs: list[str] = []

    async def ask(agent: str, code: str, tool: str, **arguments: str) -> dict[str, Any]:
        trace.emit(
            case_id=cid, event_type="task_assigned", actor="coordinator",
            target=agent, decision_code=code,
        )
        result = await gateway.call(tool, case_id=cid, **arguments)
        ref = result.get("evidence_ref")
        if not isinstance(ref, str):
            raise ValueError(f"{tool} returned no evidence_ref")
        refs.append(ref)
        trace.emit(
            case_id=cid, event_type="tool_result_consumed", actor=agent,
            tool_name=tool, evidence_refs=[ref],
        )
        trace.emit(
            case_id=cid, event_type="handoff", actor=agent, target="coordinator",
            decision_code=code,
        )
        value = result.get("data")
        if not isinstance(value, dict):
            raise ValueError(f"{tool} returned invalid data")
        return value

    def finish(output: dict[str, Any], code: str = "PASS") -> dict[str, Any]:
        output["evidence_refs"] = list(dict.fromkeys(refs))
        trace.emit(
            case_id=cid, event_type="verification_completed", actor="verifier",
            decision_code=code, evidence_refs=output["evidence_refs"],
        )
        return output

    if not order_id:
        return finish(insufficient_evidence_output(cid, reason="NO_ORDER_REFERENCE"))

    order = await ask("order-agent", "LOOKUP_ORDER", "get_order", order_id=order_id)
    if order.get("found") is False:
        return finish(
            insufficient_evidence_output(cid, reason="ORDER_NOT_FOUND", evidence_refs=refs)
        )

    items = await ask("order-agent", "LOOKUP_ITEMS", "get_order_items", order_id=order_id)
    payments = await ask("payment-agent", "CHECK_PAYMENTS", "get_payments", order_id=order_id)
    shipment = await ask("shipment-agent", "CHECK_SHIPMENT", "get_shipment", order_id=order_id)
    refunds = await ask("refund-agent", "CHECK_REFUNDS", "get_refunds", order_id=order_id)
    item_rows = _rows(items, "items")
    payment_rows = _rows(payments, "payments")
    refund_rows = _rows(refunds, "refunds")
    message = str(case.get("customer_message", "")).lower()
    paid = round(
        sum(_money(row.get("payment_value", row.get("amount_brl"))) for row in payment_rows), 2
    )
    order_total = round(
        sum(_money(row.get("price")) + _money(row.get("freight_value")) for row in item_rows), 2
    )
    captures = [
        (row.get("authorization_id"), _money(row.get("payment_value", row.get("amount_brl"))))
        for row in payment_rows
    ]
    duplicate_amount = max(
        (amount for authorization, amount in captures
         if authorization and captures.count((authorization, amount)) > 1),
        default=0.0,
    )
    status = str(order.get("order_status", "")).lower()
    shipment_data = shipment if isinstance(shipment, dict) else {}
    delivered = _date(
        shipment_data.get("delivered_at") or order.get("order_delivered_customer_date")
    )
    estimated = _date(
        shipment_data.get("estimated_delivery_date")
        or order.get("order_estimated_delivery_date")
    )
    handed = _date(shipment_data.get("handed_to_carrier_at"))
    limit = max((_date(row.get("shipping_limit_date")) for row in item_rows), default=None)
    delivered_late = bool(delivered and estimated and delivered.date() > estimated.date())
    seller_late = bool(handed and limit and handed > limit)
    customer_claims_late = any(word in message for word in ("late", "delay", "delayed"))

    issue = "unsupported_claim"
    policy_topic = "payments"
    refund_amount = 0.0
    responsible = {"party_type": "unknown", "party_id": None}
    actions = ["CLOSE_CASE"]
    if refund_rows:
        refund_status = str(refund_rows[0].get("status", "")).lower()
        if refund_status == "pending":
            issue, policy_topic = "refund_pending", "refund_sla"
        elif refund_status in {"failed", "failure", "rejected"}:
            issue, policy_topic = "refund_failed", "refund_sla"
    if issue == "unsupported_claim" and status in {"canceled", "cancelled"} and paid > 0:
        issue, policy_topic, refund_amount = "canceled_order_paid", "refund", paid
        responsible = {"party_type": "platform", "party_id": None}
    elif (
        issue == "unsupported_claim"
        and status in {"unavailable", "unavailable_order"}
        and paid > 0
    ):
        issue, policy_topic, refund_amount = "unavailable_order_paid", "refund", paid
        responsible = {"party_type": "platform", "party_id": None}
    elif issue == "unsupported_claim" and duplicate_amount > 0:
        issue, policy_topic, refund_amount = "duplicate_charge", "payments", duplicate_amount
        responsible = {"party_type": "payment_provider", "party_id": None}
    elif issue == "unsupported_claim" and paid > order_total + 0.01:
        issue, policy_topic, refund_amount = (
            "payment_mismatch", "payments", round(paid - order_total, 2)
        )
        responsible = {"party_type": "payment_provider", "party_id": None}
    elif issue == "unsupported_claim" and len(payment_rows) > 1:
        issue, policy_topic = "valid_split_payment", "payments"
    elif issue == "unsupported_claim" and delivered_late:
        issue, policy_topic = (
            ("late_delivery_seller", "late_delivery")
            if seller_late else ("late_delivery_logistics", "late_delivery")
        )
        responsible = {
            "party_type": "seller" if seller_late else "logistics_provider",
            "party_id": item_rows[0].get("seller_id") if seller_late and item_rows else None,
        }
    elif issue == "unsupported_claim" and customer_claims_late:
        issue, policy_topic = "unsupported_claim", "late_delivery"

    policy = await ask("policy-agent", "APPLY_POLICY", "get_policy", topic=policy_topic)
    conflicts: list[dict[str, Any]] = []
    order_delivered = order.get("order_delivered_customer_date")
    shipment_delivered = shipment_data.get("delivered_at")
    if order_delivered and shipment_delivered and order_delivered != shipment_delivered:
        source_policy = await ask(
            "policy-agent", "RESOLVE_SOURCE_CONFLICT", "get_policy", topic="data_sources"
        )
        selected = _policy_value(source_policy, "preferred_source", "delivery_source")
        if selected not in {"order", "shipment"}:
            selected = "shipment"
        conflicts.append({
            "field": "delivered_at",
            "sources": ["order.delivered_at", "shipment.delivered_at"],
            "selected_source": selected,
            "resolution_code": "POLICY_PREFERRED_SOURCE",
        })

    policy_refund = _policy_value(policy, "refund_brl", "recommended_refund_brl")
    if isinstance(policy_refund, (int, float)) and issue in {
        "canceled_order_paid", "unavailable_order_paid", "duplicate_charge", "payment_mismatch",
    }:
        refund_amount = min(refund_amount, _money(policy_refund))
    if refund_amount > 0:
        actions = ["ISSUE_REFUND"]
    elif issue in {"refund_pending", "refund_failed", "payment_mismatch"}:
        actions = ["MANUAL_REVIEW"]
    status_out = (
        "action_required" if actions != ["CLOSE_CASE"]
        else "no_action" if issue in {"unsupported_claim", "valid_split_payment"}
        else "needs_investigation"
    )
    confidence = 0.78 if issue == "unsupported_claim" else 0.9
    if conflicts:
        confidence = min(confidence, 0.72)
    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": cid,
        "assessment": {
            "primary_issue": issue,
            "case_status": status_out,
            "confidence": confidence,
        },
        "affected_entities": {
            "order_ids": [order_id],
            "item_ids": [row["item_id"] for row in item_rows if row.get("item_id")],
            "seller_ids": list(dict.fromkeys(
                row["seller_id"] for row in item_rows if row.get("seller_id")
            )),
            "payment_references": [
                row["payment_reference"] for row in payment_rows if row.get("payment_reference")
            ],
            "shipment_ids": [shipment_data["shipment_id"]]
            if shipment_data.get("shipment_id") else [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": issue.upper(), "rank": 1}],
            "responsible_parties": [responsible],
        },
        "evidence_refs": [],
        "data_conflicts": conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": refund_amount,
            "refund_lines": (
                [{"reason_code": issue.upper(), "amount_brl": refund_amount, "entity_id": order_id}]
                if refund_amount > 0 else []
            ),
        },
        "resolution_actions": actions,
    }
    return finish(output)
