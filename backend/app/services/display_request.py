"""恒湿展柜陈列申请领域服务。

- 受理前核验作品养护条件：柜内湿度与柜体尺寸须与作品适存条件一致；
- 同一格恒湿柜同一时间只允许一件在展（已受理未回库即占位，已签收即在柜）；
- 作品处于生效停借或漆面验伤未完成时，受理可以保留，但禁止出库签收；
- 每次出库/回库都向 display_handover 追加不可改写的交接记录，
  历史展出日期与签收人始终按当时记录核对。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.services.loan_hold import active_hold_for, has_checked_out_request
from app.store import store


class DisplayRequestService(BaseModuleService):
    MODULE = "display_request"
    ENTITY = "陈列申请"
    OPERATION_TERM = "受理陈列"
    ACTION_HOLD = None
    LIST_FIELDS = ["申请编号", "作品名称", "展出场馆", "柜位编号", "申请日期",
                   "适存湿度", "柜体尺寸", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["申请编号", "作品名称", "展出场馆", "柜位编号", "申请日期"]
    STATUS_ORDER = ["草稿", "待确认", "已受理", "已签收", "已回库", "已撤回"]
    ACTION_RULES = {
        "受理陈列": "已受理",
        "出库签收": "已签收",
        "回库登记": "已回库",
        "撤销申请": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤销申请"]
    # 仍占用柜位、需要参与冲突判断的状态
    SLOT_OCCUPYING = ("已受理", "已签收")

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        artifact_id = values.get("artifact_id")
        if artifact_id is not None:
            aid = int(artifact_id) if not isinstance(artifact_id, int) else artifact_id
            artifact = store.find("artifact", aid)
            if artifact is None:
                return None, [f"作品ID {artifact_id} 不存在"]
            if artifact.get("status") == "已撤回":
                return None, [f"作品 {artifact.get('作品名称', '')} 已撤回，不能申请陈列"]
            values["作品名称"] = artifact.get("作品名称", values.get("作品名称", ""))
            values.setdefault("适存湿度", artifact.get("适存湿度", ""))
            values.setdefault("柜体尺寸", artifact.get("柜体尺寸", ""))
        entry, missing = super()._create_entry(values)
        if entry:
            entry["artifact_id"] = int(artifact_id) if artifact_id is not None else None
            hold = active_hold_for(entry["artifact_id"]) if artifact_id is not None else None
            entry["loan_hold_id"] = hold["id"] if hold else None
            entry["checkout_status"] = "未签收"
            entry["checkout_date"] = None
            entry["签收人"] = values.get("签收人")
        return entry, missing

    # ------------------------------------------------------------------
    def _slot_occupant(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        slot = entry.get("柜位编号")
        for other in store.rows(self.MODULE):
            if other["id"] == entry["id"] or other.get("柜位编号") != slot:
                continue
            if other.get("status") in self.SLOT_OCCUPYING and other.get("checkout_status") != "已回库":
                return other
        return None

    def _append_handover(self, entry: dict[str, Any], kind: str, receiver: str) -> None:
        rows = store.rows("display_handover")
        new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        prefix = "HAND"
        rows.append({
            "id": new_id,
            "status": "已确认", "pending": False, "abnormal": False,
            "交接编号": f"{prefix}-{new_id:04d}",
            "作品名称": entry.get("作品名称", ""),
            "交接类型": kind,
            "交接日期": str(date.today()),
            "签收人": receiver,
            "柜位编号": entry.get("柜位编号", ""),
            "登记编号": f"HAND-{new_id:04d}",
            "负责人": entry.get("负责人", ""),
            "生效版本": "v1.0",
            "备注说明": f"由陈列申请 {entry.get('申请编号', '')} 自动生成的{kind}记录，历史交接不可改写",
            "artifact_id": entry.get("artifact_id"),
            "display_request_id": entry["id"],
        })

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "撤销申请":
            if entry.get("status") in ("已签收", "已回库"):
                return None, "已出库陈列的申请不能撤销，须先办理回库登记"
            entry["status"] = target
            entry["pending"] = False
            entry["abnormal"] = True
            entry["checkout_status"] = "已撤销"
            return entry, f"陈列申请 {entry.get('申请编号', '')} 已撤销，柜位 {entry.get('柜位编号', '')} 释放"

        if action == "受理陈列":
            if entry.get("status") not in ("草稿", "待确认"):
                return None, f"申请当前状态为 {entry.get('status', '')}，不能重复受理"
            artifact = store.find("artifact", entry.get("artifact_id")) if entry.get("artifact_id") else None
            if artifact is None:
                return None, "关联作品已不存在，无法受理"
            # 养护条件核验：湿度与尺寸都须与作品登记条件一致
            if artifact.get("适存湿度") and entry.get("适存湿度") != artifact.get("适存湿度"):
                return None, (
                    f"柜内湿度 {entry.get('适存湿度', '')} 与作品适存湿度 "
                    f"{artifact.get('适存湿度', '')} 不符，不能受理入柜"
                )
            if artifact.get("柜体尺寸") and entry.get("柜体尺寸") != artifact.get("柜体尺寸"):
                return None, (
                    f"柜体尺寸 {entry.get('柜体尺寸', '')} 与作品尺寸 "
                    f"{artifact.get('柜体尺寸', '')} 不符，不能受理入柜"
                )
            occupant = self._slot_occupant(entry)
            if occupant is not None:
                return None, (
                    f"恒湿柜 {entry.get('柜位编号', '')} 已被 {occupant.get('作品名称', '')} 的申请 "
                    f"{occupant.get('申请编号', '')} 占用，须先撤销或回库后才能受理新申请"
                )
            entry["status"] = target
            entry["pending"] = True
            entry["abnormal"] = False
            return entry, (
                f"陈列申请已受理，{entry.get('作品名称', '')} 的柜位 {entry.get('柜位编号', '')} "
                "养护条件核验通过；出库签收前仍须确认无停借冲突"
            )

        if action == "出库签收":
            if entry.get("status") != "已受理":
                return None, f"申请当前状态为 {entry.get('status', '')}，须先受理陈列"
            artifact = store.find("artifact", entry.get("artifact_id")) if entry.get("artifact_id") else None
            if artifact is None:
                return None, "关联作品已不存在，无法签收"
            # 漆面验伤/停借期间，原作品不得从库房交给展馆做新的陈列签收
            hold = active_hold_for(artifact["id"])
            if hold is not None:
                return None, (
                    f"作品 {artifact.get('作品名称', '')} 处于停借养护中（{hold.get('停借编号', '')}），"
                    "漆面验件未解除停借前不得出库签收"
                )
            if artifact.get("status") != "已确认" or not artifact.get("artifact_status_verified"):
                return None, (
                    f"作品 {artifact.get('作品名称', '')} 未完成收录验件，"
                    "不能作为获准藏品出库陈列"
                )
            occupant = self._slot_occupant(entry)
            if occupant is not None:
                return None, (
                    f"恒湿柜 {entry.get('柜位编号', '')} 已被 {occupant.get('作品名称', '')} 占用，"
                    "本次陈列只能签出一件"
                )
            other_checkout = has_checked_out_request(artifact["id"])
            if other_checkout is not None:
                return None, (
                    f"作品已凭申请 {other_checkout.get('申请编号', '')} 签收在展，"
                    "不能重复出库"
                )
            receiver = entry.get("签收人") or entry.get("负责人") or "库管员"
            entry["status"] = target
            entry["pending"] = False
            entry["abnormal"] = False
            entry["checkout_status"] = "已签收"
            entry["checkout_date"] = str(date.today())
            entry["签收人"] = receiver
            self._append_handover(entry, "出库签收", receiver)
            return entry, (
                f"{entry.get('作品名称', '')} 已由 {receiver} 签收入柜 "
                f"{entry.get('柜位编号', '')}，交接记录已留痕"
            )

        if action == "回库登记":
            if entry.get("status") != "已签收":
                return None, "只有已签收在柜的申请才能办理回库登记"
            receiver = entry.get("签收人") or entry.get("负责人") or "库管员"
            entry["status"] = target
            entry["pending"] = False
            entry["checkout_status"] = "已回库"
            self._append_handover(entry, "回库登记", receiver)
            return entry, f"{entry.get('作品名称', '')} 已回库，柜位 {entry.get('柜位编号', '')} 释放"

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["checked_out"] = sum(1 for r in rows if r.get("checkout_status") == "已签收")
        base["slot_requests"] = sum(1 for r in rows if r.get("柜位编号"))
        return base
