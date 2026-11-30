"""待办领域服务：把修整验件等事项派发给承办人，完成时回写关联凭据。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class TodoService(BaseModuleService):
    MODULE = "todo"
    ENTITY = "待办"
    OPERATION_TERM = "完成待办"
    ACTION_HOLD = None
    LIST_FIELDS = ["待办标题", "承办人", "交办日期", "截止日期", "优先级", "停借编号",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["待办标题", "承办人", "交办日期"]
    STATUS_ORDER = ["草稿", "待处理", "已完成", "已关闭"]
    ACTION_RULES = {"派发待办": "待处理", "完成待办": "已完成", "关闭待办": "已关闭"}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        artifact_id = values.get("artifact_id")
        if artifact_id is not None:
            aid = int(artifact_id) if not isinstance(artifact_id, int) else artifact_id
            artifact = store.find("artifact", aid)
            if artifact is None:
                return None, [f"作品ID {artifact_id} 不存在"]
            values.setdefault("待办标题", f"{artifact.get('作品名称', '')}修整验件待办")
        entry, missing = super()._create_entry(values)
        if entry:
            entry["artifact_id"] = int(artifact_id) if artifact_id is not None else None
            entry["loan_hold_id"] = values.get("loan_hold_id")
            entry["inspection_id"] = None
            if entry["loan_hold_id"] is not None:
                hold = store.find("loan_hold", int(entry["loan_hold_id"]))
                if hold is not None:
                    entry["停借编号"] = hold.get("停借编号", "")
        return entry, missing

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "完成待办":
            if entry.get("status") == "已完成":
                return None, "该待办已完成"
            # 修整验件类待办须挂上本次漆面验件凭据才能闭环
            if entry.get("loan_hold_id") and not entry.get("inspection_id"):
                cert = next(
                    (r for r in store.rows("inspection")
                     if r.get("loan_hold_id") == entry["loan_hold_id"]
                     and r.get("status") == "已通过"),
                    None,
                )
                if cert is None:
                    return None, "关联停借尚未取得本轮通过的漆面验件，待办不能完成"
                entry["inspection_id"] = cert["id"]
            entry["status"] = target
            entry["pending"] = False
            return entry, f"待办已完成，关联验件凭据 {entry.get('inspection_id') or '—'}"

        entry["status"] = target
        entry["pending"] = target not in ("已完成", "已关闭")
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["open_tasks"] = sum(1 for r in rows if r.get("status") == "待处理")
        return base
