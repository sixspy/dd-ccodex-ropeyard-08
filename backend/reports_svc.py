"""台账汇总与对账视图。"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend import cutship_svc, proof_svc, reel_svc, twist_svc, yarn_svc
from backend.rules import DOMAIN_BLURB, handbook_sections, is_shippable_grade


def grade_ship_reconcile(conn: sqlite3.Connection) -> dict[str, Any]:
    """等级 × 正式发运对账（ropeyard-08）。

    逐笔正式破断检核对其卷盘是否存在正式发运单：
    等外/不合格等级却 paired 正式单 → grade_ship_mismatch 违规（事故错位）。
    """
    proofs = proof_svc.list_tests(conn, include_shadow=False)
    cuts = cutship_svc.list_orders(conn, include_shadow=False)
    reels = {int(r["id"]): r for r in reel_svc.list_reels(conn)}

    cuts_by_reel: dict[int, list[dict]] = {}
    for o in cuts:
        cuts_by_reel.setdefault(int(o["reel_id"]), []).append(o)

    proof_rows: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for p in proofs:
        rid = int(p["reel_id"])
        grade = p["grade"]
        shippable = is_shippable_grade(grade)
        paired = cuts_by_reel.get(rid, [])
        reel = reels.get(rid)
        row = {
            "proof_id": int(p["id"]),
            "proof_code": p["test_code"],
            "reel_id": rid,
            "reel_code": reel["reel_code"] if reel else None,
            "run_id": int(p["run_id"]),
            "grade": grade,
            "shippable": shippable,
            "formal_cut_count": len(paired),
            "order_codes": [o["order_code"] for o in paired],
        }
        proof_rows.append(row)
        if not shippable:
            rejected.append(row)
            for o in paired:
                violations.append(
                    {
                        "type": "grade_ship_mismatch",
                        "reel_id": rid,
                        "reel_code": reel["reel_code"] if reel else None,
                        "proof_code": p["test_code"],
                        "grade": grade,
                        "order_code": o["order_code"],
                        "cut_m": float(o["cut_m"]),
                        "dest": o["dest"],
                        "detail": f"破断检等级「{grade}」禁发，却存在正式发运单 {o['order_code']}（{o['dest']}）",
                    }
                )
    return {
        "ok": not violations,
        "proofs": proof_rows,
        "rejected_grade_proofs": rejected,
        "violations": violations,
        "counts": {
            "formal_proofs": len(proofs),
            "rejected_grade": len(rejected),
            "violations": len(violations),
        },
    }


def dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    lots = yarn_svc.lot_summary(conn)
    runs = twist_svc.board(conn)
    proofs = proof_svc.desk(conn)
    cuts = cutship_svc.desk(conn)
    inv = reel_svc.inventory(conn)
    grade_recon = grade_ship_reconcile(conn)
    return {
        "blurb": DOMAIN_BLURB.strip(),
        "lots": len(lots),
        "locked_lots": sum(1 for x in lots if int(x["locked"])),
        "open_runs": runs["open_runs"],
        "closed_runs": runs["closed_runs"],
        "formal_proofs": len(proofs["formal"]),
        "shadow_proofs": len(proofs["shadow"]),
        "formal_cuts": len(cuts["formal"]),
        "total_cut_m": cuts["total_cut_m"],
        "reel_residual_m": inv["total_residual_m"],
        # ropeyard-08：等级对账口径，总览页不得只报发运成功数
        "rejected_grade_proofs": grade_recon["counts"]["rejected_grade"],
        "grade_ship_violations": grade_recon["counts"]["violations"],
        "grade_ship_alerts": grade_recon["violations"],
        "blocked_reels": cuts.get("blocked_reels", []),
        "handbook": handbook_sections(),
    }


def reconcile_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    detail = twist_svc.run_detail(conn, run_id)
    reels = reel_svc.list_reels(conn, run_id)
    proofs = [
        t
        for t in proof_svc.list_tests(conn)
        if int(t["run_id"]) == int(run_id) and not int(t["is_shadow"])
    ]
    fed = sum(float(l["meters_fed"]) for l in detail["links"])
    reel_len = sum(float(r["length_m"]) for r in reels)
    return {
        "run": detail["run"],
        "avg_tpi": detail["avg_tpi"],
        "meters_fed": round(fed, 2),
        "reel_length_m": round(reel_len, 2),
        "length_gap_m": round(fed - reel_len, 2),
        "reels": reels,
        "proofs": proofs,
        "ok": abs(fed - reel_len) <= max(5.0, fed * 0.08) if fed else True,
    }


def export_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "lots": yarn_svc.list_lots(conn),
        "runs": twist_svc.list_runs(conn),
        "reels": reel_svc.list_reels(conn),
        "proofs": proof_svc.list_tests(conn, include_shadow=False),
        "cuts": cutship_svc.list_orders(conn, include_shadow=False),
    }
