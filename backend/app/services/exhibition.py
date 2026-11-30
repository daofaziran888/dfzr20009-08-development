"""展览排期领域服务。

确认展览前校验参展作品状态为已确认且作品已验证；
停借养护状态流转与本模块联动：
- 暂停展项：须关联作品当前生效中的停借凭据（loan_hold）后才能实际暂停原展项；
- 恢复展项：须关联本轮漆面验件形成的复展凭据（inspection/作品可复展）后才能恢复；
- 作品处于停借养护中时，展览不能新确认或签收，只能暂停或改用获准的备用藏品。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.loan_hold import active_hold_for, current_round_cert
from app.store import store


class ExhibitionService(BaseModuleService):
    MODULE = "exhibition"
    ENTITY = "展项"
    OPERATION_TERM = "确认展览"
    ACTION_HOLD = None
    LIST_FIELDS = ["展览名称", "展期起止", "参展作品", "展出场馆", "登记编号", "负责人",
                   "生效版本", "备注说明", "柜位编号"]
    REQUIRED_FIELDS = ["展览名称", "展期起止", "参展作品"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已暂停", "已撤回"]
    ACTION_RULES = {
        "确认展览": "已确认",
        "提交确认": "待确认",
        "暂停展项": "已暂停",
        "恢复展项": "已确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 校验参展作品是否存在
        artifact_id = values.get("artifact_id")
        if artifact_id is not None:
            aid = int(artifact_id) if not isinstance(artifact_id, int) else artifact_id
            artifact = store.find("artifact", aid)
            if artifact is None:
                return None, [f"参展作品ID {artifact_id} 不存在"]
            # 自动填充参展作品字段
            values["参展作品"] = artifact.get("作品名称", values.get("参展作品", ""))

        entry, missing = super()._create_entry(values)
        if entry:
            entry["exhibit_state"] = "待布展"
            entry["loan_hold_id"] = None
            entry["resume_cert_id"] = None
        return entry, missing

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        artifact_id = entry.get("artifact_id")
        artifact = store.find("artifact", artifact_id) if artifact_id else None

        # 暂停展项：必须先关联生效中的停借凭据，再实际暂停原展项
        if action == "暂停展项":
            if artifact is None:
                return None, "参展作品已不存在，无法暂停展项"
            hold = active_hold_for(artifact["id"])
            if hold is None:
                return None, "缺少生效中的停借凭据，不能暂停展项；须先在作品收录办理暂时停借"
            entry["status"] = target
            entry["pending"] = True
            entry["abnormal"] = False
            entry["exhibit_state"] = "已暂停"
            entry["loan_hold_id"] = hold["id"]
            return entry, (
                f"展项已关联停借 {hold.get('停借编号', '')} 并暂停；"
                "恢复须待本轮漆面验件形成复展凭据"
            )

        # 恢复展项：必须凭本轮验件（复展凭据），上一轮养护结论无效
        if action == "恢复展项":
            if artifact is None:
                return None, "参展作品已不存在，无法恢复展项"
            hold = active_hold_for(artifact["id"])
            if hold is not None and current_round_cert(hold) is None:
                return None, "停借尚未由本轮漆面验件解除，缺少复展凭据，不能恢复展项"
            # 优先使用作品恢复时挂接的复展凭据
            cert = None
            if artifact.get("resume_cert_id"):
                cert = store.find("inspection", artifact["resume_cert_id"])
            # 兜底：展项关联的停借轮次下，须有本轮通过的验件
            if cert is None and entry.get("loan_hold_id"):
                linked_hold = store.find("loan_hold", entry["loan_hold_id"])
                if linked_hold is not None:
                    cert = next(
                        (r for r in store.rows("inspection")
                         if r.get("loan_hold_id") == linked_hold["id"]
                         and r.get("round_no") == linked_hold.get("round_no")
                         and r.get("status") == "已通过"),
                        None,
                    )
            if cert is None:
                return None, "缺少本轮漆面验件复展凭据，不能恢复展项"
            entry["status"] = target
            entry["pending"] = False
            entry["abnormal"] = False
            entry["exhibit_state"] = "待布展"
            entry["resume_cert_id"] = cert["id"]
            return entry, (
                f"展项已凭复展凭据 {cert.get('验件编号', '')} 恢复，"
                "可继续确认陈列；本次陈列最终只能签出一件"
            )

        # 确认展览之前校验参展作品状态
        if action == "确认展览":
            if artifact_id:
                if artifact is None:
                    return None, f"参展作品ID {artifact_id} 已不存在"
                if artifact.get("status") == "停借养护中":
                    return None, (
                        f"参展作品 {artifact.get('作品名称', '')} 处于停借养护中，"
                        "须先凭本轮漆面验件恢复或改用已获准的备用藏品"
                    )
                if artifact.get("status") != "已确认":
                    return None, f"参展作品 {artifact.get('作品名称', '')} 状态为 {artifact.get('status', '')}，须先确认作品"
                if not artifact.get("artifact_status_verified"):
                    return None, f"参展作品 {artifact.get('作品名称', '')} 作品状态未验证，须先收录作品"
            entry["exhibition_status_verified"] = True
            if entry.get("exhibit_state") in (None, "已暂停"):
                entry["exhibit_state"] = "待布展"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["with_artifact"] = sum(1 for r in rows if r.get("artifact_id"))
        base["suspended"] = sum(1 for r in rows if r.get("status") == "已暂停")
        return base
