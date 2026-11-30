"""作品收录领域服务。

收录作品时校验所用技艺须在技艺库已确认，确认后可用于展览。
新增停借养护状态流转：
- 暂时停借：为作品登记一条生效中的停借（loan_hold），作品转入「停借养护中」，
  停借期间不得出库做新的陈列签收，关联展项须由展览排期凭停借凭据暂停；
- 修整后恢复：须凭本轮漆面验件（inspection）解除停借后才能办理，
  作品转入「可复展」并生成复展凭据交展览排期确认；上一轮养护结论无效。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.services.loan_hold import active_hold_for, current_round_cert
from app.store import store


class ArtifactService(BaseModuleService):
    MODULE = "artifact"
    ENTITY = "作品"
    OPERATION_TERM = "收录作品"
    ACTION_HOLD = None
    LIST_FIELDS = ["作品名称", "创作年份", "所用技法", "收藏地点", "登记编号", "负责人",
                   "生效版本", "备注说明", "适存湿度", "柜体尺寸"]
    REQUIRED_FIELDS = ["作品名称", "创作年份", "所用技法"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "停借养护中", "可复展", "已撤回"]
    ACTION_RULES = {
        "收录作品": "已确认",
        "提交确认": "待确认",
        "暂时停借": "停借养护中",
        "修整后恢复": "可复展",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 校验所用技艺是否存在于技艺库中且已确认
        technique_id = values.get("technique_id")
        if technique_id is not None:
            tid = int(technique_id) if not isinstance(technique_id, int) else technique_id
            technique = store.find("technique", tid)
            if technique is None:
                return None, [f"所用技艺ID {technique_id} 在技艺库中不存在"]
            if technique.get("status") != "已确认":
                return None, [f"所用技艺 {technique.get('工序名称', '')} 尚未确认，作品须基于已确认技艺收录"]
            # 自动填充所用技法字段
            values["所用技法"] = technique.get("工序名称", values.get("所用技法", ""))

        entry, missing = super()._create_entry(values)
        if entry:
            entry["artifact_status_verified"] = False
        return entry, missing

    # ------------------------------------------------------------------
    def _next_hold_serial(self) -> int:
        return max((int(r.get("id", 0)) for r in store.rows("loan_hold")), default=0) + 1

    def _register_loan_hold(self, entry: dict[str, Any], reason: str | None) -> tuple[dict[str, Any], str]:
        """登记停借并把作品置为停借养护中，返回 (停借记录, 提示语)。"""
        artifact_id = entry["id"]
        existing = active_hold_for(artifact_id)
        if existing is not None:
            return existing, (
                f"作品已存在生效停借 {existing.get('停借编号', '')}，"
                "须先由本轮漆面验件解除"
            )
        serial = self._next_hold_serial()
        hold_rows = store.rows("loan_hold")
        round_no = max(
            (int(r.get("round_no", 0)) for r in hold_rows if r.get("artifact_id") == artifact_id),
            default=0,
        ) + 1
        hold = {
            "id": serial,
            "status": "停借生效", "pending": True, "abnormal": False,
            "停借编号": f"HOLD-{serial:04d}",
            "作品名称": entry.get("作品名称", ""),
            "停借原因": reason or "漆面养护，暂停外借",
            "停借日期": str(date.today()),
            "养护方式": "漆面修整与恒湿静养",
            "登记编号": f"LH-{serial:04d}",
            "负责人": entry.get("负责人", ""),
            "生效版本": "v1.0",
            "备注说明": "由作品收录模块「暂时停借」入口登记，须以本轮漆面验件解除",
            "artifact_id": artifact_id,
            "round_no": round_no,
            "active": True,
            "inspection_id": None,
            "released_date": None,
        }
        hold_rows.append(hold)
        entry["status"] = "停借养护中"
        entry["pending"] = True
        return hold, (
            f"已登记停借 {hold['停借编号']}（第{round_no}轮），作品暂停外借；"
            "复展须以本轮漆面验件解除停借，复展凭据将交展览排期确认"
        )

    def _resume_after_repair(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        hold = active_hold_for(entry["id"])
        if hold is None:
            if entry.get("status") == "可复展":
                return entry, "作品已处于可复展状态，无需重复恢复"
            return None, "作品当前没有生效中的停借登记，不能办理修整后恢复"
        cert = current_round_cert(hold)
        if cert is None:
            linked = next(
                (r for r in store.rows("inspection") if r.get("loan_hold_id") == hold["id"]),
                None,
            )
            if linked is not None and linked.get("round_no") != hold.get("round_no"):
                return None, "上一次养护结论无效，须以本次漆面验件证明解除停借后再恢复"
            return None, "漆面仍在验伤，缺少本轮验件证明，不能解除停借或恢复"
        # 凭本轮验件解除停借
        hold["active"] = False
        hold["status"] = "已解除"
        hold["pending"] = False
        hold["inspection_id"] = cert["id"]
        hold["released_date"] = str(date.today())
        entry["status"] = "可复展"
        entry["pending"] = True
        entry["resume_cert_id"] = cert["id"]
        entry["resume_hold_id"] = hold["id"]
        return entry, (
            f"停借 {hold.get('停借编号', '')} 已由本轮验件 {cert.get('验件编号', '')} 解除，"
            "作品转为可复展，复展凭据已交展览排期确认"
        )

    # ------------------------------------------------------------------
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "暂时停借":
            with store.edit("loan_hold"):
                entry = store.find(self.MODULE, entry_id)
                if entry is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                if entry.get("status") not in ("已确认", "可复展"):
                    return None, (
                        f"作品当前状态为 {entry.get('status', '')}，"
                        "只有已确认或可复展的作品能办理暂时停借"
                    )
                hold, message = self._register_loan_hold(entry, None)
                if entry.get("status") != "停借养护中":
                    return None, message
            return entry, message

        if action == "修整后恢复":
            with store.edit("loan_hold"):
                entry = store.find(self.MODULE, entry_id)
                if entry is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                resumed, message = self._resume_after_repair(entry)
                if resumed is None:
                    return None, message
            return resumed, message

        with store.edit(self.MODULE):
            result = self._run_action(entry_id, action)
            if result[0] is None:
                return result
            entry = result[0]
            # 停借养护闭环中的作品不允许直接撤回，避免绕过验件凭据
            if action == "撤回记录":
                if active_hold_for(entry_id) is not None:
                    return None, "作品处于停借养护中，须先凭本轮漆面验件解除停借后再撤回"
            # 收录作品(确认)时标记作品状态已验证
            if action == "收录作品":
                entry["artifact_status_verified"] = True
        # 撤回作品时联动撤回关联展览和发布
        if action == "撤回记录":
            with store.edit("exhibition"):
                exhibitions = store.cross_ref("exhibition", "artifact_id", entry_id)
                for ex in exhibitions:
                    if ex.get("status") == "已确认":
                        ex["status"] = "已撤回"
                        ex["pending"] = False
                        ex["abnormal"] = True
            with store.edit("publish"):
                publish_records = store.cross_ref("publish", "artifact_id", entry_id)
                for pb in publish_records:
                    if pb.get("status") == "已确认":
                        pb["status"] = "已撤回"
                        pb["pending"] = False
                        pb["abnormal"] = True
        return result

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["verified"] = sum(1 for r in rows if r.get("artifact_status_verified"))
        base["on_loan_hold"] = sum(1 for r in rows if r.get("status") == "停借养护中")
        base["resumable"] = sum(1 for r in rows if r.get("status") == "可复展")
        return base
