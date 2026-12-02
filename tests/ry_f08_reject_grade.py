"""ropeyard-08 · 失败测甲：等外检仍抬升 formal 发运行数（写口假绿）。

事故夹具「等外检却正式发运」：REEL-2401-B（reel_id=2，机次 RUN-2401 已结批）
已有一笔 grade=等外 的正式破断检 PRF-F08-DENGWAI。

本文件钉死甲路径落库裁定：
  把「等外拒发闸」与「正式发运插入」捆在同一数据库事务；
  等外则 cut_orders 正式区零新增、卷盘余长/等级栏不动、审计留拒发痕。

修复前现状（应见红）：backend.rules.assert_proof_grade_ok 只拦字面量「不合格」，
「等外」被当作可发；cutship_svc.create_formal 直接插入 formal 单并扣余长。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import HTTPException

from backend import cutship_svc, rules
from backend.rules import RuleError
from ry_f08_common import (
    REJECT_ACTION,
    audit_actions,
    formal_cut_count,
    reel_grade,
    reel_residual,
)

REEL_DW = 2
ORDER_DW = "CUT-F08-DW-01"
CUT_M = 50.0


def test_fixture_armed_dengwai_formal_proof(f08_conn):
    """夹具自身必须先成立：等外正式检在库、正式发运基线只有种子首单。"""
    row = f08_conn.execute(
        "SELECT grade, is_shadow, status FROM proof_tests WHERE test_code=?",
        ("PRF-F08-DENGWAI",),
    ).fetchone()
    assert row is not None, "事故夹具未植入等外正式检"
    assert row["grade"] == "等外"
    assert int(row["is_shadow"]) == 0
    assert formal_cut_count(f08_conn) == 1  # 仅种子 CUT-2401-01
    assert formal_cut_count(f08_conn, REEL_DW) == 0
    assert reel_residual(f08_conn, REEL_DW) == 200.0


def test_grade_policy_fails_closed_on_dengwai():
    """等级闸口径：白名单特级/一级/合格可发；等外/不合格/未知一律拒（fail-closed）。"""
    assert rules.is_shippable_grade("特级") is True
    assert rules.is_shippable_grade("一级") is True
    assert rules.is_shippable_grade("合格") is True
    for bad in ("等外", "不合格", "等外品", "废", "", None, "UNKNOWN"):
        assert rules.is_shippable_grade(bad) is False, f"等级 {bad!r} 不得判为可发"
    with pytest.raises(RuleError) as ei:
        rules.assert_proof_grade_ok("等外")
    assert "等外" in str(ei.value)


def test_service_formal_ship_dengwai_raises_and_zero_formal_rows(f08_conn):
    """核心红测甲：对等外卷盘落正式发运必须整笔拒，formal 行数不得抬升。"""
    before_total = formal_cut_count(f08_conn)
    before_reel = formal_cut_count(f08_conn, REEL_DW)
    before_residual = reel_residual(f08_conn, REEL_DW)

    with pytest.raises(RuleError) as ei:
        cutship_svc.create_formal(
            f08_conn, ORDER_DW, REEL_DW, CUT_M, "码头发运仓", "foreman", "等外复现"
        )
    # 拒发原因必须点名等外，而不是笼统的无检定
    assert "等外" in str(ei.value) or "禁" in str(ei.value)

    # 甲路径事务保证：正式发运区零新增
    assert formal_cut_count(f08_conn) == before_total
    assert formal_cut_count(f08_conn, REEL_DW) == before_reel
    assert f08_conn.execute(
        "SELECT COUNT(*) c FROM cut_orders WHERE order_code=?", (ORDER_DW,)
    ).fetchone()["c"] == 0
    # 余长不扣、等级栏不改、卷盘状态不得翻成合格/部分发运
    assert reel_residual(f08_conn, REEL_DW) == before_residual == 200.0
    assert reel_grade(f08_conn, REEL_DW) == "等外"
    status = f08_conn.execute("SELECT status FROM reels WHERE id=?", (REEL_DW,)).fetchone()["status"]
    assert status not in ("已检合格", "部分发运", "已发运清空"), status
    # 同事务回滚后不应留下半截锁
    assert f08_conn.execute(
        "SELECT COUNT(*) c FROM yard_locks WHERE lock_key LIKE '%等级发运互斥%'"
    ).fetchone()["c"] == 0


def test_rejection_writes_audit_trace_but_no_cut_audit(f08_conn):
    """审计服务：拒发须留 cut_reject_grade 痕；不得写 cut_formal 成功痕。"""
    with pytest.raises(RuleError):
        cutship_svc.create_formal(
            f08_conn, "CUT-F08-DW-AUDIT", REEL_DW, CUT_M, "码头发运仓", "foreman"
        )
    f08_conn.commit()  # 模拟端点提交（拒发痕为独立留痕，须落库）
    rejects = audit_actions(f08_conn, REJECT_ACTION)
    assert any("等外" in (r["detail"] or "") for r in rejects), rejects
    formal_audits = audit_actions(f08_conn, "cut_formal")
    assert not any(r["entity"] == "CUT-F08-DW-AUDIT" for r in formal_audits)


def test_http_formal_ship_dengwai_returns_400_and_no_row(f08_client, f08_conn):
    """HTTP 写口：裁切发运页提交等外正式单必须 400，且 /api/cut/desk 正式区无该单。"""
    r = f08_client.post(
        "/api/cut/orders",
        json={
            "order_code": "CUT-F08-DW-HTTP",
            "reel_id": REEL_DW,
            "cut_m": CUT_M,
            "dest": "码头发运仓",
            "mode": "formal",
        },
    )
    assert r.status_code == 400, r.text
    body = r.json()
    assert body.get("ok") is False
    assert "等外" in body.get("error", "")

    desk = f08_client.get("/api/cut/desk").json()["data"]
    codes = [o["order_code"] for o in desk["formal"]]
    assert "CUT-F08-DW-HTTP" not in codes
    assert all(o["reel_id"] != REEL_DW for o in desk["formal"])
    # 总览口径的正式发运数不被等外尝试抬升（种子 1 笔）
    dash = f08_client.get("/api/dashboard").json()["data"]
    assert dash["formal_cuts"] == 1
    assert formal_cut_count(f08_conn) == 1


def test_qualified_reel_formal_ship_still_works(f08_conn):
    """主链回归：特级合格卷盘 REEL-2401-A（reel_id=1）正式发运照常扣余长落单。"""
    item = cutship_svc.create_formal(
        f08_conn, "CUT-F08-OK-01", 1, 100.0, "港作系泊仓", "foreman", "合格回归"
    )
    f08_conn.commit()
    assert item["is_shadow"] == 0 and item["status"] == "正式"
    assert formal_cut_count(f08_conn, 1) == 2  # 种子 CUT-2401-01 + 本单
    assert reel_residual(f08_conn, 1) == 2700.0  # 2800 - 100
    # 等外夹具卷盘不受影响
    assert reel_residual(f08_conn, REEL_DW) == 200.0
    assert reel_grade(f08_conn, REEL_DW) == "等外"


def test_shadow_mode_is_not_a_side_door_for_dengwai(f08_conn):
    """本枪锁死甲路径、禁混搭乙路径：影子单可落草案，但升正遇到等外必须拒。

    （影子裁切是系统既有的通用乙式草案通道；ropeyard-08 的等外拒发裁定只走甲，
    不得把等外意图改道影子发运匣后再升正。）
    """
    shadow = cutship_svc.create_shadow(
        f08_conn, "CUT-F08-SHADOW-DW", REEL_DW, CUT_M, "码头发运仓", "foreman"
    )
    f08_conn.commit()
    assert int(shadow["is_shadow"]) == 1
    with pytest.raises(RuleError) as ei:
        cutship_svc.promote_shadow(f08_conn, int(shadow["id"]), "foreman")
    assert "等外" in str(ei.value) or "不合格" in str(ei.value) or "禁" in str(ei.value)
    f08_conn.rollback()
    # 升正失败：影子仍为影子，正式区零新增，余长不动
    again = cutship_svc.get_order(f08_conn, int(shadow["id"]))
    assert int(again["is_shadow"]) == 1
    assert formal_cut_count(f08_conn, REEL_DW) == 0
    assert reel_residual(f08_conn, REEL_DW) == 200.0
