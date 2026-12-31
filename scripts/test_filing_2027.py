import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import parse_documents
import generate_deliverables
import swiss_tax_math
import user_profile


class TestFiling2027(unittest.TestCase):
    def test_mixed_years_and_duplicate_salary_certificate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docs = root / "documents"
            docs.mkdir()
            prior = "Lohnausweis 2026\nArbeitgeber: Alpha AG\n1. Lohn: 95'000.00\n12. Quellensteuerabzug: 4'500.00"
            current = "Lohnausweis 2027\nArbeitgeber: Alpha AG\n1. Lohn: 98'000.00\n12. Quellensteuerabzug: 5'100.00"
            (docs / "received_2027.txt").write_text(prior)
            (docs / "received_2028.txt").write_text(current)
            (docs / "copy.txt").write_text(current)
            (docs / "foreign_2027.txt").write_text("Steuerwert per 31.12.2027: 50'000.00 CHF\nQuellensteuer USA: 525.00 CHF")
            with patch.multiple(parse_documents, DOCS_DIR=str(docs), CARRYOVERS_PATH=str(root / "carryovers.json")), patch.multiple(
                user_profile, USER_DIR=str(root), PROFILE_PATH=str(root / "profile.json"), REPORTS_DIR=str(root / "reports")
            ):
                parse_documents.scan_documents_folder(2026)
                for _ in range(2):
                    parse_documents.scan_documents_folder(2027)
                prior_data = user_profile.cmd_get("tax", 2026)
                current_data = user_profile.cmd_get("tax", 2027)
                self.assertEqual(prior_data["income"]["gross_chf"], 95000)
                self.assertEqual(prior_data.get("payments", {}).get("salary_withholding_chf"), 4500)
                self.assertEqual(current_data["income"]["gross_chf"], 98000)
                self.assertEqual(current_data.get("payments", {}).get("salary_withholding_chf"), 5100)
                dossier = generate_deliverables.generate_steuerdossier(2027)
                self.assertEqual(dossier["calculation"]["salary_withholding_chf"], 5100)
                self.assertIn("CHF 5,100.00", dossier["content"])

    def test_two_distinct_employers_have_same_year_net_salary_and_withholding_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, net, paid in (("Alpha", "70'000.00", "5000.00"), ("Beta", "30'000.00", "1500.00")):
                (root / f"{name}.txt").write_text(
                    f"Lohnausweis 2027\nArbeitgeber: {name} AG\n11. Nettolohn: {net}\n12. Quellensteuerabzug: {paid}"
                )
            with patch.multiple(parse_documents, DOCS_DIR=str(root), CARRYOVERS_PATH=str(root / "carryovers.json")), patch.multiple(
                user_profile, USER_DIR=str(root / "user"), PROFILE_PATH=str(root / "profile.json"),
            ):
                parse_documents.scan_documents_folder(2027)
                tax = user_profile.cmd_get("tax", 2027)
                self.assertEqual(tax["income"]["net_salary_chf"], 100000)
                self.assertEqual(tax["payments"]["salary_withholding_chf"], 6500)

    def test_federal_and_bern_annual_tariffs_use_official_brackets(self):
        current = swiss_tax_math.calculate_swiss_tax(100000, "BE", tax_year=2027)
        previous = swiss_tax_math.calculate_swiss_tax(100000, "BE", tax_year=2026)
        self.assertEqual(current["federal_tax_chf"], 2667.90)
        self.assertEqual(previous["federal_tax_chf"], 2684.35)
        self.assertLess(current["cantonal_tax_chf"], previous["cantonal_tax_chf"])

    def test_bern_joint_wealth_threshold_changes_between_years(self):
        inputs = {"gross_income_chf": 100000, "canton": "BE", "civil_status": "MARRIED", "net_wealth_chf": 180000}
        self.assertGreater(swiss_tax_math.calculate_swiss_tax(**inputs, tax_year=2026)["wealth_tax_chf"], 0)
        self.assertEqual(swiss_tax_math.calculate_swiss_tax(**inputs, tax_year=2027)["wealth_tax_chf"], 0)

    def test_bern_2027_increases_the_modest_income_deduction(self):
        current = swiss_tax_math.calculate_swiss_tax(20000, "BE", tax_year=2027)
        previous = swiss_tax_math.calculate_swiss_tax(20000, "BE", tax_year=2026)
        self.assertEqual(current["taxable_income_chf"], 12500)
        self.assertEqual(previous["taxable_income_chf"], 13600)

    def test_new_three_a_certificate_amount_is_read(self):
        result = parse_documents.parse_pillar_3a("Säule 3a 2027\nEinzahlung: 36'864.00")
        self.assertEqual(result.get("pillar3a_amount_chf"), 36864)

    def test_same_employer_with_competing_certificates_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for amount in (5000, 5200):
                (root / f"certificate-{amount}.txt").write_text(
                    f"Lohnausweis 2027\nArbeitgeber: Alpha AG\n12. Quellensteuerabzug: {amount}.00"
                )
            with patch.multiple(parse_documents, DOCS_DIR=str(root), CARRYOVERS_PATH=str(root / "carryovers.json")), patch.multiple(
                user_profile, USER_DIR=str(root / "user"), PROFILE_PATH=str(root / "profile.json"),
            ):
                result = parse_documents.scan_documents_folder(2027)
                self.assertTrue(result.get("salary_certificates_need_review"))
                self.assertIsNone(user_profile.cmd_get("tax", 2027)["payments"]["salary_withholding_chf"])

    def test_withholding_credits_final_liability_once(self):
        result = swiss_tax_math.calculate_swiss_tax(
            100000, "BE", deductions={"s4": 7373}, tax_year=2027, salary_withholding_chf=30000
        )
        self.assertEqual(result["itemized_deductions_chf"]["s4"], 7373)
        self.assertEqual(result["taxable_income_chf"], 87327)
        self.assertEqual(result["federal_taxable_income_chf"], 92627)
        self.assertAlmostEqual(result["settlement_balance_chf"], result["total_tax_chf"] - 30000, places=2)
        self.assertLess(result["settlement_balance_chf"], 0)
