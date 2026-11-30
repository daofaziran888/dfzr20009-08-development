"""出库/回库交接记录领域服务。

交接记录只由陈列申请的签收/回库动作自动追加，不提供手工状态流转；
作品此前展出过的日期和签收人始终按当时的交接记录核对，任何后续状态流转都不改写历史。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class DisplayHandoverService(BaseModuleService):
    MODULE = "display_handover"
    ENTITY = "交接记录"
    OPERATION_TERM = "登记交接"
    ACTION_HOLD = None
    LIST_FIELDS = ["交接编号", "作品名称", "交接类型", "交接日期", "签收人",
                   "柜位编号", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["交接编号", "作品名称", "交接类型", "交接日期"]
    STATUS_ORDER = ["草稿", "已确认"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values):
        return None, ["交接记录由陈列申请的出库签收/回库登记自动生成，不支持手工登记"]

    def domain_snapshot(self):
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["checkouts"] = sum(1 for r in rows if r.get("交接类型") == "出库签收")
        return base
