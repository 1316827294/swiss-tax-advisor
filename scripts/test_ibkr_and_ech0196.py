#!/usr/bin/env python3
"""
Unit tests for IBKR CSV parsing, Wertschriftenverzeichnis guide, and eCH-0196 XML generation.
"""

import unittest
import os
import shutil
import tempfile
import json
import xml.etree.ElementTree as ET

import parse_documents
import etax_guide_generator
import ech0196_generator
import user_profile

SAMPLE_IBKR_CSV = """
Statement,Header,Field Name,Field Value
Statement,Data,Account Information,Name,John Doe
Statement,Data,Account Information,Account,U9876543
Statement,Data,Account Information,Base Currency,USD
Open Positions,Header,DataDiscriminator,Asset Category,Currency,Symbol,Description,Quantity,Mult,Cost Price,Cost Basis,Close Price,Value
Open Positions,Data,Summary,Stocks,USD,AAPL,"APPLE INC (US0378331005)",100,1,140.00,14000.00,185.00,18500.00
Open Positions,Data,Summary,Stocks,USD,VT,"VANGUARD TOTAL WORLD STK ETF (US9220427424)",200,1,100.00,20000.00,115.00,23000.00
Open Positions,Data,Summary,Stocks,USD,MSFT,"MICROSOFT CORP (US5949181045)",50,1,280.00,14000.00,420.00,21000.00
Dividends,Header,Currency,Date,Description,Amount
Dividends,Data,USD,2025-03-20,"AAPL(US0378331005) Cash Dividend",24.00
Dividends,Data,USD,2025-06-25,"VT(US9220427424) Cash Dividend",104.00
Dividends,Data,USD,2025-09-18,"MSFT(US5949181045) Cash Dividend",37.50
Dividends,Data,USD,2025-12-22,"AAPL(US0378331005) Cash Dividend",25.00
Withholding Tax,Header,Currency,Date,Description,Amount
Withholding Tax,Data,USD,2025-03-20,"AAPL(US0378331005) - US Tax",-3.60
Withholding Tax,Data,USD,2025-06-25,"VT(US9220427424) - US Tax",-15.60
Withholding Tax,Data,USD,2025-09-18,"MSFT(US5949181045) - US Tax",-5.63
Withholding Tax,Data,USD,2025-12-22,"AAPL(US0378331005) - US Tax",-3.75
Fees,Header,Subtitle,Currency,Date,Description,Amount
Fees,Data,Other Fees,USD,2025-05-01,"Monthly Market Data Fee",-10.00
Fees,Data,Other Fees,USD,2025-11-01,"Account Maintenance Fee",-15.00
"""

