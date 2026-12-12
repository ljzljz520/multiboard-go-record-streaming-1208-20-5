"""End-to-end acceptance clauses executed through the deterministic
scenario runners: re-signature version governance and the 80-slip
three-way reconciliation (including the shared 局号 seat swap)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qishi.league import LeagueScreen, reconcile_docs
from qishi.league_scenarios import run_resignature_scenario, run_round80


class ResignatureScenarioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_resignature_scenario()

    def test_duplicate_is_idempotent(self):
        d = self.r["duplicate_decision"]
        self.assertEqual(d["disposition"], "DUPLICATE")
        self.assertEqual(d["slip_id"], "PAPER-RS01-1")
        self.assertEqual(self.r["audience_versions"], [1, 2, 3])

    def test_correction_flips_only_affected_table(self):
        d = self.r["correction_decision"]
        self.assertEqual(d["disposition"], "CORRECTED")
        self.assertEqual(d["detail"]["old_winner"], "B")
        self.assertEqual(d["detail"]["new_winner"], "W")
        self.assertEqual(d["detail"]["awards"], {"BLUE": 2})
        # tables 2 and 4 keep their current receipts untouched
        ledger = self.r["ledger_doc"]
        by_key = {(a["table"], a["game_id"]): a for a in ledger["accounts"]}
        self.assertEqual(by_key[(2, "RS-02")]["current"]["slip_id"], "PAPER-RS02-1")
        self.assertEqual(by_key[(4, "RS-04")]["current"]["slip_id"], "PAPER-RS04-1")
        self.assertEqual(by_key[(1, "RS-01")]["current"]["slip_id"], "PAPER-RS01-2")

    def test_old_publication_preserved_and_new_ranking_correct(self):
        self.assertTrue(self.r["v1_immutable"])
        v1 = {r["team_id"]: (r["rank"], r["points"]) for r in self.r["v1"]["rows"]}
        v2 = {r["team_id"]: (r["rank"], r["points"]) for r in self.r["v2"]["rows"]}
        self.assertEqual(v1, {"RED": (1, 4), "BLUE": (2, 2),
                              "GOLD": (3, 0), "GREEN": (4, 0)})
        self.assertEqual(v2, {"BLUE": (1, 4), "RED": (2, 2),
                              "GOLD": (3, 0), "GREEN": (4, 0)})
        self.assertEqual(len(self.r["audience_doc"]["editions"]), 3)
        # every delivered edition hash is intact
        for ed in self.r["audience_doc"]["editions"]:
            delivery = next(d for d in self.r["audience_doc"]["deliveries"]
                            if d["version"] == ed["version"])
            self.assertEqual(delivery["rows_hash"], ed["rows_hash"])

    def test_pending_table_not_dragged_back(self):
        self.assertEqual(self.r["pending_after_correction"],
                         [{"table": 3, "game_id": "RS-03", "winner": "W",
                           "reason": "resign"}])
        self.assertTrue(self.r["reconcile_v2"]["ok"],
                        self.r["reconcile_v2"]["mismatches"])
        self.assertTrue(self.r["reconcile_final"]["ok"],
                        self.r["reconcile_final"]["mismatches"])
        self.assertEqual(self.r["late_decision"]["disposition"], "CONFIRMED")
        v3 = {r["team_id"]: (r["rank"], r["points"]) for r in self.r["v3"]["rows"]}
        self.assertEqual(v3["GREEN"], (2, 2))  # table 3 now counts for GREEN

    def test_screen_wall_shows_each_table_state_and_latest_edition(self):
        wall = LeagueScreen(self.r["service"]).render_wall()
        self.assertIn("联赛积分确认屏", wall)
        self.assertIn("桌  1 局 RS-01", wall)
        self.assertIn("PAPER-RS01-2", wall)
        self.assertIn("更正补签后入账", wall)
        self.assertIn("积分→BLUE+2", wall)
        self.assertIn("桌  3 局 RS-03", wall)
        self.assertIn("首签入账", wall)
        self.assertIn("待签名单：（空）", wall)
        self.assertIn("观众榜单 v3", wall)
        self.assertIn("蓝队", wall)


class Round80ReconciliationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_round80()

    def test_all_swap_and_decode_checks_pass(self):
        failed = {k: v for k, v in self.r["swap_checks"].items() if not v}
        self.assertEqual(failed, {}, msg=json.dumps(failed, ensure_ascii=False))

    def test_three_way_reconciliation_ok(self):
        report = self.r["reconciliation"]
        self.assertTrue(report["ok"], report["mismatches"])
        s = report["summary"]
        self.assertEqual((s["paper_slips"], s["confirmed_accounts"]), (80, 80))
        self.assertEqual((s["edition_count"], s["delivery_count"]), (1, 1))
        self.assertEqual(s["total_points_posted"], 160)

    def test_shared_game_id_score_attribution(self):
        ledger = self.r["ledger_doc"]
        by_key = {(a["table"], a["game_id"]): a for a in ledger["accounts"]}
        a41 = by_key[(41, "J-SWAP-07")]
        a42 = by_key[(42, "J-SWAP-07")]
        self.assertEqual(a41["current"]["slip_id"], "PAPER-041-1")
        self.assertEqual(a42["current"]["slip_id"], "PAPER-042-1")
        self.assertEqual(a41["current"]["winner"], "W")
        self.assertEqual(a42["current"]["winner"], "B")
        # every one of the 80 paper slips has a matching current ledger entry
        paper_ids = {s["slip_id"] for s in self.r["paper_doc"]["slips"]}
        ledger_ids = {a["current"]["slip_id"] for a in ledger["accounts"]}
        self.assertEqual(paper_ids, ledger_ids)
        self.assertEqual(len(paper_ids), 80)

    def test_reconcile_from_written_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            pp = os.path.join(tmp, "paper.json")
            lp = os.path.join(tmp, "ledger.json")
            ap = os.path.join(tmp, "audience.json")
            with open(pp, "w", encoding="utf-8") as fh:
                json.dump(self.r["paper_doc"], fh)
            with open(lp, "w", encoding="utf-8") as fh:
                json.dump(self.r["ledger_doc"], fh)
            with open(ap, "w", encoding="utf-8") as fh:
                json.dump(self.r["audience_doc"], fh)
            with open(pp, encoding="utf-8") as fh:
                paper = json.load(fh)
            with open(lp, encoding="utf-8") as fh:
                ledger = json.load(fh)
            with open(ap, encoding="utf-8") as fh:
                audience = json.load(fh)
            report = reconcile_docs(paper, ledger, audience)
            self.assertTrue(report["ok"], report["mismatches"])


class AcceptanceScriptTest(unittest.TestCase):
    def test_scripts_league_acceptance_exits_zero(self):
        import re
        script = os.path.join(ROOT, "scripts", "league_acceptance.py")
        proc = subprocess.run(
            [sys.executable, "-I", script], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
        output = proc.stdout.decode("utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, msg=output[-4000:])
        self.assertIn("ACCEPTANCE PASSED", output)
        self.assertRegex(output, r"检查项 \d+/\d+ 通过")
        # artifacts were materialized for inspection/audit
        self.assertTrue(os.path.exists(os.path.join(
            ROOT, "data", "league", "round80", "reconciliation_from_files.json")))
        self.assertTrue(os.path.exists(os.path.join(
            ROOT, "data", "league", "resignation", "reconciliation_from_files.json")))
        self.assertTrue(os.path.exists(os.path.join(
            ROOT, "data", "league", "acceptance_report.json")))
        report_path = os.path.join(ROOT, "data", "league", "acceptance_report.json")
        with open(report_path, encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertTrue(report["ok"])
        self.assertEqual(report["passed"], report["total"])


if __name__ == "__main__":
    unittest.main()
