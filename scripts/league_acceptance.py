#!/usr/bin/env python3
"""League points-confirmation acceptance harness (联赛积分确认验收).

Runs the four clauses of the acceptance brief and prints a three-way
reconciliation report between:

  1. 现场书面签据  data/league/<case>/paper_slips.json
  2. 逐桌积分账    data/league/<case>/table_ledger.json
  3. 观众榜单      data/league/<case>/audience_editions.json

Clauses:
  A. Two tables' split half-final markers interleaved; incremental result
     flow vs per-table whole-string read must agree on legal team points,
     pending-signature list and the number of published editions.
  B. Two look-alike make-up slips: exact re-send is idempotent (no new
     edition); a win/loss correction after the old ranking was published
     preserves v1 and issues a reissued v2; unsigned tables stay pending and
     never drag confirmed results back.
  C. 80 table slips reconcile entry by entry; two swapped-seat tables sharing
     one 局号 score to the real players' teams.
  D. Capacity: 120 make-up signatures/s and publication latency <= 160 ms.

Run: python3 -I scripts/league_acceptance.py
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qishi.league import LeagueScreen, reconcile_docs, render_pending, render_ranking
from qishi.league_scenarios import (
    run_perf_burst,
    run_resignature_scenario,
    run_round80,
    run_two_table_equivalence,
)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "league")


def write_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class Report:
    def __init__(self):
        self.checks = []
        self.lines = []

    def section(self, title):
        bar = "=" * 72
        self.lines.append(f"\n{bar}\n{title}\n{bar}")

    def check(self, name, ok, detail=""):
        self.checks.append((name, bool(ok), detail))
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {name}" + (f" — {detail}" if detail else "")
        self.lines.append(line)
        print(line)
        return ok

    def out(self, text=""):
        self.lines.append(text)
        print(text)

    @property
    def ok(self):
        return all(ok for _, ok, _ in self.checks)


def main():
    rep = Report()
    started = time.monotonic()

    # ------------------------------------------------------------------ A
    rep.section("A. 两桌半截终局记号交错  vs  按桌整串读入")
    eq = run_two_table_equivalence()
    rep.check("交错路径与整串路径三检查点状态完全一致",
              all(eq["checkpoints_match"].values()),
              json.dumps(eq["checkpoints_match"], ensure_ascii=False))
    rep.check("两张桌的重复签/首签处置一致",
              all(eq["decisions_match"].values()),
              json.dumps(eq["decisions_match"], ensure_ascii=False))
    rep.check("半截终局记号交错时两边均未闭合、桌号独立记住",
              eq["mid_state"]["both_sessions_open"]
              and set(eq["mid_state"]["framer_tables"]) == {7, 12}
              and eq["mid_state"]["session_keys"] == [[7, "LT-T07"], [12, "LT-T12"]],
              json.dumps(eq["mid_state"], ensure_ascii=False))
    rep.check("一桌先续齐先入账，另一桌半截记号仍持有",
              eq["completion_order"]["table7_closed_first"]
              and eq["completion_order"]["table12_still_held"])
    rep.check("交错解码与逐桌独立解码逐着一致",
              all(all(v.values()) for v in eq["decode_match"].values()),
              json.dumps(eq["decode_match"], ensure_ascii=False))
    rep.check("合法团体分（最终）分毫不差",
              eq["interleaved_checkpoints"]["c"]["standings"]
              == eq["whole_checkpoints"]["c"]["standings"],
              "; ".join(f"{r['rank']}.{r['team_id']}={r['points']}分"
                        for r in eq["final_standings"]))
    rep.check("待签名单（最终均签齐）一致",
              eq["interleaved_checkpoints"]["c"]["pending"]
              == eq["whole_checkpoints"]["c"]["pending"]
              == [], str(eq["final_pending"]))
    rep.check("公示版次一致（各 2 版）",
              eq["edition_counts"]["interleaved"] == eq["edition_counts"]["whole"] == 2
              and eq["audience_versions"]["interleaved"]
              == eq["audience_versions"]["whole"] == [1, 2],
              f"counts={eq['edition_counts']} versions={eq['audience_versions']}")
    # checkpoint B still has table 12 pending in both paths
    rep.check("重复重发后待签名单仍为桌12（两路径一致）",
              eq["interleaved_checkpoints"]["b"]["pending"]
              == eq["whole_checkpoints"]["b"]["pending"]
              == [{"table": 12, "game_id": "LT-T12", "winner": "B", "reason": "resign"}],
              json.dumps(eq["interleaved_checkpoints"]["b"]["pending"], ensure_ascii=False))

    # ------------------------------------------------------------------ B
    rep.section("B. 两份形似补签：重发幂等 vs 改判重出；旧公示保留")
    rs = run_resignature_scenario()
    rep.out("旧榜 v1（裁判已公示，观众实发第 1 版）：")
    rep.out(render_ranking(rs["v1"]["rows"], "旧团体排名 v1（更正前公示）"))
    rep.out("更正后 v2（保留 v1，重出受影响排名，观众实发第 2 版）：")
    rep.out(render_ranking(rs["v2"]["rows"], "新团体排名 v2（补签更正后重发）"))
    rep.out(render_pending(rs["pending_after_correction"]))
    rep.out("v1→v2 排名变动：")
    for d in rs["diff_v1_v2"]:
        rep.out(f"  {d['team_id']}: 第{d['old_rank']}→第{d['new_rank']}名 "
                f"{d['old_points']}→{d['new_points']}分")
    rep.check("补签A 仅为重发已收签名 → DUPLICATE 且不产生新版",
              rs["duplicate_decision"]["disposition"] == "DUPLICATE"
              and rs["edition_count"] == 3  # v1 old, v2 correction, v3 late table
              and rs["audience_versions"] == [1, 2, 3],
              f"decision={rs['duplicate_decision']['disposition']} "
              f"editions={rs['audience_versions']}")
    rep.check("补签B 改输赢 → CORRECTED，胜方积分改归蓝队",
              rs["correction_decision"]["disposition"] == "CORRECTED"
              and rs["correction_decision"]["detail"]["awards"] == {"BLUE": 2}
              and rs["diff_v1_v2"] == [
                  {"team_id": "RED", "team_name": "红队", "old_rank": 1, "new_rank": 2,
                   "old_points": 4, "new_points": 2, "delta_points": -2},
                  {"team_id": "BLUE", "team_name": "蓝队", "old_rank": 2, "new_rank": 1,
                   "old_points": 2, "new_points": 4, "delta_points": 2}],
              json.dumps(rs["diff_v1_v2"], ensure_ascii=False))
    rep.check("旧公示 v1 原样保留（快照哈希与内容不变）", rs["v1_immutable"])
    rep.check("更正时点榜单实发 2 版、观众收到 [1,2]",
              rs["reconcile_v2"]["summary"]["edition_count"] == 2
              and rs["reconcile_v2"]["summary"]["delivery_count"] == 2)
    rep.check("仍在等签的桌3 保持 PREVIEW 待签，未被更正拖回",
              rs["pending_after_correction"]
              == [{"table": 3, "game_id": "RS-03", "winner": "W", "reason": "resign"}])
    rep.check("v2 时点三边对账通过（含 1 桌待签）",
              rs["reconcile_v2"]["ok"],
              "; ".join(rs["reconcile_v2"]["mismatches"]))
    rep.check("桌3 补签后 CONFIRMED 并出 v3，历史版次不被改写",
              rs["late_decision"]["disposition"] == "CONFIRMED"
              and rs["reconcile_final"]["ok"]
              and rs["audience_versions"] == [1, 2, 3],
              "; ".join(rs["reconcile_final"]["mismatches"]))

    bdir = os.path.join(DATA_DIR, "resignation")
    write_json(os.path.join(bdir, "paper_slips.json"), rs["paper_doc_final"])
    write_json(os.path.join(bdir, "table_ledger.json"), rs["ledger_doc"])
    write_json(os.path.join(bdir, "audience_editions.json"), rs["audience_doc"])
    write_json(os.path.join(bdir, "rankings_versions.json"), {
        "v1_old_publication": rs["v1"], "v2_corrected": rs["v2"],
        "v3_pending_resolved": rs["v3"], "diff_v1_v2": rs["diff_v1_v2"],
        "duplicate_decision": rs["duplicate_decision"],
        "correction_decision": rs["correction_decision"],
        "reconcile_at_v2": rs["reconcile_v2"],
        "reconcile_final": rs["reconcile_final"],
    })
    rs_file_report = reconcile_docs(
        load_json(os.path.join(bdir, "paper_slips.json")),
        load_json(os.path.join(bdir, "table_ledger.json")),
        load_json(os.path.join(bdir, "audience_editions.json")))
    write_json(os.path.join(bdir, "reconciliation_from_files.json"), rs_file_report)
    rep.check("补签案落盘三边账重载后对账通过（5 份签据/4 桌/3 版榜单）",
              rs_file_report["ok"]
              and rs_file_report["summary"]["paper_slips"] == 5
              and rs_file_report["summary"]["confirmed_accounts"] == 4
              and rs_file_report["summary"]["edition_count"] == 3,
              "; ".join(rs_file_report["mismatches"]))
    wall = LeagueScreen(rs["service"]).render_wall()
    rep.out("联赛确认屏（逐桌状态）：")
    rep.out(wall)
    rep.out(f"已写出补签案三边账与版本对比 → {os.path.relpath(bdir, DATA_DIR)}")

    # ------------------------------------------------------------- C: round80
    rep.section("C. 80 份桌签逐笔合平；换席位两桌共用局号")
    r80 = run_round80()
    for name, ok in r80["swap_checks"].items():
        rep.check(f"round80/{name}", ok)
    rep.out(render_ranking(r80["standings"], "80 桌轮次正式团体排名（观众榜单 v1）"))
    rep.out(f"对账摘要：{json.dumps(r80['reconciliation']['summary'], ensure_ascii=False)}")

    cdir = os.path.join(DATA_DIR, "round80")
    paper_path = os.path.join(cdir, "paper_slips.json")
    ledger_path = os.path.join(cdir, "table_ledger.json")
    audience_path = os.path.join(cdir, "audience_editions.json")
    recon_path = os.path.join(cdir, "reconciliation.json")
    write_json(paper_path, r80["paper_doc"])
    write_json(ledger_path, r80["ledger_doc"])
    write_json(audience_path, r80["audience_doc"])
    write_json(recon_path, r80["reconciliation"])

    # reload the three artifacts from disk and reconcile again (true 三边比对)
    file_report = reconcile_docs(load_json(paper_path), load_json(ledger_path),
                                 load_json(audience_path))
    write_json(os.path.join(cdir, "reconciliation_from_files.json"), file_report)
    rep.check("落盘三边账重载后逐笔对账通过", file_report["ok"],
              "; ".join(file_report["mismatches"]))
    rep.check("80 份书面签据 ↔ 80 个逐桌账户 ↔ 1 版正式榜单",
              file_report["summary"]["paper_slips"] == 80
              and file_report["summary"]["confirmed_accounts"] == 80
              and file_report["summary"]["edition_count"] == 1
              and file_report["summary"]["total_points_posted"] == 160,
              json.dumps({k: file_report["summary"][k] for k in
                          ("paper_slips", "confirmed_accounts", "edition_count",
                           "total_points_posted")}, ensure_ascii=False))
    rep.check("共用局号 J-SWAP-07 的两桌分别入账且归真实战队",
              r80["swap_checks"]["table41_points_to_TEAM-16"]
              and r80["swap_checks"]["table42_points_to_TEAM-06"])
    rep.out(f"已写出三边账 → data/league/round80/ (paper_slips / table_ledger / "
            f"audience_editions / reconciliation*.json)")

    # ------------------------------------------------------------------ D
    rep.section("D. 性能：120 张补签/秒 与 公示延迟 ≤ 160 ms")
    perf = run_perf_burst(120)
    lm = perf["latency_ms"]
    rep.out(f"CPU 亲和可见核数: {perf['cpu_count']}；120 张更正补签全量回传")
    rep.out(f"吞吐: {perf['throughput_per_s']:.1f} 张/秒（墙钟 {perf['wall_s'] * 1000:.1f} ms）")
    rep.out(f"公示延迟 ms: p50={lm['p50']:.3f} p95={lm['p95']:.3f} "
             f"p99={lm['p99']:.3f} max={lm['max']:.3f} mean={lm['mean']:.3f}")
    rep.check("吞吐 ≥ 120 张/秒", perf["throughput_per_s"] >= 120,
              f"{perf['throughput_per_s']:.1f}/s")
    rep.check("公示延迟 P95 ≤ 160 ms", lm["p95"] <= 160, f"p95={lm['p95']:.2f} ms")
    rep.check("公示延迟最大值 ≤ 160 ms", lm["max"] <= 160, f"max={lm['max']:.2f} ms")
    rep.check("120 张补签全部判定 CORRECTED 并各出一版",
              perf["all_corrected"] and perf["edition_count"] == 120
              and perf["audience_count"] == 120)
    write_json(os.path.join(DATA_DIR, "perf_burst.json"), perf)

    # ------------------------------------------------------------- summary
    elapsed = time.monotonic() - started
    rep.section("验收总结")
    n_pass = sum(1 for _, ok, _ in rep.checks if ok)
    rep.out(f"检查项 {n_pass}/{len(rep.checks)} 通过；总耗时 {elapsed:.2f} s")
    write_json(os.path.join(DATA_DIR, "acceptance_report.json"), {
        "ok": rep.ok,
        "passed": n_pass, "total": len(rep.checks),
        "elapsed_s": elapsed,
        "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in rep.checks],
        "equivalence": {
            "match": eq["match"], "edition_counts": eq["edition_counts"],
            "final_pending": eq["final_pending"],
        },
        "resignation": {
            "edition_versions": rs["audience_versions"],
            "v1_rows": rs["v1"]["rows"], "v2_rows": rs["v2"]["rows"],
            "diff_v1_v2": rs["diff_v1_v2"],
            "pending_after_correction": rs["pending_after_correction"],
            "reconcile_v2_ok": rs["reconcile_v2"]["ok"],
            "reconcile_final_ok": rs["reconcile_final"]["ok"],
        },
        "round80": {
            "swap_pair": r80["swap_pair"],
            "swap_checks": r80["swap_checks"],
            "file_reconcile_ok": file_report["ok"],
            "summary": file_report["summary"],
        },
        "perf": perf,
    })
    if not rep.ok:
        rep.out("\nACCEPTANCE FAILED")
        for name, ok, detail in rep.checks:
            if not ok:
                rep.out(f"  FAILED: {name} {detail}")
        sys.exit(1)
    rep.out("\nACCEPTANCE PASSED：交错等价、补签版本治理、80 桌三边合平、性能指标全部满足。")


if __name__ == "__main__":
    main()
