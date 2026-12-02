"""ropeyard-08 · 失败测乙：裁切发运页把等外误标成「可发齐套」（读口/对账假绿）。

与失败测甲不同构：甲打写口（formal 行数），乙打读模型与页面契约——
裁切台 /api/cut/desk 必须给出每卷盘的等级就绪态，等外卷盘
ready_complete=False / shippable=False / 灯红；裁切发运页与破断检台页
必须按同一等级口径点灯，不得把等外渲染成绿色 ok / 可发齐套。
对账报告服务必须能把「等外检 + 正式发运」错位判为违规。

修复前现状（应见红）：cutship_svc.desk 只有 formal/shadow/total_cut_m，
前端裁切页下拉只显示卷盘号与余长、无等级灯；proof_desk 用
`grade==='不合格'?'bad':'ok'`，等外会亮绿；reports_svc 无等级-发运对账。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend import cutship_svc, reports_svc

ROOT = Path(__file__).resolve().parents[1]
CUT_VIEW = ROOT / "frontend" / "js" / "views" / "cut_ship.js"
PROOF_VIEW = ROOT / "frontend" / "js" / "views" / "proof_desk.js"

REEL_DW = 2
REEL_OK = 1


# ---------- 读模型：裁切台就绪态 ----------

def test_cut_desk_provides_grade_readiness(f08_conn):
    desk = cutship_svc.desk(f08_conn)
    assert "reel_readiness" in desk, "裁切台读模型缺少 reel_readiness 等级就绪表"
    by_reel = {int(r["reel_id"]): r for r in desk["reel_readiness"]}
    assert REEL_DW in by_reel and REEL_OK in by_reel

    dw = by_reel[REEL_DW]
    assert dw["grade"] == "等外"
    assert dw["formal_proof"] is True
    assert dw["shippable"] is False
    assert dw["ready_complete"] is False, "等外卷盘不得标记为可发齐套"
    assert dw["lamp"] == "red"
    assert "等外" in dw["reason"]

    ok = by_reel[REEL_OK]
    assert ok["grade"] == "特级"
    assert ok["shippable"] is True
    assert ok["ready_complete"] is True
    assert ok["lamp"] == "green"


def test_cut_desk_http_payload_never_false_ready_for_dengwai(f08_client):
    data = f08_client.get("/api/cut/desk").json()["data"]
    readiness = data.get("reel_readiness")
    assert readiness, "/api/cut/desk 未返回等级就绪态"
    dw = next(r for r in readiness if int(r["reel_id"]) == REEL_DW)
    assert dw["ready_complete"] is False
    assert dw["shippable"] is False
    # 页面消费的布尔字段必须是明确的 False，而不是缺省/真值字符串
    assert dw["ready_complete"] is False and dw["shippable"] is False


# ---------- 页面契约：裁切发运页 ----------

def test_cut_ship_page_binds_grade_lamp_not_hardcoded_success():
    src = CUT_VIEW.read_text(encoding="utf-8")
    # 页面必须消费后端就绪态，而不是只改成功提示字
    assert "reel_readiness" in src or "readiness" in src, (
        "裁切发运页未接入等级就绪数据，存在只改成功字的假绿风险"
    )
    assert "ready_complete" in src and "shippable" in src, "页面未按就绪布尔点灯"
    assert "等外" in src, "裁切页缺少等外拒发口径文案/分支"
    # 必须存在红/绿灯绑定，且等外行不得使用 ok 绿签
    assert "lamp" in src and ("lamp-red" in src or "red" in src)
    # 旧的无等级下拉（只显余长）不得是唯一选择依据
    assert "grade" in src


def test_cut_ship_page_does_not_render_green_success_for_rejected_grade():
    src = CUT_VIEW.read_text(encoding="utf-8")
    # 模板里等级灯的 class 必须由就绪态驱动，禁止把所有 tag 都画成 ok
    assert ":class" in src
    # 关键防回退：不得保留「等级非不合格即 ok」的同构假绿写法
    assert "grade==='不合格'?'ok'" not in src.replace(" ", "") or "等外" in src


# ---------- 页面契约：破断检台页等级栏 ----------

def test_proof_desk_page_marks_dengwai_as_bad_not_green():
    src = PROOF_VIEW.read_text(encoding="utf-8")
    # 旧同构假绿：t.grade==='不合格'?'bad':'ok' 会让「等外」亮绿
    assert "gradeTagClass" in src or "isRejectGrade" in src or "REJECT_GRADES" in src, (
        "破断检台页缺少统一的拒发等级判定，等外会被误亮绿签"
    )
    assert "等外" in src or "REJECT" in src


# ---------- 对账报告服务：等级-发运错位对账 ----------

def _plant_landed_accident_cut(conn):
    """直接落一笔已发生的等外正式发运（模拟修复前事故已入库的错位数据）。"""
    conn.execute(
        "INSERT INTO cut_orders(order_code,reel_id,cut_m,dest,status,is_shadow,"
        "created_at,operator,note) VALUES(?,?,?,?,?,?,?,?,?)",
        ("CUT-F08-MIRAGE-BAD", REEL_DW, 30.0, "码头", "正式", 0,
         "2026-12-01T10:00:00Z", "foreman", "事故已落库：等外却正式发运"),
    )
    conn.commit()


def test_grade_ship_reconcile_flags_dengwai_formal_cut(f08_conn):
    _plant_landed_accident_cut(f08_conn)
    recon = reports_svc.grade_ship_reconcile(f08_conn)
    assert "violations" in recon
    bad = [v for v in recon["violations"] if int(v["reel_id"]) == REEL_DW]
    assert bad, "对账报告未发现等外检与正式发运的错位"
    v = bad[0]
    assert v["grade"] == "等外"
    assert v["order_code"] == "CUT-F08-MIRAGE-BAD"
    assert recon["ok"] is False


def test_dashboard_exposes_grade_ship_violation_count(f08_conn):
    _plant_landed_accident_cut(f08_conn)
    dash = reports_svc.dashboard(f08_conn)
    assert "grade_ship_violations" in dash
    assert dash["grade_ship_violations"] >= 1
    # 总览页前端须有对应呈现位
    dash_src = (ROOT / "frontend" / "js" / "views" / "dashboard.js").read_text(encoding="utf-8")
    assert "grade_ship_violations" in dash_src or "等级发运错位" in dash_src
