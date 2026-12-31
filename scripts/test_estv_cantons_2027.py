import unittest
from unittest.mock import patch

from joint_cantons import CANTONS, review_local_inputs, settle_filing


class TestEstvCantons2027(unittest.TestCase):
    def review(self):
        data = {
            "tax_year": 2027, "canton": "VD", "commune": "Lausanne", "civil_status": "MARRIED",
            "children_count": 1, "local_taxable_income_chf": 100000, "local_taxable_wealth_chf": 150000,
            "estv_calculation": {"location_id": 100012001, "children_ages": [8], "confessions": ["none", "none"]},
        }
        return {**data, **review_local_inputs(data, 2027)}

    def settlement(self, review, paid=1000):
        return settle_filing(review, {"gross_income_chf": 150000, "federal_tax_chf": 2500},
                             paid, [], external_local=True)

    def test_unpublished_year_never_requests_or_returns_tax_amounts(self):
        with patch("estv_local_tax._request", return_value={"MinYear": 2010, "MaxYear": 2026}) as request:
            result = self.settlement(self.review())
        request.assert_called_once_with("API_getTaxYearRange", {"Calculator": 1})
        self.assertIsNone(result["settlement_balance_chf"])
        self.assertEqual(result["federal_tax_chf"], 2500)
        self.assertIn("2027", result["local_tax_pending_reason"])

    def test_estv_tax_is_used_once_for_both_filing_statuses(self):
        official = {
            "Location": {"TaxLocationID": 100012001, "Canton": "VD", "BfsName": "Lausanne"},
            "IncomeTaxFed": 0, "IncomeTaxCanton": 10000, "IncomeTaxCity": 5000,
            "FortuneTaxCanton": 100, "FortuneTaxCity": 50, "IncomeTaxChurch": 30,
            "FortuneTaxChurch": 10, "PersonalTax": 20, "TaxCredit": 0, "TotalTax": 15210, "TotalNetTax": 15210,
        }
        for status, confessions, relationship in (("MARRIED", ["none", "none"], 2), ("SINGLE", ["none"], 1)):
            with self.subTest(status=status):
                review = self.review()
                review["civil_status"] = status
                review["estv_calculation"]["confessions"] = confessions
                with patch("estv_local_tax._request", side_effect=[{"MinYear": 2010, "MaxYear": 2027}, official]) as request:
                    result = self.settlement(review)
                self.assertEqual(result["settlement_balance_chf"], 16710)
                payload = request.call_args.args[1]
                self.assertEqual(payload["Relationship"], relationship)
                self.assertEqual(payload["TaxableIncomeFed"], 0)
                self.assertNotIn("salary_withholding_chf", payload)

    def test_offline_conflicts_and_invalid_family_inputs_fail_safely(self):
        review = self.review()
        with patch("estv_local_tax._request", side_effect=OSError("offline")):
            self.assertIsNone(self.settlement(review)["settlement_balance_chf"])
        with self.assertRaisesRegex(ValueError, "ESTV"):
            review_local_inputs({**review, "confirmed_local_tax": {}}, 2027)
        review["estv_calculation"]["children_ages"] = []
        with self.assertRaisesRegex(ValueError, "children_ages"):
            review_local_inputs(review, 2027)

    def test_all_cantons_accept_estv_and_totals_without_opt_in_stay_local(self):
        self.assertEqual(len(CANTONS), 26)
        with patch("estv_local_tax._request") as request:
            for canton in CANTONS:
                with self.subTest(canton=canton):
                    review = {**self.review(), "canton": canton}
                    self.assertEqual(review_local_inputs(review, 2027)["estv_calculation"]["location_id"], 100012001)
                    result = self.settlement({"tax_year": 2027, "canton": canton, "confirmed_local_tax": {
                        "before_withholding_chf": 7000, "source": "Cantonal assessment"}})
                    self.assertEqual(result["settlement_balance_chf"], 8500)
        request.assert_not_called()

    def test_mismatched_location_is_held_for_review(self):
        with patch("estv_local_tax._request", side_effect=[
            {"MinYear": 2010, "MaxYear": 2027},
            {"Location": {"TaxLocationID": 100012001, "Canton": "GE", "BfsName": "Genève"}},
        ]):
            result = self.settlement(self.review())
        self.assertIsNone(result["total_tax_chf"])
        self.assertIn("Gemeinde", result["local_tax_pending_reason"])
