import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import generate_deliverables
import parse_documents
import user_profile


class TestJointFiling2027(unittest.TestCase):
    def test_joint_return_retains_estv_settings_until_the_official_year_is_published(self):
        data = {**self.mixed(), "canton": "GE", "commune": "Genève", "local_taxable_income_chf": 90000,
                "local_taxable_wealth_chf": 0,
                "estv_calculation": {"location_id": 120000000, "confessions": ["none", "none"]}}
        with patch("estv_local_tax._request", return_value={"MinYear": 2010, "MaxYear": 2026}) as request:
            calc = self.export(data)["calculation"]
        request.assert_called_once()
        self.assertEqual(user_profile.read_joint_filing(2027)["estv_calculation"]["location_id"], 120000000)
        self.assertEqual(calc["salary_withholding_chf"], 4400.75)
        self.assertIsNone(calc["settlement_balance_chf"])

    def test_basel_bettingen_separates_municipal_income_and_wealth_factors(self):
        data = {**self.mixed(), "canton": "BS", "commune": "Bettingen", "net_wealth_chf": 350000}
        data["primary"]["local_work_expenses_chf"] = 2150
        calc = self.export(data)["calculation"]
        self.assertEqual(calc["taxable_income_chf"], 44800)
        self.assertEqual(calc["cantonal_tax_chf"], 4704)
        self.assertEqual(calc["communal_tax_chf"], 3528)
        self.assertEqual(calc["wealth_tax_chf"], 778.50)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 4400.75)

    def test_zug_city_uses_published_multiperson_brackets_and_single_credit(self):
        data = {**self.mixed(), "canton": "ZG", "commune": "Zug",
                "local_taxable_income_chf": 100000, "local_taxable_wealth_chf": 255000}
        calc = self.export(data)["calculation"]
        self.assertEqual(calc["cantonal_tax_chf"], 3116.88)
        self.assertEqual(calc["communal_tax_chf"], 2077.92)
        self.assertEqual(calc["wealth_tax_chf"], 140.89)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 4400.75)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.docs = self.root / "documents"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(parse_documents, "DOCS_DIR", str(self.docs)))
        stack.enter_context(patch.multiple(
            user_profile, USER_DIR=str(self.root / "user"), REPORTS_DIR=str(self.root / "reports"),
            PROFILE_PATH=str(self.root / "user" / "profile.json"),
        ))

    def put(self, person, filename, content, folder_year=2027):
        file = self.docs / str(folder_year) / person / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def salary(self, person, name, net, paid, year=2027, filename=None):
        self.put(person, filename or f"{name}.txt",
                 f"Lohnausweis {year}\nPerson: {name}\nArbeitgeber: Same Employer AG\n"
                 f"11. Nettolohn: {net:.2f}\n12. Quellensteuerabzug: {paid:.2f}\nAusgestellt: 01.02.{year + 1}")

    def reviewed(self, withheld_spouse=2400.50):
        return {
            "canton": "BE", "civil_status": "MARRIED", "children_count": 0, "net_wealth_chf": 0,
            "primary": {"net_salary_chf": 92000, "pillar_3a_chf": 8000,
                        "has_pension_fund": True, "salary_withholding_chf": 5000.25},
            "spouse": {"net_salary_chf": 30000, "net_earned_income_chf": 30000, "pillar_3a_chf": 7000,
                       "has_pension_fund": False, "salary_withholding_chf": withheld_spouse},
        }

    def test_scans_by_year_and_person_without_mutating_personal_filing(self):
        self.salary("primary", "Alex", 92000, 5000.25, filename="received-2028.txt")
        self.salary("primary", "Alex", 92000, 5000.25, filename="copy.txt")
        self.salary("spouse", "Sam", 30000, 2400.50)
        self.salary("spouse", "Sam", 25000, 2000, year=2026, filename="old-in-2027.txt")
        self.put("primary", "3a.txt", "Säule 3a 2027\nEinzahlung: 8000.00")
        self.put("spouse", "3a.txt", "Säule 3a 2027\nEinzahlung: 7000.00")
        scan = parse_documents.scan_joint_documents(2027)
        self.assertEqual(scan.get("suggested", {}).get("primary"), {
            "net_salary_chf": 92000, "pillar_3a_chf": 8000, "salary_withholding_chf": 5000.25,
        })
        self.assertEqual(scan["suggested"]["spouse"]["net_salary_chf"], 30000)
        self.assertEqual(scan["suggested"]["spouse"]["salary_withholding_chf"], 2400.50)
        self.assertFalse(Path(user_profile.tax_data_path(2027)).exists())
        self.assertTrue(any(item["status"] == "wrong_year" for item in scan["evidence"]))
        self.assertTrue(any(item["status"] == "duplicate" for item in scan["evidence"]))

    def test_exports_joint_dossier_with_two_limits_and_one_credit(self):
        self.salary("primary", "Alex", 92000, 5000.25)
        self.salary("spouse", "Sam", 30000, 2400.50)
        scan = parse_documents.scan_joint_documents(2027)
        self.assertIn("review_token", scan)
        user_profile.confirm_joint_filing(2027, self.reviewed(), scan["review_token"])
        result = generate_deliverables.generate_joint_dossier(2027)
        self.assertEqual(result["members"]["primary"]["pillar_3a_allowed_chf"], 7373)
        self.assertEqual(result["members"]["spouse"]["pillar_3a_allowed_chf"], 6000)
        self.assertEqual(result["calculation"]["gross_income_chf"], 122000)
        self.assertEqual(result["calculation"]["taxable_income_chf"], 90827)
        self.assertEqual(result["calculation"]["federal_taxable_income_chf"], 90067)
        self.assertEqual(result["calculation"]["salary_withholding_chf"], 7400.75)
        self.assertAlmostEqual(result["calculation"]["settlement_balance_chf"],
                               result["calculation"]["total_tax_chf"] - 7400.75, places=2)
        with zipfile.ZipFile(result["path"]) as archive:
            manifest = json.loads(archive.read("evidence.json"))
            self.assertEqual({item["person"] for item in manifest["evidence"]}, {"primary", "spouse"})
            self.assertIn("CHF 7,400.75", archive.read("joint_dossier_2027.md").decode())

    def test_unknown_withholding_is_not_presented_as_a_final_balance(self):
        scan = parse_documents.scan_joint_documents(2027)
        self.assertIn("review_token", scan)
        user_profile.confirm_joint_filing(2027, self.reviewed(withheld_spouse=None), scan["review_token"])
        result = generate_deliverables.generate_joint_dossier(2027)
        self.assertIsNone(result["calculation"]["salary_withholding_chf"])
        self.assertIsNone(result["calculation"]["settlement_balance_chf"])

    def test_zero_withholding_is_confirmed_and_keeps_the_other_spouses_credit(self):
        scan = parse_documents.scan_joint_documents(2027)
        data = self.reviewed(withheld_spouse=0)
        data["primary"]["salary_withholding_chf"] = 60000
        user_profile.confirm_joint_filing(2027, data, scan["review_token"])
        calculation = generate_deliverables.generate_joint_dossier(2027)["calculation"]
        self.assertEqual(calculation["salary_withholding_chf"], 60000)
        self.assertAlmostEqual(calculation["settlement_balance_chf"], calculation["total_tax_chf"] - 60000)
        self.assertLess(calculation["settlement_balance_chf"], 0)

    def test_other_year_archive_and_prior_3a_gap_are_not_current_regular_contributions(self):
        self.put("primary", "prior.txt", "Säule 3a 2026\nEinzahlung: 7258.00", folder_year=2026)
        self.put("spouse", "buyback.txt", "Säule 3a 2027\nNachträglicher Einkauf 2026\nEinzahlung: 7258.00")
        self.put("spouse", "regular.txt", "Säule 3a 2027\nEinzahlung: 2000.00")
        scan = parse_documents.scan_joint_documents(2027)
        self.assertIsNone(scan["suggested"]["primary"]["pillar_3a_chf"])
        self.assertIsNone(scan["suggested"]["spouse"]["pillar_3a_chf"])
        self.assertEqual({item["file"]: item["status"] for item in scan["evidence"]}, {
            "spouse/buyback.txt": "review", "spouse/regular.txt": "parsed",
        })

    def test_reconciliation_rejects_negative_withholding_and_requires_notes_for_a_discrepancy(self):
        self.salary("primary", "Alex", 92000, 5000.25)
        scan = parse_documents.scan_joint_documents(2027)
        data = self.reviewed(withheld_spouse=-500)
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            user_profile.confirm_joint_filing(2027, data, scan["review_token"])
        data["spouse"]["salary_withholding_chf"] = 0
        data["primary"]["salary_withholding_chf"] = 4800
        with self.assertRaisesRegex(ValueError, "review_notes"):
            user_profile.confirm_joint_filing(2027, data, scan["review_token"])
        data["primary"]["review_notes"] = "Corrected by the employer after the initial scan."
        user_profile.confirm_joint_filing(2027, data, scan["review_token"])
        self.assertEqual(generate_deliverables.generate_joint_dossier(2027)["calculation"]["salary_withholding_chf"], 4800)

    def test_rejects_incomplete_reviews_and_unsupported_tax_years(self):
        with self.assertRaisesRegex(ValueError, "2027"):
            parse_documents.scan_joint_documents(2026)
        with self.assertRaisesRegex(ValueError, "confirm"):
            generate_deliverables.generate_joint_dossier(2027)
        token = parse_documents.scan_joint_documents(2027)["review_token"]
        with self.assertRaisesRegex(ValueError, "Swiss canton"):
            user_profile.confirm_joint_filing(2027, {**self.reviewed(), "canton": "XX"}, token)
        data = self.reviewed()
        data["spouse"].pop("salary_withholding_chf")
        with self.assertRaisesRegex(ValueError, "salary_withholding_chf"):
            user_profile.confirm_joint_filing(2027, data, token)
        data["spouse"]["salary_withholding_chf"] = None
        data["spouse"].pop("net_earned_income_chf")
        with self.assertRaisesRegex(ValueError, "net_earned_income_chf"):
            user_profile.confirm_joint_filing(2027, data, token)

    def test_a_non_city_municipality_uses_the_confirmed_multiplier_at_full_precision(self):
        token = parse_documents.scan_joint_documents(2027)["review_token"]
        data = {**self.reviewed(), "commune": "Example municipality"}
        with self.assertRaisesRegex(ValueError, "municipality_multiplier"):
            user_profile.confirm_joint_filing(2027, data, token)
        data["municipality_multiplier"] = 1.543
        user_profile.confirm_joint_filing(2027, data, token)
        self.assertEqual(user_profile.read_joint_filing(2027)["municipality_multiplier"], 1.543)

    def test_new_evidence_requires_reconfirmation_and_shared_copy_cannot_be_counted(self):
        self.salary("primary", "Alex", 92000, 5000.25)
        scan = parse_documents.scan_joint_documents(2027)
        self.assertIn("review_token", scan)
        user_profile.confirm_joint_filing(2027, self.reviewed(), scan["review_token"])
        self.salary("spouse", "Alex", 92000, 5000.25)
        with self.assertRaisesRegex(ValueError, "review"):
            generate_deliverables.generate_joint_dossier(2027)
        scan = parse_documents.scan_joint_documents(2027)
        self.assertTrue(any(item["status"] == "owner_conflict" for item in scan["evidence"]))
        with self.assertRaisesRegex(ValueError, "owner"):
            user_profile.confirm_joint_filing(2027, self.reviewed(), scan["review_token"])

    def test_filing_cli_from_an_installed_skill(self):
        scripts = self.root / "scripts"
        shutil.copytree(Path(__file__).parent, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        self.salary("primary", "Alex", 92000, 5000.25)
        self.salary("spouse", "Sam", 30000, 2400.50)

        def invoke(script, *args, stdin=None):
            output = subprocess.run(
                [sys.executable, "-B", str(scripts / script), *args], cwd=self.root,
                input=stdin, capture_output=True, text=True, check=True,
            )
            return json.loads(output.stdout)

        review = invoke("parse_documents.py", "scan-joint", "2027")
        invoke("user_profile.py", "confirm-joint", "2027", review["review_token"], "-",
               stdin=json.dumps(self.reviewed()))
        result = invoke("generate_deliverables.py", "generate", "joint_dossier", "2027")
        self.assertEqual(result["calculation"]["salary_withholding_chf"], 7400.75)
        self.assertTrue((self.root / "user" / "reports" / "2027" / "joint_dossier_2027.zip").is_file())

    def mixed(self, *, simultaneous=False):
        data = self.reviewed()
        data["primary"] = {"pillar_3a_chf": 16000, "activities": [
            {"id": "job", "kind": "employment", "start": "2027-01-01",
             "end": "2027-12-31" if simultaneous else "2027-06-30", "has_pension_fund": True,
             "net_salary_chf": 50000, "salary_withholding_chf": 2000.25, "payroll_ahv_chf": 3000},
            {"id": "shop", "kind": "self_employment", "start": "2027-07-01", "end": "2027-12-31",
             "closing_date": "2027-12-31", "has_pension_fund": False, "book_profit_chf": 39000,
             "personal_ahv_chf": 5000, "ahv_in_book_profit": False, "pillar_3a_in_book_profit_chf": 6000},
        ], "pillar_3a_contributions": [
            {"date": "2027-04-01", "amount_chf": 7000},
            {"date": "2027-10-01", "amount_chf": 9000},
        ]}
        return data

    def export(self, data):
        token = parse_documents.scan_joint_documents(2027)["review_token"]
        user_profile.confirm_joint_filing(2027, data, token)
        return generate_deliverables.generate_joint_dossier(2027)

    def test_midyear_switch_uses_each_3a_period_and_counts_ahv_and_withholding_once(self):
        data = self.mixed()
        result = self.export(data)
        primary = result["members"]["primary"]
        self.assertEqual(primary["self_employment_income_chf"], 40000)
        self.assertEqual(primary["pillar_3a_allowed_chf"], 15000)
        calc = result["calculation"]
        self.assertEqual(calc["gross_income_chf"], 120000)
        self.assertEqual(calc["salary_withholding_chf"], 4400.75)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 4400.75)
        with zipfile.ZipFile(result["path"]) as archive:
            manifest = json.loads(archive.read("evidence.json"))
            self.assertEqual(manifest["members"]["primary"]["activities"][1]["id"], "shop")
            self.assertIn("AHV", archive.read("joint_dossier_2027.md").decode())
        business = data["primary"]["activities"][1]
        business.update(book_profit_chf=34000, ahv_in_book_profit=True)
        self.assertEqual(self.export(data)["calculation"], calc)
        data["primary"]["salary_withholding_chf"] = 2000.25
        with self.assertRaisesRegex(ValueError, "salary_withholding_chf"):
            self.export(data)

    def test_simultaneous_activities_have_one_small_cap_and_keep_signed_loss(self):
        data = self.mixed(simultaneous=True)
        data["primary"]["activities"][1].update(book_profit_chf=-9000, pillar_3a_in_book_profit_chf=0)
        result = self.export(data)
        self.assertEqual(result["members"]["primary"]["pillar_3a_allowed_chf"], 7373)
        self.assertEqual(result["members"]["primary"]["self_employment_income_chf"], -14000)
        self.assertEqual(result["calculation"]["gross_income_chf"], 66000)

    def test_rejects_cross_year_business_evidence_and_reused_evidence(self):
        data = self.mixed()
        business = data["primary"]["activities"][1]
        business["evidence_files"] = ["primary/old.txt"]
        self.put("primary", "old.txt", "Jahresabschluss\nAbschluss per 31.12.2026\nErstellt 02.02.2028")
        self.put("primary", "new.txt", "Jahresabschluss\n01.07.2026 bis 31.12.2027\nErstellt 02.02.2028")
        with self.assertRaisesRegex(ValueError, "evidence"):
            self.export(data)
        business["evidence_files"] = ["primary/new.txt"]
        self.assertEqual(self.export(data)["members"]["primary"]["activities"][1]["closing_date"], "2027-12-31")
        data["primary"]["activities"].append({**business, "id": "copy"})
        with self.assertRaisesRegex(ValueError, "evidence"):
            self.export(data)

    def test_zurich_uses_reviewed_local_bases_and_other_cantons_can_complete_once(self):
        data = {**self.mixed(), "canton": "ZH", "commune": "Zürich", "municipality_multiplier": 1.19,
                "zurich_taxable_income_chf": 100099, "zurich_taxable_wealth_chf": 200999}
        calc = self.export(data)["calculation"]
        self.assertEqual(calc["cantonal_tax_chf"], 4505.85)
        self.assertEqual(calc["communal_tax_chf"], 5644.15)
        self.assertEqual(calc["wealth_tax_chf"], 40.70)
        self.assertAlmostEqual(calc["settlement_balance_chf"], calc["total_tax_chf"] - 4400.75)
        for key in ("municipality_multiplier", "zurich_taxable_income_chf", "zurich_taxable_wealth_chf"):
            del data[key]
        data.update(canton="VD", commune="Lausanne")
        pending = self.export(data)["calculation"]
        self.assertEqual(pending["federal_tax_chf"], calc["federal_tax_chf"])
        self.assertIsNone(pending["settlement_balance_chf"])
        data["confirmed_local_tax"] = {"tax_year": 2026, "before_withholding_chf": 10000, "source": "Cantonal calculator"}
        with self.assertRaisesRegex(ValueError, "tax year 2027"):
            self.export(data)
        data["confirmed_local_tax"]["tax_year"] = 2027
        confirmed = self.export(data)["calculation"]
        self.assertAlmostEqual(confirmed["settlement_balance_chf"], calc["federal_tax_chf"] + 10000 - 4400.75)

    def test_no_pension_uses_confirmed_ahv_eligible_wages_and_corrected_business_result(self):
        data = self.mixed(simultaneous=True)
        job = data["primary"]["activities"][0]
        job["has_pension_fund"] = False
        with self.assertRaisesRegex(ValueError, "ahv_eligible_income_chf"):
            self.export(data)
        job["ahv_eligible_income_chf"] = 57000
        member = self.export(data)["members"]["primary"]
        self.assertEqual(member["pillar_3a_limit_chf"], 19400)
        self.assertEqual(member["pillar_3a_allowed_chf"], 16000)

    def test_pure_self_employment_and_unknown_withholding_on_a_separate_job(self):
        data = self.mixed()
        member = data["primary"]
        member["activities"].pop(0)
        member["pillar_3a_contributions"].pop(0)
        member["pillar_3a_chf"] = 9000
        result = self.export(data)
        self.assertEqual(result["members"]["primary"]["pillar_3a_allowed_chf"], 8000)
        self.assertEqual(result["members"]["primary"]["salary_withholding_chf"], 0)
        self.assertEqual(result["calculation"]["salary_withholding_chf"], 2400.50)
        data = self.mixed()
        data["primary"]["activities"][0]["salary_withholding_chf"] = None
        self.assertIsNone(self.export(data)["calculation"]["settlement_balance_chf"])

    def test_rejects_repeated_3a_payment_and_unallocated_pension_transition(self):
        data = self.mixed()
        primary = data["primary"]
        primary["pillar_3a_contributions"].append(primary["pillar_3a_contributions"][0])
        primary["pillar_3a_chf"] = 23000
        with self.assertRaisesRegex(ValueError, "Duplicate 3a"):
            self.export(data)
        primary["pillar_3a_contributions"].pop()
        primary["pillar_3a_chf"] = 16000
        primary["activities"][1]["start"] = "2027-06-01"
        with self.assertRaisesRegex(ValueError, "Split the self-employment period"):
            self.export(data)

    def test_only_confirmed_prior_losses_are_applied_and_never_change_3a_base(self):
        data = self.mixed()
        baseline = self.export(data)
        business = data["primary"]["activities"][1]
        prior = {"origin_year": 2026, "federal_applied_chf": 1500, "bern_applied_chf": 900,
                 "reference": "Confirmed 2027 loss reconciliation, line 1"}
        business["prior_losses"] = [prior]
        result = self.export(data)
        self.assertEqual(result["members"]["primary"]["pillar_3a_allowed_chf"], 15000)
        self.assertEqual(result["calculation"]["federal_taxable_income_chf"],
                         baseline["calculation"]["federal_taxable_income_chf"] - 1500)
        self.assertEqual(result["calculation"]["taxable_income_chf"], baseline["calculation"]["taxable_income_chf"] - 900)
        business["prior_losses"].append(prior)
        with self.assertRaisesRegex(ValueError, "Duplicate prior loss"):
            self.export(data)
        business["prior_losses"].pop()
        prior["origin_year"] = 2019
        with self.assertRaisesRegex(ValueError, "seven"):
            self.export(data)

    def test_three_jobs_and_an_ahv_statement_are_reconciled_across_years(self):
        data = self.mixed(simultaneous=True)
        member = data["primary"]
        first, business = member["activities"]
        first.update(end="2027-06-30", net_salary_chf=25000, salary_withholding_chf=1000,
                     evidence_files=["primary/job-1.txt"])
        second = {**first, "id": "job-2", "start": "2027-07-01", "end": "2027-12-31",
                  "salary_withholding_chf": 1000.25, "evidence_files": ["primary/job-2.txt"]}
        third = {**second, "id": "job-3", "has_pension_fund": False, "salary_withholding_chf": 900,
                 "evidence_files": ["primary/job-3.txt"]}
        member["activities"].extend([second, third])
        for index, payroll in enumerate((1000, 1000.25, 900), 1):
            self.put("primary", f"job-{index}.txt", f"Lohnausweis 2027\nArbeitgeber: Company {index}\n"
                     f"11. Nettolohn: 25000\n12. Quellensteuerabzug: {payroll}\nAHV-Beiträge\nErstellt: 01.02.2028")
        self.put("primary", "ahv-old.txt", "Ausgleichskasse\nBeitragsjahr 2026\nVerfügt am 03.02.2027")
        self.put("primary", "ahv-new.txt", "Ausgleichskasse\nBeitragsjahr 2027\nVerfügt am 03.02.2028")
        scan = parse_documents.scan_joint_documents(2027)
        self.assertEqual(scan["suggested"]["primary"]["salary_withholding_chf"], 2900.25)
        business["evidence_files"] = ["primary/ahv-old.txt"]
        with self.assertRaisesRegex(ValueError, "current-year evidence"):
            self.export(data)
        business["evidence_files"] = ["primary/ahv-new.txt"]
        result = self.export(data)
        self.assertEqual(result["calculation"]["salary_withholding_chf"], 5300.75)
        self.assertEqual(result["members"]["primary"]["pillar_3a_allowed_chf"], 7373)
        self.assertEqual(sum(item["kind"] == "employment" for item in result["members"]["primary"]["activities"]), 3)
