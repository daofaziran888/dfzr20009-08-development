"""停借养护登记领域服务。

规则：
- 同一件作品同一时间只允许一条生效中的停借登记；
- 停借只能由本轮漆面验件（inspection）证明解除，上一轮养护结论对本轮无效；
- 停借生效期间作品不得出库做新的陈列签收，展览排期须凭停借/复展凭据流转。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def active_hold_for(artifact_id: int) -> dict[str, Any] | None:
    """返回作品当前生效中的停借登记，没有则 None。"""
    for hold in store.rows("loan_hold"):
        if hold.get("artifact_id") == artifact_id and hold.get("active"):
            return hold
    return None


def current_round_cert(hold: dict[str, Any]) -> dict[str, Any] | None:
    """返回能解除该停借的本轮漆面验件凭据。

    仅当验件与停借属于同一轮（round_no）、验件结论通过且已确认时才有效；
    上一轮的养护/验件结论一律无效。
    """
    for insp in store.rows("inspection"):
        if insp.get("loan_hold_id") != hold.get("id"):
            continue
        if insp.get("round_no") != hold.get("round_no"):
            continue
        if insp.get("status") == "已通过" and insp.get("验件结论") == "通过":
            return insp
    return None


def has_checked_out_request(artifact_id: int) -> dict[str, Any] | None:
    """作品是否已有处于已签收（在展/未回库）状态的陈列申请。"""
    for req in store.rows("display_request"):
        if req.get("artifact_id") == artifact_id and req.get("checkout_status") == "已签收":
            return req
    return None


class LoanHoldService(BaseModuleService):
    MODULE = "loan_hold"
    ENTITY = "停借登记"
    OPERATION_TERM = "登记停借"
    ACTION_HOLD = None
    LIST_FIELDS = ["停借编号", "作品名称", "停借原因", "停借日期", "养护方式",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["停借编号", "作品名称", "停借原因", "停借日期"]
    STATUS_ORDER = ["草稿", "停借生效", "已解除"]
    ACTION_RULES = {"登记停借": "停借生效", "解除停借": "已解除"}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        artifact_id = values.get("artifact_id")
        if artifact_id is not None:
            aid = int(artifact_id) if not isinstance(artifact_id, int) else artifact_id
            artifact = store.find("artifact", aid)
            if artifact is None:
                return None, [f"作品ID {artifact_id} 不存在"]
            values["作品名称"] = artifact.get("作品名称", values.get("作品名称", ""))
            if active_hold_for(aid) is not None:
                return None, [f"作品 {artifact.get('作品名称', '')} 已有生效中的停借登记，不能重复停借"]
        entry, missing = super()._create_entry(values)
        if entry:
            entry["artifact_id"] = int(artifact_id) if artifact_id is not None else None
            entry["active"] = False
            entry["inspection_id"] = None
            entry["released_date"] = None
            entry["round_no"] = self._next_round(entry["artifact_id"])
        return entry, missing

    def _next_round(self, artifact_id: int | None) -> int:
        if artifact_id is None:
            return 1
        rounds = [int(r.get("round_no", 0)) for r in store.rows(self.MODULE)
                  if r.get("artifact_id") == artifact_id]
        return max(rounds, default=0) + 1

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "登记停借":
            conflict = active_hold_for(entry["artifact_id"])
            if conflict is not None and conflict["id"] != entry_id:
                return None, (
                    f"作品 {entry.get('作品名称', '')} 已存在生效停借 {conflict.get('停借编号', '')}，"
                    "须先由本轮漆面验件解除后再登记"
                )
            entry["active"] = True
            entry["status"] = target
            entry["pending"] = True
            return entry, f"{self.ENTITY}已{action}，作品暂停外借"

        if action == "解除停借":
            if not entry.get("active"):
                return None, "该停借登记已解除，无需重复办理"
            cert = current_round_cert(entry)
            if cert is None:
                linked = next(
                    (r for r in store.rows("inspection")
                     if r.get("loan_hold_id") == entry_id),
                    None,
                )
                if linked is not None and linked.get("round_no") != entry.get("round_no"):
                    return None, "上一次养护结论无效，须以本次漆面验件证明解除停借"
                return None, "缺少本轮漆面验件证明，无法解除停借"
            entry["active"] = False
            entry["status"] = target
            entry["pending"] = False
            entry["inspection_id"] = cert["id"]
            entry["released_date"] = str(date.today())
            return entry, (
                f"停借已由本轮验件 {cert.get('验件编号', '')} 解除，"
                "复展凭据已生成并交由展览排期确认"
            )

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["active_holds"] = sum(1 for r in rows if r.get("active"))
        base["released"] = sum(1 for r in rows if r.get("status") == "已解除")
        return base