class TestIbkrAndEch0196(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_docs_dir = parse_documents.DOCS_DIR
        self.orig_user_dir = user_profile.USER_DIR
        self.orig_profile_path = user_profile.PROFILE_PATH
        self.orig_reports_dir = user_profile.REPORTS_DIR

        parse_documents.DOCS_DIR = os.path.join(self.test_dir, "documents")
        user_profile.USER_DIR = os.path.join(self.test_dir, "user")
        user_profile.PROFILE_PATH = os.path.join(user_profile.USER_DIR, "profile.json")
        user_profile.REPORTS_DIR = os.path.join(user_profile.USER_DIR, "reports")

        os.makedirs(parse_documents.DOCS_DIR, exist_ok=True)
        os.makedirs(user_profile.USER_DIR, exist_ok=True)

    def tearDown(self):
        parse_documents.DOCS_DIR = self.orig_docs_dir
        user_profile.USER_DIR = self.orig_user_dir
        user_profile.PROFILE_PATH = self.orig_profile_path
        user_profile.REPORTS_DIR = self.orig_reports_dir
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_phase1_ibkr_csv_parsing(self):
        """Phase 1: Parse IBKR CSV to extract portfolio, dividends, DA-1 tax, fees."""
        res = parse_documents.parse_ibkr_csv(SAMPLE_IBKR_CSV, usd_chf_rate=0.90)
        self.assertTrue(res["is_ibkr"])
        self.assertEqual(res["account_id"], "U9876543")
        self.assertEqual(res["positions_count"], 3)

        # Total Value USD: 18500 + 23000 + 21000 = 62500 USD * 0.90 = 56250 CHF
        self.assertAlmostEqual(res["securities_value_chf"], 56250.0, places=2)

        # Total Dividends USD: 24 + 104 + 37.5 + 25 = 190.50 USD * 0.90 = 171.45 CHF
        self.assertAlmostEqual(res["dividend_income_chf"], 171.45, places=2)

        # Total US Withholding Tax: 3.60 + 15.60 + 5.63 + 3.75 = 28.58 USD * 0.90 = 25.72 CHF
        self.assertAlmostEqual(res["us_withholding_tax_chf"], 25.72, places=2)
        self.assertAlmostEqual(res["da1_tax_credit_chf"], 25.72, places=2)

        # Total Custody / Account Fees: 10 + 15 = 25 USD * 0.90 = 22.50 CHF
        self.assertAlmostEqual(res["depotgebuehren_chf"], 22.50, places=2)

        # Check ISIN extraction
        isins = [p["isin"] for p in res["positions"]]
        self.assertIn("US0378331005", isins)
        self.assertIn("US9220427424", isins)

    def test_phase2_etax_guide_securities_section(self):
        """Phase 2: Verify Wertschriftenverzeichnis & DA-1 section appears in etax guide."""
        user_profile.cmd_set("profile", {
            "personal": {"name": "Test User"},
            "address": {"canton": "ZH", "commune": "Zürich"}
        })
        user_profile.cmd_set("tax", {
            "income": {"gross_chf": 150000.0},
            "wealth": {
                "securities_details": {
                    "broker": "Interactive Brokers (IBKR)",
                    "account_id": "U9876543",
                    "securities_value_chf": 56250.0,
                    "dividend_income_chf": 171.45,
                    "us_withholding_tax_chf": 25.72,
                    "da1_tax_credit_chf": 25.72,
                    "depotgebuehren_chf": 22.50,
                    "positions": [
                        {"symbol": "AAPL", "name": "APPLE INC", "isin": "US0378331005", "quantity": 100, "value_chf": 16650.0}
                    ]
                }
            }
        }, 2025)

        guide = etax_guide_generator.generate_etax_guide(2025)
        md = guide["guide_markdown"]
        self.assertIn("Wertschriftenverzeichnis & DA-1", md)
        self.assertIn("U9876543", md)
        self.assertIn("US0378331005", md)
        self.assertIn("CHF 56,250.00", md)
        self.assertIn("Formular DA-1 / R-US 164", md)
        self.assertIn("CHF 25.72", md)

    def test_phase3_ech0196_xml_and_barcode(self):
        """Phase 3: Generate valid eCH-0196 XML and PDF417 barcode payload."""
        sec_data = {
            "broker": "Interactive Brokers LLC",
            "account_id": "U9876543",
            "base_currency": "USD",
            "securities_value_chf": 56250.0,
            "dividend_income_chf": 171.45,
            "us_withholding_tax_chf": 25.72,
            "da1_tax_credit_chf": 25.72,
            "depotgebuehren_chf": 22.50,
            "positions": [
                {"symbol": "AAPL", "name": "APPLE INC", "isin": "US0378331005", "quantity": 100, "close_price": 185.0, "value_chf": 16650.0}
            ]
        }
        res = ech0196_generator.generate_ech0196_deliverables(2025, output_dir=os.path.join(self.test_dir, "reports"))
        self.assertEqual(res["status"], "SUCCESS")
        self.assertTrue(os.path.exists(res["xml_path"]))
        self.assertTrue(os.path.exists(res["report_path"]))

        # Validate XML structure
        tree = ET.parse(res["xml_path"])
        root = tree.getroot()
        self.assertTrue(root.tag.endswith("eTaxStatement"))
        self.assertEqual(root.attrib.get("version"), "2.1")

        # Check totals in XML
        total_val = root.find(".//{*}totalSecuritiesValueCHF")
        self.assertIsNotNone(total_val)
        self.assertEqual(total_val.text, "56250.00")

        # Check barcode payload
        b_meta = res["barcode_meta"]
        self.assertIn("ECH0196|2.1|IBKR", b_meta["barcode_content"])
        self.assertIn("SIG:", b_meta["barcode_content"])
        self.assertTrue(len(b_meta["base64_payload"]) > 20)

if __name__ == "__main__":
    unittest.main()
