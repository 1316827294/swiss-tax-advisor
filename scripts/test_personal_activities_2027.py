import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import generate_deliverables
import parse_documents
import user_profile


class TestPersonalActivities2027(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.docs = self.root / "documents"
        self.enterContext(patch.object(parse_documents, "DOCS_DIR", str(self.docs)))
        self.enterContext(patch.multiple(user_profile, USER_DIR=str(self.root / "user"),
                                        PROFILE_PATH=str(self.root / "user" / "profile.json"),
                                        REPORTS_DIR=str(self.root / "reports")))

    def put(self, name, text):
        target = self.docs / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def review(self, *, concurrent=False):
        return {
            "canton": "BE", "civil_status": "SINGLE", "children_count": 0, "net_wealth_chf": 0,
            "pillar_3a_chf": 16000,
            "pillar_3a_contributions": [{"date": "2027-04-01", "amount_chf": 7000},
                                        {"date": "2027-10-01", "amount_chf": 9000}],
            "activities": [
                {"id": "job", "kind": "employment", "start": "2027-01-01",
                 "end": "2027-12-31" if concurrent else "2027-06-30", "has_pension_fund": True,
                 "net_salary_chf": 50000, "salary_withholding_chf": 2600.25, "payroll_ahv_chf": 3000},
                {"id": "business", "kind": "self_employment", "start": "2027-07-01", "end": "2027-12-31",
                 "closing_date": "2027-12-31", "has_pension_fund": False,
                 "book_profit_chf": 39000, "personal_ahv_chf": 5000, "ahv_in_book_profit": False,
                 "pillar_3a_in_book_profit_chf": 6000},
            ],
        }

    def confirm(self, data):
        scan = parse_documents.scan_personal_documents(2027)
        user_profile.confirm_personal_filing(2027, data, scan["review_token"])

    def test_existing_personal_export_uses_reviewed_activities_and_single_credit(self):
        user_profile.cmd_set("tax", {"income": {"net_salary_chf": 50000},
                                    "payments": {"salary_withholding_chf": 2600.25},
                                    "deductions": {"s4_pillar3a_chf": 16000}}, 2027)
        data = self.review()
        self.confirm(data)
        result = generate_deliverables.generate_steuerdossier(2027)
        calc = result["calculation"]
        self.assertEqual(calc["gross_income_chf"], 90000)
        self.assertEqual(calc["itemized_deductions_chf"]["pillar_3a_reviewed"], 15000)
        self.assertEqual(calc["salary_withholding_chf"], 2600.25)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 2600.25)
        with ZipFile(result["zip_path"]) as archive:
            manifest = json.loads(archive.read("evidence.json"))
            self.assertEqual(manifest["personal"]["activities"][1]["taxable_result_chf"], 40000)
            self.assertIn("AHV", archive.read("steuerdossier_2027.md").decode())
        self.assertEqual(user_profile.cmd_get("tax", 2027)["deductions"]["s4_pillar3a_chf"], 16000)
        data["activities"][1].update(ahv_in_book_profit=True, book_profit_chf=34000)
        self.confirm(data)
        self.assertEqual(generate_deliverables.generate_steuerdossier(2027)["calculation"], calc)

    def test_cross_year_documents_and_root_copies_cannot_enter_the_review_twice(self):
        payslip = "Lohnausweis 2027\nArbeitgeber: Alpha AG\n11. Nettolohn: 50000\n12. Quellensteuerabzug: 2600.25"
        self.put("2027/issued-2028.txt", payslip)
        self.put("salary-copy.txt", payslip)
        self.put("2027/old-ahv.txt", "Ausgleichskasse\nBeitragsjahr 2026\nErstellt 01.01.2027")
        self.put("2027/accounts-2028.txt", "Jahresabschluss\n01.07.2026 bis 31.12.2027\nErstellt 01.02.2028")
        self.put("2027/undated-2026.txt", "Ausgleichskasse\nBeitrag CHF 5000")
        self.put("2027/3a-2026.txt", "Säule 3a 2026\nEinzahlung: 7258.00")
        self.put("2027/3a-issued-2028.txt", "Säule 3a 2027\nEinzahlung: 16000.00")
        self.put("2026/outside.txt", "Lohnausweis 2026")
        scan = parse_documents.scan_personal_documents(2027)
        self.assertEqual(scan["suggested"]["salary_withholding_chf"], 2600.25)
        self.assertEqual(scan["suggested"]["pillar_3a_chf"], 16000)
        statuses = {item["file"]: item["status"] for item in scan["evidence"]}
        self.assertEqual(statuses, {"2027/3a-2026.txt": "wrong_year", "2027/3a-issued-2028.txt": "parsed",
                                    "2027/accounts-2028.txt": "manual_evidence", "2027/issued-2028.txt": "parsed",
                                    "2027/old-ahv.txt": "wrong_year", "2027/undated-2026.txt": "unverified_year",
                                    "salary-copy.txt": "duplicate"})
        data = self.review()
        data["activities"][0]["evidence_files"] = ["2027/issued-2028.txt"]
        data["activities"][1]["evidence_files"] = ["2027/old-ahv.txt"]
        with self.assertRaisesRegex(ValueError, "current-year evidence"):
            self.confirm(data)
        data["activities"][1]["evidence_files"] = ["2027/accounts-2028.txt"]
        self.confirm(data)
        self.put("2027/new.txt", "Ausgleichskasse\nBeitragsjahr 2027")
        with self.assertRaisesRegex(ValueError, "reconfirm|review"):
            generate_deliverables.generate_steuerdossier(2027)

    def test_concurrent_pension_limit_keeps_signed_loss_and_unknown_credit(self):
        data = self.review(concurrent=True)
        data["activities"][0]["salary_withholding_chf"] = None
        data["activities"][1].update(book_profit_chf=-9000, pillar_3a_in_book_profit_chf=0)
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["gross_income_chf"], 36000)
        self.assertEqual(calc["itemized_deductions_chf"]["pillar_3a_reviewed"], 7373)
        self.assertIsNone(calc["salary_withholding_chf"])
        self.assertIsNone(calc["settlement_balance_chf"])
        data["pillar_3a_contributions"].append(data["pillar_3a_contributions"][0])
        data["pillar_3a_chf"] = 23000
        with self.assertRaisesRegex(ValueError, "Duplicate 3a"):
            self.confirm(data)

    def test_pure_self_employment_and_confirmed_local_tax(self):
        data = self.review()
        data["activities"].pop(0)
        data["pillar_3a_chf"] = 9000
        data["pillar_3a_contributions"].pop(0)
        data.update(canton="VD", commune="Lausanne")
        self.confirm(data)
        pending = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(pending["gross_income_chf"], 40000)
        self.assertEqual(pending["salary_withholding_chf"], 0)
        self.assertIsNone(pending["settlement_balance_chf"])
        data["confirmed_local_tax"] = {"tax_year": 2027, "before_withholding_chf": 2500, "source": "Official assessment"}
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["settlement_balance_chf"], calc["federal_tax_chf"] + 2500)

    def test_draft_rejects_unreviewed_self_employment_and_duplicate_wage_certificate(self):
        self.put("2027/accounts.txt", "Jahresabschluss\nAbschluss per 31.12.2027")
        with self.assertRaisesRegex(ValueError, "confirm-personal"):
            generate_deliverables.generate_steuerdossier(2027)
        for index, amounts in enumerate(((25000, 1000), (25000, 1600.25))):
            self.put(f"2027/job-{index}.txt", "Lohnausweis 2027\nArbeitgeber: Alpha AG\n"
                     f"11. Nettolohn: {amounts[0]}\n12. Quellensteuerabzug: {amounts[1]}")
        data = self.review()
        job = data["activities"][0]
        job.update(net_salary_chf=25000, salary_withholding_chf=1000, evidence_files=["2027/job-0.txt"])
        data["activities"].append({**job, "id": "copy", "salary_withholding_chf": 1600.25,
                                   "evidence_files": ["2027/job-1.txt"]})
        data["review_notes"] = "Employer certificates reviewed."
        with self.assertRaisesRegex(ValueError, "overlapping salary certificates"):
            self.confirm(data)

    def test_zurich_uses_the_single_tariff_and_local_balance_once(self):
        data = {**self.review(), "canton": "ZH", "commune": "Zürich", "municipality_multiplier": 1.19,
                "zurich_taxable_income_chf": 100099, "zurich_taxable_wealth_chf": 200999}
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["cantonal_tax_chf"], 5861.50)
        self.assertEqual(calc["communal_tax_chf"], 7342.30)
        self.assertEqual(calc["wealth_tax_chf"], 126.25)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 2600.25)
        self.assertEqual(calc["federal_activity_deductions_chf"]["pillar_3a_reviewed"], 15000)

    def test_installed_skill_scan_confirm_and_personal_zip_commands(self):
        scripts = self.root / "scripts"
        shutil.copytree(Path(__file__).parent, scripts, ignore=shutil.ignore_patterns("__pycache__"))

        def invoke(script, *args, stdin=None):
            process = subprocess.run([sys.executable, "-B", str(scripts / script), *args], cwd=self.root,
                                     input=stdin, capture_output=True, text=True, check=True)
            return json.loads(process.stdout)

        scan = invoke("parse_documents.py", "scan-personal", "2027")
        invoke("user_profile.py", "confirm-personal", "2027", scan["review_token"], "-", stdin=json.dumps(self.review()))
        result = invoke("generate_deliverables.py", "generate", "personal_dossier", "2027")
        self.assertEqual(Path(result["path"]).name, "personal_dossier_2027.zip")
        self.assertEqual(Path(result["markdown_path"]).name, "steuerdossier_2027.md")
        self.assertEqual(result["calculation"]["salary_withholding_chf"], 2600.25)
        with ZipFile(result["path"]) as archive:
            self.assertEqual(sorted(archive.namelist()), ["evidence.json", "steuerdossier_2027.md"])

    def test_all_exports_does_not_use_legacy_estimates_after_personal_review(self):
        self.confirm(self.review())
        with patch("generate_deliverables.generate_etax_guide") as guide, patch(
            "generate_deliverables.generate_tax_saving_report"
        ) as saving, patch("generate_deliverables.generate_audit_risk_report") as audit, patch(
            "ech0196_generator.generate_ech0196_deliverables", return_value={"status": "SKIPPED"}
        ):
            exports = generate_deliverables.generate_all_deliverables(2027)["deliverables"]
        guide.assert_not_called()
        saving.assert_not_called()
        audit.assert_not_called()
        self.assertEqual(exports["steuerdossier"]["zip_path"], exports["etax_guide"]["path"])
        self.assertEqual(exports["tax_saving_report"]["status"], "SKIPPED")

    def test_basel_uses_reviewed_income_and_automatic_2027_deductions(self):
        data = {**self.review(), "canton": "BS", "commune": "Basel", "net_wealth_chf": 250000}
        data["local_work_expenses_chf"] = 2150
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["taxable_income_chf"], 49000)
        self.assertEqual(calc["taxable_wealth_chf"], 175000)
        self.assertEqual(calc["cantonal_tax_chf"], 10290)
        self.assertEqual(calc["communal_tax_chf"], 0)
        self.assertEqual(calc["wealth_tax_chf"], 787.50)
        self.assertEqual(calc["itemized_deductions_chf"]["pillar_3a"], 15000)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 2600.25)

    def test_lucerne_city_uses_2027_units_and_verified_local_factors(self):
        data = {**self.review(), "canton": "LU", "commune": "Luzern",
                "local_taxable_income_chf": 100000, "local_taxable_wealth_chf": 200000}
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["cantonal_tax_chf"], 5817.70)
        self.assertEqual(calc["communal_tax_chf"], 6025.48)
        self.assertEqual(calc["wealth_tax_chf"], 427.50)
        data["commune"] = "Other municipality"
        self.confirm(data)
        pending = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(pending["cantonal_tax_chf"], 5817.70)
        self.assertIsNone(pending["settlement_balance_chf"])

    def test_conflicting_local_input_modes_are_rejected(self):
        data = {**self.review(), "canton": "ZG", "commune": "Zug", "local_taxable_income_chf": 100000,
                "local_taxable_wealth_chf": 0,
                "confirmed_local_tax": {"tax_year": 2027, "source": "Assessment", "before_withholding_chf": 10000}}
        with self.assertRaisesRegex(ValueError, "local taxable bases"):
            self.confirm(data)

    def test_lucerne_childless_estimate_reuses_reviewed_3a_and_business_result(self):
        data = {**self.review(concurrent=True), "canton": "LU", "commune": "Luzern",
                "net_wealth_chf": 100000, "insurance_premiums_chf": 4000}
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["taxable_income_chf"], 77900)
        self.assertEqual(calc["taxable_wealth_chf"], 37000)
        self.assertEqual(calc["wealth_tax_chf"], 79.09)
        self.assertEqual(calc["itemized_deductions_chf"]["pillar_3a"], 7373)
        self.assertEqual(calc["itemized_deductions_chf"]["insurance_premiums"], 2700)
        data["children_count"] = 1
        self.confirm(data)
        pending = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertIsNone(pending["settlement_balance_chf"])
        self.assertIn("Kinder", pending["local_tax_pending_reason"])

    def test_basel_salary_only_routes_to_the_reviewed_tariff_in_2027(self):
        user_profile.cmd_set("profile", {"address": {"canton": "BS", "commune": "Basel"}})
        with self.assertRaisesRegex(ValueError, "confirm-personal"):
            generate_deliverables.generate_steuerdossier(2027)
        data = self.review(concurrent=True)
        data.update(canton="BS", commune="Basel")
        data["activities"].pop()
        self.confirm(data)
        calc = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(calc["gross_income_chf"], 50000)
        self.assertEqual(calc["taxable_income_chf"], 14500)
        self.assertEqual(calc["cantonal_tax_chf"], 3045)

    def test_basel_2027_bracket_boundary_and_wealth_relief(self):
        data = {**self.review(), "canton": "BS", "commune": "Riehen",
                "local_taxable_income_chf": 213699, "local_taxable_wealth_chf": 100000}
        self.confirm(data)
        first = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(first["cantonal_tax_chf"], 22428)
        self.assertEqual(first["communal_tax_chf"], 17942.40)
        data["local_taxable_income_chf"] = 213700
        self.confirm(data)
        higher = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertAlmostEqual(higher["communal_tax_chf"] - first["communal_tax_chf"], 10.90, places=2)
        data["local_taxable_income_chf"] = 14000
        self.confirm(data)
        low = generate_deliverables.generate_steuerdossier(2027)["calculation"]
        self.assertEqual(low["wealth_tax_chf"], 108)

    def test_uncovered_canton_salary_only_uses_the_reviewed_2027_route(self):
        user_profile.cmd_set("profile", {"address": {"canton": "VD", "commune": "Lausanne"}})
        with self.assertRaisesRegex(ValueError, "confirm-personal"):
            generate_deliverables.generate_steuerdossier(2027)
        data = {**self.review(concurrent=True), "canton": "VD", "commune": "Lausanne",
                "local_taxable_income_chf": 30000, "local_taxable_wealth_chf": 0,
                "estv_calculation": {"location_id": 100000000, "confessions": ["none"]}}
        data["activities"].pop()
        self.confirm(data)
        with patch("estv_local_tax._request", return_value={"MinYear": 2010, "MaxYear": 2026}):
            result = generate_deliverables.generate_steuerdossier(2027)
        self.assertIsNone(result["calculation"]["settlement_balance_chf"])
        self.assertIn("ESTV", result["content"])
