"""停借养护 / 复展凭据 / 恒湿柜陈列 全流程测试。

场景主线（闽漆螺钿盒）：
- P1 开幕前发现漆面磕碰，停借登记与展馆恒湿柜陈列申请冲突；
- 漆面验伤期间 P1 不得出库签收，同尺寸且通过验件的 P2 可获准入柜；
- 同一格恒湿柜同一时间只能签出一件；
- 停借只能由本轮漆面验件解除，上一轮养护结论无效；
- 展览排期须关联停借/复展凭据后才能实际暂停/恢复原展项；
- 历史展出日期与签收人按当时交接记录核对，不被状态流转改写。
"""
from __future__ import annotations

import json
import pytest
import sqlite3
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.store import store
from app.seed import SEED_ROWS

client = TestClient(app)

P1 = 5   # 闽漆螺钿盒（停借养护中）
P2 = 6   # 闽漆螺钿盒备用件（已确认、已验件）
E1 = 5   # 开幕展项
E0 = 6   # P1 此前展出记录
HOLD_OLD = 1
HOLD_CURRENT = 2
DISP_P1 = 1
DISP_P2 = 2
TODO_P1 = 1
CABINET = "H-07"


@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    db_path = f"{tmpdir}/test_workbench.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", db_path)
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p))
    db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
    db.executemany(
        "INSERT OR IGNORE INTO modules VALUES (?,?)",
        [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
    )
    db.commit()
    db.close()
    store.path = p
    store.active.set(None)
    store.__init__()
    yield


def act(module: str, entry_id: int, action: str):
    resp = client.post(f"/api/{module}/{entry_id}/actions", json={"action": action})
    assert resp.status_code == 200
    return resp.json()


def create(module: str, values: dict):
    resp = client.post(f"/api/{module}", json={"values": values})
    assert resp.status_code == 200
    return resp.json()


# ==================== 1. 初始局面：停借与陈列申请冲突 ====================

def test_seed_p1_on_loan_hold_and_p2_available():
    p1 = store.find("artifact", P1)
    assert p1["status"] == "停借养护中"
    p2 = store.find("artifact", P2)
    assert p2["status"] == "已确认"
    assert p2["artifact_status_verified"] is True
    # P2 与 P1 同湿度、同尺寸
    assert p2["适存湿度"] == p1["适存湿度"]
    assert p2["柜体尺寸"] == p1["柜体尺寸"]

    hold = store.find("loan_hold", HOLD_CURRENT)
    assert hold["active"] is True
    assert hold["artifact_id"] == P1
    old = store.find("loan_hold", HOLD_OLD)
    assert old["active"] is False and old["status"] == "已解除"

    disp_p1 = store.find("display_request", DISP_P1)
    assert disp_p1["status"] == "已受理"
    assert disp_p1["柜位编号"] == CABINET


def test_no_second_active_hold_for_same_artifact():
    """同一件作品不能重复登记生效停借。"""
    result = create("loan_hold", {
        "停借编号": "HOLD-NEW", "作品名称": "闽漆螺钿盒",
        "停借原因": "重复停借", "停借日期": "2026-11-30",
        "artifact_id": P1,
    })
    assert result["ok"] is False
    assert "已存在" in result["message"] or "生效" in result["message"]


def test_p1_checkout_blocked_while_loan_hold_active():
    """漆面仍在验伤：P1 的陈列申请已受理，但出库签收必须被停借拦下。"""
    result = act("display_request", DISP_P1, "出库签收")
    assert result["ok"] is False
    assert "停借养护中" in result["message"]
    # 申请仍停留在已受理，未产生新交接记录
    assert store.find("display_request", DISP_P1)["checkout_status"] == "未签收"
    assert len(store.rows("display_handover")) == 2


def test_p1_resume_blocked_without_current_round_cert():
    """没有本轮漆面验件时，修整后恢复被拒绝。"""
    result = act("artifact", P1, "修整后恢复")
    assert result["ok"] is False
    assert "验件" in result["message"]
    assert store.find("artifact", P1)["status"] == "停借养护中"


def test_old_maintenance_cert_cannot_release_current_hold():
    """上一轮养护结论对本轮停借无效。"""
    old_cert = store.find("inspection", 1)
    assert old_cert["round_no"] != store.find("loan_hold", HOLD_CURRENT)["round_no"]
    result = act("loan_hold", HOLD_CURRENT, "解除停借")
    assert result["ok"] is False
    assert "本轮漆面验件" in result["message"]


# ==================== 2. 展览排期：先凭据后暂停/恢复 ====================

def test_exhibition_suspend_requires_loan_hold_cert():
    """暂停展项必须关联生效停借凭据；E1 已有关联停借时可暂停。"""
    result = act("exhibition", E1, "暂停展项")
    assert result["ok"] is True
    ex = store.find("exhibition", E1)
    assert ex["status"] == "已暂停"
    assert ex["exhibit_state"] == "已暂停"
    assert ex["loan_hold_id"] == HOLD_CURRENT


def test_exhibition_confirm_blocked_while_artifact_held():
    """停借养护中不能新确认展览。"""
    result = act("exhibition", E1, "确认展览")
    assert result["ok"] is False
    assert "停借养护中" in result["message"]


def test_exhibition_resume_blocked_without_resume_cert():
    """缺少复展凭据时恢复展项被拒绝。"""
    act("exhibition", E1, "暂停展项")
    result = act("exhibition", E1, "恢复展项")
    assert result["ok"] is False
    assert "复展凭据" in result["message"]


# ==================== 3. 布展筛选：P2 能否进柜 ====================

def test_curator_filter_lists_p2_as_eligible_and_p1_blocked():
    """布展筛选列表：P2 已确认且无停借，可用于进柜；P1 停借中不可用。"""
    resp = client.get("/api/artifact")
    assert resp.status_code == 200
    rows = {r["id"]: r for r in resp.json()["items"]}
    assert rows[P2]["status"] == "已确认"
    assert rows[P1]["status"] == "停借养护中"
    # 停借模块可按作品反查生效停借
    held = {r["artifact_id"]: r for r in client.get("/api/loan_hold").json()["items"]
            if r["status"] == "停借生效"}
    assert P1 in held and P2 not in held


def test_p2_application_rejected_while_p1_occupies_same_slot():
    """P1 的申请仍占位时，P2 申请同一格恒湿柜受理被拒。"""
    result = act("display_request", DISP_P2, "受理陈列")
    assert result["ok"] is False
    assert CABINET in result["message"]
    assert "占用" in result["message"]


def test_release_slot_then_p2_accepted_and_checked_out():
    """撤销 P1 申请释放柜位后，P2 凭合格养护条件受理并完成签收。"""
    # 先撤 P1，腾出 H-07
    withdrawn = act("display_request", DISP_P1, "撤销申请")
    assert withdrawn["ok"] is True

    accepted = act("display_request", DISP_P2, "受理陈列")
    assert accepted["ok"] is True
    assert accepted["entry"]["status"] == "已受理"

    checkout = act("display_request", DISP_P2, "出库签收")
    assert checkout["ok"] is True
    req = store.find("display_request", DISP_P2)
    assert req["checkout_status"] == "已签收"
    assert req["签收人"]
    # 交接记录自动追加，且历史两条记录原样保留
    handovers = store.rows("display_handover")
    assert len(handovers) == 3
    new_hand = handovers[-1]
    assert new_hand["交接类型"] == "出库签收"
    assert new_hand["artifact_id"] == P2
    assert new_hand["柜位编号"] == CABINET


def test_only_one_item_checked_out_for_the_display():
    """库管最终只能为这次陈列签出一件：P2 已在柜后，任何二次签收都被拒。"""
    act("display_request", DISP_P1, "撤销申请")
    act("display_request", DISP_P2, "受理陈列")
    act("display_request", DISP_P2, "出库签收")

    # P1 停借仍在，直接签收仍被停借拦截
    again_p1 = create("display_request", {
        "申请编号": "DISP-P1-RETRY", "作品名称": "闽漆螺钿盒",
        "展出场馆": "福建非遗中心恒湿展厅", "柜位编号": CABINET,
        "申请日期": "2026-12-01", "artifact_id": P1,
    })
    # 即便登记成功，柜位已被 P2 占用且 P1 在停借，受理/签收均不可行
    if again_p1["ok"]:
        new_id = again_p1["entry"]["id"]
        accept = act("display_request", new_id, "受理陈列")
        assert accept["ok"] is False
        assert "占用" in accept["message"]

    # P2 不能重复出库
    duplicate = act("display_request", DISP_P2, "出库签收")
    assert duplicate["ok"] is False


def test_humidity_mismatch_blocks_acceptance():
    """养护条件不符（湿度不匹配）的入柜申请不能受理。"""
    act("display_request", DISP_P1, "撤销申请")
    bad = create("display_request", {
        "申请编号": "DISP-BAD", "作品名称": "闽漆螺钿盒（备用件P2）",
        "展出场馆": "福建非遗中心恒湿展厅", "柜位编号": "H-09",
        "申请日期": "2026-12-01",
        "适存湿度": "相对湿度30%-35%", "柜体尺寸": "30cm×20cm×15cm",
        "artifact_id": P2,
    })
    result = act("display_request", bad["entry"]["id"], "受理陈列")
    assert result["ok"] is False
    assert "湿度" in result["message"]


# ==================== 4. 本轮漆面验件：解除停借、恢复展项 ====================

def _issue_current_round_cert() -> dict:
    created = create("inspection", {
        "验件编号": "INSP-0002", "作品名称": "闽漆螺钿盒",
        "验件事项": "漆面磕碰修整后复检", "验件日期": "2026-12-02",
        "验件结论": "通过", "验件机构": "福建漆艺保护中心",
        "loan_hold_id": HOLD_CURRENT,
    })
    assert created["ok"] is True, created["message"]
    cert = created["entry"]
    issued = act("inspection", cert["id"], "出具验件")
    assert issued["ok"] is True
    return cert


def test_inspection_must_bind_active_hold_round():
    """验件必须挂接生效停借，且同一轮只能出具一份。"""
    cert = _issue_current_round_cert()
    assert cert["round_no"] == HOLD_CURRENT
    duplicate = create("inspection", {
        "验件编号": "INSP-DUP", "作品名称": "闽漆螺钿盒",
        "验件事项": "重复验件", "验件日期": "2026-12-02",
        "验件结论": "通过", "loan_hold_id": HOLD_CURRENT,
    })
    assert duplicate["ok"] is False
    # 已解除的旧停借不能补开验件
    expired = create("inspection", {
        "验件编号": "INSP-OLD", "作品名称": "闽漆螺钿盒",
        "验件事项": "补旧轮验件", "验件日期": "2026-12-02",
        "验件结论": "通过", "loan_hold_id": HOLD_OLD,
    })
    assert expired["ok"] is False
    assert "已解除" in expired["message"]


def test_full_resume_flow_after_cert_passes():
    """本轮验件通过 → 解除停借 → 作品可复展 → 展项凭复展凭据恢复。"""
    cert = _issue_current_round_cert()

    # 待办在验件出具后自动回写凭据，随后可完成
    todo = store.find("todo", TODO_P1)
    assert todo["inspection_id"] == cert["id"]
    assert act("todo", TODO_P1, "完成待办")["ok"] is True

    # 作品侧办理修整后恢复
    resumed = act("artifact", P1, "修整后恢复")
    assert resumed["ok"] is True
    p1 = store.find("artifact", P1)
    assert p1["status"] == "可复展"
    assert p1["resume_cert_id"] == cert["id"]
    hold = store.find("loan_hold", HOLD_CURRENT)
    assert hold["active"] is False and hold["status"] == "已解除"
    assert hold["inspection_id"] == cert["id"]

    # 展览排期凭复展凭据恢复原展项
    act("exhibition", E1, "暂停展项")
    recovered = act("exhibition", E1, "恢复展项")
    assert recovered["ok"] is True
    ex = store.find("exhibition", E1)
    assert ex["status"] == "已确认"
    assert ex["resume_cert_id"] == cert["id"]
    assert ex["exhibit_state"] == "待布展"


def test_todo_cannot_finish_before_cert():
    """验件通过前，修整验件待办不能闭环。"""
    result = act("todo", TODO_P1, "完成待办")
    assert result["ok"] is False
    assert "漆面验件" in result["message"]


def test_re_hold_after_resume_starts_new_round():
    """恢复后再次停借开启新一轮，旧轮验件不能复用。"""
    _issue_current_round_cert()
    act("artifact", P1, "修整后恢复")
    assert store.find("artifact", P1)["status"] == "可复展"

    again = act("artifact", P1, "暂时停借")
    assert again["ok"] is True
    p1 = store.find("artifact", P1)
    assert p1["status"] == "停借养护中"
    new_hold = next(r for r in store.rows("loan_hold") if r.get("active"))
    assert new_hold["round_no"] == HOLD_CURRENT + 1
    # 没有新一轮验件前恢复仍被拒绝
    blocked = act("artifact", P1, "修整后恢复")
    assert blocked["ok"] is False


# ==================== 5. 历史交接记录不可改写 ====================

def test_historical_handover_remains_authoritative():
    """P1 此前展出日期与签收人仍按当时交接记录核对。"""
    handovers = [r for r in store.rows("display_handover") if r["artifact_id"] == P1]
    checkout = next(r for r in handovers if r["交接类型"] == "出库签收")
    back = next(r for r in handovers if r["交接类型"] == "回库登记")
    assert checkout["交接日期"] == "2024-10-01"
    assert checkout["签收人"] == "陈展馆"
    assert back["交接日期"] == "2024-11-30"
    assert back["签收人"] == "吴库管"

    # 走一遍 P2 签收流程，确认新增记录不影响 P1 历史
    act("display_request", DISP_P1, "撤销申请")
    act("display_request", DISP_P2, "受理陈列")
    act("display_request", DISP_P2, "出库签收")
    checkout_after = next(
        r for r in store.rows("display_handover")
        if r["artifact_id"] == P1 and r["交接类型"] == "出库签收"
    )
    assert checkout_after["签收人"] == "陈展馆"
    assert store.find("exhibition", E0)["参展作品"] == "闽漆螺钿盒"


def test_handover_cannot_be_created_manually():
    """交接记录不允许手工登记。"""
    result = create("display_handover", {
        "交接编号": "HAND-X", "作品名称": "闽漆螺钿盒",
        "交接类型": "出库签收", "交接日期": "2026-12-01",
    })
    assert result["ok"] is False
    assert "自动生成" in result["message"]


def test_withdraw_artifact_blocked_during_hold():
    """停借养护闭环中的作品不能直接撤回绕过验件。"""
    result = act("artifact", P1, "撤回记录")
    assert result["ok"] is False
    assert "停借养护中" in result["message"]
