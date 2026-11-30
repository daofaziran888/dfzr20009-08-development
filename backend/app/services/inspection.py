"""漆面验件领域服务。

漆面验件是解除停借、恢复展项与出库签收的唯一养护凭据：
- 验件必须挂接当前生效中的停借轮次，自动继承轮次号；
- 只有本轮、结论为“通过”且已出具的验件才能解除对应停借；
- 上一轮养护结论（不同 round_no）对当前停借无效。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class InspectionService(BaseModuleService):
    MODULE = "inspection"
    ENTITY = "漆面验件"
    OPERATION_TERM = "出具验件"
    ACTION_HOLD = None
    LIST_FIELDS = ["验件编号", "作品名称", "停借编号", "验件事项", "验件日期", "验件结论",
                   "验件机构", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["验件编号", "作品名称", "验件事项", "验件日期", "验件结论"]
    STATUS_ORDER = ["草稿", "已通过", "未通过", "已归档"]
    ACTION_RULES = {"出具验件": "已通过", "验件不通过": "未通过", "归档验件": "已归档"}
    NEGATIVE_ACTIONS = ["验件不通过"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        hold_id = values.get("loan_hold_id")
        if hold_id is not None:
            hid = int(hold_id) if not isinstance(hold_id, int) else hold_id
            hold = store.find("loan_hold", hid)
            if hold is None:
                return None, [f"停借登记ID {hold_id} 不存在"]
            if not hold.get("active"):
                return None, [
                    f"停借 {hold.get('停借编号', '')} 已解除，该轮养护已闭环，不能再补开验件"
                ]
            values["loan_hold_id"] = hid
            values["artifact_id"] = hold.get("artifact_id")
            values["作品名称"] = hold.get("作品名称", values.get("作品名称", ""))
            values["停借编号"] = hold.get("停借编号", values.get("停借编号", ""))
            values["round_no"] = hold.get("round_no")
            # 同一轮停借只允许一份有效验件，重复出具须先作废旧件
            for existing in store.rows(self.MODULE):
                if existing.get("loan_hold_id") == hid and existing.get("status") in ("已通过", "未通过"):
                    return None, [
                        f"停借 {hold.get('停借编号', '')} 本轮已出具验件 "
                        f"{existing.get('验件编号', '')}，不能重复出具"
                    ]

        entry, missing = super()._create_entry(values)
        if entry:
            entry["artifact_id"] = values.get("artifact_id")
            entry["loan_hold_id"] = values.get("loan_hold_id")
            entry["round_no"] = values.get("round_no")
        return entry, missing

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") in ("已通过", "未通过"):
            return None, f"验件 {entry.get('验件编号', '')} 已出具，结论不可改写"

        entry["status"] = target
        entry["pending"] = target not in ("已通过", "已归档")
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "出具验件":
            entry["验件结论"] = "通过"
            # 回写关联待办，便于待办闭环时核对复展凭据
            for task in store.rows("todo"):
                if task.get("loan_hold_id") == entry.get("loan_hold_id") and not task.get("inspection_id"):
                    task["inspection_id"] = entry_id
        return entry, f"{self.ENTITY}已{action}"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["passed"] = sum(1 for r in rows if r.get("status") == "已通过")
        return base
