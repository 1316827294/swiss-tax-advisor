#!/usr/bin/env python3
"""
parse_documents.py — LLM-facing document ingestion tool for Swiss Tax Advisor.

Scans ./documents/ for Lohnausweis (salary certs), Pillar 3a statements,
bank balance sheets (Saldoausweis), and health insurance summaries.
Extracts official Swiss tax figures and auto-persists them into ./user/tax_YYYY.json.

Usage (invoked silently by the AI agent):
  python3 scripts/parse_documents.py scan [year]
  python3 scripts/parse_documents.py parse-file <path_to_file> [year]
"""

import sys
import os
import re
import json
import csv
import subprocess
import argparse
from hashlib import sha256
from pathlib import Path
from datetime import date
from typing import Dict, Any, List, Optional, Tuple

# ── Dynamic Root & Paths ──────────────────────────────────────────────────────
def find_project_root() -> str:
    cur = os.path.dirname(os.path.abspath(__file__))
    while cur and cur != os.path.dirname(cur):
        if os.path.exists(os.path.join(cur, "SKILL.md")) or os.path.exists(os.path.join(cur, "scripts")):
            return cur
        cur = os.path.dirname(cur)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ROOT_DIR = find_project_root()
DOCS_DIR = os.path.join(ROOT_DIR, "documents")

# Add scripts to path to call user_profile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import user_profile
except ImportError:
    user_profile = None

# ── Document Extractors ────────────────────────────────────────────────────────
def extract_text_from_file(file_path: str) -> str:
    """Extract raw text from PDF, TXT, MD, or CSV."""
    ext = os.path.splitext(file_path)[1].lower()
    
    if ext == ".pdf":
        # 1. Try pdftotext CLI (fast, reliable layout)
        try:
            res = subprocess.run(
                ["pdftotext", "-layout", file_path, "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout
        except Exception:
            pass

        # 2. Try python pypdf if installed
        try:
            import pypdf
            reader = pypdf.PdfReader(file_path)
            text = "\n".join([page.extract_text() or "" for page in reader.pages])
            if text.strip():
                return text
        except Exception:
            pass

        return ""
    else:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        except Exception:
            return ""

def _clean_chf(val_str: str) -> Optional[float]:
    """Parse Swiss CHF numbers, e.g. 110'000.00, 110’000, 110000.50, 7`258."""
    if not val_str:
        return None
    s = re.sub(r"['’`\s]", "", val_str)
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None

# ── Swiss Document Parsers ────────────────────────────────────────────────────
def parse_lohnausweis(text: str) -> Dict[str, Any]:
    """
    Parses Swiss Lohnausweis (Salary Certificate / Certificat de salaire).
    Matches official box numbers, including salary withholding in box 12.
    """
    data = {}
    
    # 1. Box 1: Lohn / Bruttolohn / Salaire brut
    # e.g., "1. Lohn / Salaire: 125'000.00 CHF" or "Ziffer 1: 110000"
    m_gross = re.search(r'(?:1\.|Ziffer\s*1|Ziff\.\s*1|Bruttolohn|Salaire\s*brut)[^\d\n\r]{0,35}?([0-9][0-9\'’`\s]{2,12}(?:\.[0-9]{2})?)', text, re.IGNORECASE)
    if m_gross:
        val = _clean_chf(m_gross.group(1))
        if val and val > 10000:
            data["gross_income_chf"] = val

    # 2. Box 9: Beiträge BVG / 2. Säule
    m_bvg = re.search(r'(?:9\.|Ziffer\s*9|Beitr(?:ä|ae)ge\s*BVG|Cotisations\s*LPP|2\.\s*S(?:ä|ae)ule)[^\d\n\r]{0,35}?([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)', text, re.IGNORECASE)
    if m_bvg:
        val = _clean_chf(m_bvg.group(1))
        if val:
            data["pillar2_bvg_chf"] = val

    if re.search(r"\b(?:Lohnausweis|Certificat de salaire|Certificato di salario)\b", text, re.I):
        net_salary = re.search(
            r"^\s*11\.?\s+(?:Nettolohn|Salaire net|Salario netto)[^\d\n-]*([0-9][0-9'’` .,]*)",
            text, re.I | re.M,
        )
        if net_salary:
            net = _clean_chf(net_salary.group(1).strip())
            if net is not None and net >= 0:
                data["net_salary_chf"] = net
        withholding = re.search(
            r"^\s*12\.?\s+(?:Quellensteuer(?:abzug)?|Retenue de l.impôt à la source|Trattenuta d.imposta alla fonte)[^\d\n-]*(-?[0-9][0-9'’` .,]*)",
            text, re.I | re.M,
        )
        if withholding:
            amount = _clean_chf(withholding.group(1).strip())
            if amount is not None and amount >= 0:
                data["salary_withholding_chf"] = amount

    # 3. Box 13.1 / G: Canteen (Kantine / Repas à la cantine)
    if re.search(r'(?:13\.1|13\s*G|Kantine|canteen|repas\s*de\s*midi|Verbilligte\s*Verpflegung)', text, re.IGNORECASE):
        data["canteen_subsidized"] = True

    # 4. Box 13.2 / 15: Generalabonnement / GA / Firmenwagen
    if re.search(r'(?:Generalabonnement|SBB\s*GA|Gesch(?:ä|ae)ftsauto|voiture\s*de\s*service)', text, re.IGNORECASE):
        if "GA" in text or "Generalabonnement" in text:
            data["employer_provided_ga"] = True
        if "Geschäftsauto" in text or "Firmenwagen" in text:
            data["company_car"] = True

    # 5. Employer Name detection
    m_emp = re.search(r'(?:Arbeitgeber|Employeur|Employer)[\s\:\.]+([^\n\r]{3,40})', text, re.IGNORECASE)
    if m_emp:
        data["employer_name"] = m_emp.group(1).strip()

    return data

def parse_pillar_3a(text: str, *, allow_legacy_amount_fallback: bool = True) -> Dict[str, Any]:
    """Parses Pillar 3a annual contribution statement (Bescheinigung Säule 3a)."""
    data = {}
    is_3a = bool(re.search(r'(?:S(?:ä|ae)ule\s*3a|Pillar\s*3a|3e\s*pilier\s*A|Vorsorgekonto\s*3a)', text, re.IGNORECASE))
    if not is_3a:
        return data

    # Look for contribution amount (e.g. 7'258 or 7056 or any amount)
    m_amt = re.search(r'(?:Einzahlung|Betrag|Contribution|Montant|Total)[\s\:\.A-Za-z]+([0-9\'’`\s]{3,8}(?:\.[0-9]{2})?)', text, re.IGNORECASE)
    if m_amt:
        val = _clean_chf(m_amt.group(1))
        if val is not None and val >= 0:
            data["pillar3a_amount_chf"] = val
    elif allow_legacy_amount_fallback and ("7'258" in text or "7258" in text):
        data["pillar3a_amount_chf"] = 7258.0

    return data

def parse_bank_statement(text: str) -> Dict[str, Any]:
    """Parses Bank Zins- und Saldoausweis per 31.12."""
    data = {}
    is_bank = bool(re.search(r'(?:Zins-\s*und\s*Saldoausweis|Steuerausweis|Relev(?:é|e)\s*fiscal|Saldo\s*per\s*31|UBS|Credit\s*Suisse|PostFinance|Raiffeisen|ZKB|Kantonalbank)', text, re.IGNORECASE))
    if not is_bank:
        return data

    m_bal = re.search(r'(?:Saldo\s*per\s*31\.12|Schlusssaldo|Guthaben\s*per\s*31|Solde\s*au\s*31\.12)[\s\:\.A-Za-z]+([0-9\'’`\s]{2,12}(?:\.[0-9]{2})?)', text, re.IGNORECASE)
    if m_bal:
        val = _clean_chf(m_bal.group(1))
        if val is not None:
            data["bank_balance_31dec_chf"] = val

    return data

def parse_ibkr_csv(text: str, usd_chf_rate: float = 0.90) -> Dict[str, Any]:
    """
    Structured parser for Interactive Brokers (IBKR) Activity Statement CSV.
    Extracts:
      1. Account ID (e.g. U1234567) and Base Currency
      2. Open Positions per 31.12 (Symbol, ISIN, Quantity, Close Price, Market Value)
      3. Dividends (Gross Dividend Income)
      4. US Withholding Tax (15% eligible for Swiss Formular DA-1 credit)
      5. Fees (Custody / Market Data / Account Fees deductible under Art. 32 DBG)
    """
    if "Open Positions" not in text and "Statement,Data,Account Information" not in text and "Interactive Brokers" not in text:
        return {}

    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    reader = csv.reader(lines)
    
    account_id = "IBKR_ACCOUNT"
    base_currency = "USD"
    positions = []
    total_val_usd = 0.0
    total_div_usd = 0.0
    total_us_tax_usd = 0.0
    total_fees_usd = 0.0

    header_indices: Dict[str, Dict[str, int]] = {}

    for row in reader:
        if not row:
            continue
        sec = row[0].strip()
        rec_type = row[1].strip() if len(row) > 1 else ""

        # Account Info
        if sec == "Statement" and rec_type == "Data":
            if len(row) >= 5 and row[2].strip() == "Account Information":
                key = row[3].strip()
                val = row[4].strip()
                if key == "Account":
                    account_id = val
                elif key == "Base Currency":
                    base_currency = val

        # Open Positions Header
        elif sec == "Open Positions" and rec_type == "Header":
            header_indices["Open Positions"] = {col.strip(): idx for idx, col in enumerate(row)}

        # Open Positions Data
        elif sec == "Open Positions" and rec_type == "Data":
            cols = header_indices.get("Open Positions", {})
            try:
                sym_idx = cols.get("Symbol")
                desc_idx = cols.get("Description")
                qty_idx = cols.get("Quantity")
                price_idx = cols.get("Close Price")
                val_idx = cols.get("Value")
                curr_idx = cols.get("Currency")

                symbol = row[sym_idx] if sym_idx is not None and sym_idx < len(row) else ""
                desc = row[desc_idx] if desc_idx is not None and desc_idx < len(row) else symbol
                qty_str = row[qty_idx] if qty_idx is not None and qty_idx < len(row) else "0"
                price_str = row[price_idx] if price_idx is not None and price_idx < len(row) else "0"
                val_str = row[val_idx] if val_idx is not None and val_idx < len(row) else "0"
                curr = row[curr_idx] if curr_idx is not None and curr_idx < len(row) else base_currency

                # Fallback column heuristics if header column names varied
                if not symbol and len(row) >= 13:
                    symbol = row[5]
                    desc = row[6]
                    qty_str = row[7]
                    price_str = row[11]
                    val_str = row[12]

                qty = float(qty_str.replace(",", "").replace("'", "").strip() or 0)
                price = float(price_str.replace(",", "").replace("'", "").strip() or 0)
                val = float(val_str.replace(",", "").replace("'", "").strip() or 0)

                if symbol and qty > 0 and val > 0:
                    isin_m = re.search(r'([A-Z]{2}[A-Z0-9]{9}[0-9])', desc)
                    isin = isin_m.group(1) if isin_m else f"US_{symbol}"
                    pos_val_chf = round(val * usd_chf_rate, 2)
                    positions.append({
                        "symbol": symbol,
                        "name": desc,
                        "isin": isin,
                        "currency": curr,
                        "quantity": qty,
                        "close_price": price,
                        "value_usd": val,
                        "value_chf": pos_val_chf,
                    })
                    total_val_usd += val
            except Exception:
                pass

        # Dividends
        elif sec == "Dividends" and rec_type == "Data":
            try:
                amt_str = row[-1]
                amt = float(amt_str.replace(",", "").replace("'", "").strip() or 0)
                if amt > 0:
                    total_div_usd += amt
            except Exception:
                pass

        # Withholding Tax
        elif sec == "Withholding Tax" and rec_type == "Data":
            try:
                amt_str = row[-1]
                amt = abs(float(amt_str.replace(",", "").replace("'", "").strip() or 0))
                total_us_tax_usd += amt
            except Exception:
                pass

        # Fees
        elif sec == "Fees" and rec_type == "Data":
            try:
                amt_str = row[-1]
                amt = abs(float(amt_str.replace(",", "").replace("'", "").strip() or 0))
                total_fees_usd += amt
            except Exception:
                pass

    if not positions and total_div_usd == 0 and total_val_usd == 0:
        return {}

    total_val_chf = round(total_val_usd * usd_chf_rate, 2)
    total_div_chf = round(total_div_usd * usd_chf_rate, 2)
    total_us_tax_chf = round(total_us_tax_usd * usd_chf_rate, 2)
    total_fees_chf = round(total_fees_usd * usd_chf_rate, 2)

    return {
        "is_ibkr": True,
        "broker": "Interactive Brokers (IBKR)",
        "account_id": account_id,
        "base_currency": base_currency,
        "usd_chf_rate": usd_chf_rate,
        "securities_value_chf": total_val_chf,
        "dividend_income_chf": total_div_chf,
        "us_withholding_tax_chf": total_us_tax_chf,
        "da1_tax_credit_chf": total_us_tax_chf,
        "depotgebuehren_chf": total_fees_chf,
        "positions": positions,
        "positions_count": len(positions)
    }

def parse_broker_statement(text: str) -> Dict[str, Any]:
    """
    Parses Swiss/International Broker Statements (eSteuerausweis / Depotauszug / IBKR CSV).
    Supports Swissquote, IBKR (Interactive Brokers), UBS, Degiro, Saxo Bank.
    Extracts 31.12 portfolio market value, gross dividends, US withholding tax (for DA-1),
    and custody fees (Wertschriftenverwaltungskosten / Depotgebühren).
    """
    # 1. Try structured IBKR CSV parser first
    ibkr = parse_ibkr_csv(text)
    if ibkr:
        return ibkr

    data = {}
    is_broker = bool(re.search(
        r'(?:eSteuerausweis|Steuerausweis|Depotauszug|Depotbestand|Wertschriftenverzeichnis|'
        r'Interactive\s*Brokers|IBKR|Swissquote|Degiro|Saxo|Relev(?:é|e)\s*fiscal|Portefeuille|'
        r'Securities\s*Summary)', text, re.IGNORECASE
    ))
    if not is_broker:
        return data

    # 1. Total Portfolio Market Value per 31.12 (Steuerwert / Kurswert)
    m_val = re.search(
        r'(?:Steuerwert|Depotwert|Kurswert|Portfolio\s*Value|Total\s*Wertschriften|'
        r'Depotbestand|Solde\s*titres)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{2,12}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_val:
        val = _clean_chf(m_val.group(1))
        if val is not None:
            data["securities_value_chf"] = val

    # 2. Gross Dividends / Ertrag
    m_div = re.search(
        r'(?:Bruttoertrag|Dividenden|Ertrag|Total\s*Dividends|Revenus\s*bruts)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{1,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_div:
        val = _clean_chf(m_div.group(1))
        if val is not None:
            data["dividend_income_chf"] = val

    # 3. US / Foreign Withholding Tax for Form DA-1 reclaim
    m_us_tax = re.search(
        r'(?:US\s*Withholding|Quellensteuer\s*USA|Retenue\s*(?:US|USA)|Non-Recoverable\s*US\s*Tax|DA-1)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{1,8}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_us_tax:
        val = _clean_chf(m_us_tax.group(1))
        if val is not None:
            data["us_withholding_tax_chf"] = val

    # 4. Custody fees / Depotgebühren (100% tax deductible under Art. 32 DBG)
    m_depot = re.search(
        r'(?:Depotgeb(?:ü|ue)hren|Verwaltungsgeb(?:ü|ue)hren|Custody\s*Fees|Frais\s*de\s*garde)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{1,8}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_depot:
        val = _clean_chf(m_depot.group(1))
        if val is not None:
            data["depotgebuehren_chf"] = val

    return data

def parse_renovation_invoice(text: str) -> Dict[str, Any]:
    """
    Parses property renovation and maintenance bills (Handwerkerrechnungen / Liegenschaftsunterhalt).
    Classifies under Swiss tax law (DBG Art. 32 Abs. 2):
      - Werterhaltend (Value-preserving): 100% deductible in tax year
      - Energiesparmassnahmen (Energy-saving): 100% deductible + multi-year carryover
      - Wertvermehrend (Value-adding): Non-deductible for income tax (saved for real estate capital gains)
    """
    data = {}
    is_reno = bool(re.search(
        r'(?:Handwerker|Renovation|Sanierung|Maler|Baurechnung|Elektro|Sanit(?:ä|ae)r|'
        r'Heizung|Solar|Photovoltaik|Liegenschaftsunterhalt|Umbau|Reparatur)',
        text, re.IGNORECASE
    ))
    if not is_reno:
        return data

    # 1. Total Invoice Amount
    m_tot = re.search(
        r'(?:Rechnungsbetrag|Endbetrag|Totalbetrag|Total\s*CHF|Montant\s*total)[\s\:\.A-Za-z]+([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    total_val = _clean_chf(m_tot.group(1)) if m_tot else None

    # Fallback to looking for standard CHF amount
    if not total_val:
        m_chf = re.findall(r'(?:CHF|Fr\.)\s*([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)', text)
        if m_chf:
            parsed_chfs = [_clean_chf(x) for x in m_chf if _clean_chf(x)]
            if parsed_chfs:
                total_val = max(parsed_chfs)

    if not total_val:
        return data

    # 2. Heuristic Categorization
    is_energy = bool(re.search(r'(?:Solar|Photovoltaik|W(?:ä|ae)rmepumpe|Isolation|D(?:ä|ae)mmung|Energiespar|Fensterersatz|Zweifach|Dreifachverglasung)', text, re.IGNORECASE))
    is_value_adding = bool(re.search(r'(?:Neubau|Anbau|Schwimmbad|Pool|Wintergarten|Sauna|Aufstockung)', text, re.IGNORECASE))

    if is_energy:
        category = "ENERGIEMASSNAHME" # 100% deductible + carryover
        tax_deductible = True
    elif is_value_adding:
        category = "WERTVERMEHREND"   # Not deductible for income tax
        tax_deductible = False
    else:
        category = "WERTERHALTEND"    # Standard 100% deductible
        tax_deductible = True

    data["total_amount_chf"] = total_val
    data["category"] = category
    data["tax_deductible"] = tax_deductible
    data["deductible_amount_chf"] = total_val if tax_deductible else 0.0

    return data

def parse_pensionskassen_ausweis(text: str) -> Dict[str, Any]:
    """
    Parses Swiss 2nd Pillar Pension Certificate (Pensionskassenausweis / Vorsorgeausweis).
    Extracts maximal voluntary buyback capacity (Einkaufspotenzial) and current retirement assets (Altersguthaben).
    Crucial for high earners: Einkauf is 1:1 tax-deductible, but has a statutory 3-year capital withdrawal lockup.
    """
    data = {}
    is_pk = bool(re.search(
        r'(?:Pensionskasse|Vorsorgeausweis|Pensionskassenausweis|PK-Ausweis|BVG-Ausweis|'
        r'Certificat\s*de\s*pr(?:é|e)voyance|Avoir\s*LPP|BVG\s*Beitr(?:ä|ae)ge)', text, re.IGNORECASE
    ))
    if not is_pk:
        return data

    # 1. Maximal possible buyback (Einkaufspotenzial / Rachat maximum possible)
    m_buy = re.search(
        r'(?:Maximal\s*m(?:ö|oe)glicher\s*Einkauf|Einkaufspotenzial|Freiwilliger\s*Einkauf|'
        r'Rachat\s*maximum\s*possible|Potentiel\s*de\s*rachat|Einkauf\s*in\s*die\s*Pensionskasse)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_buy:
        val = _clean_chf(m_buy.group(1))
        if val is not None:
            data["bvg_buyback_potential_chf"] = val

    # 2. Existing retirement assets (Altersguthaben / Avoir de vieillesse)
    m_asset = re.search(
        r'(?:Altersguthaben|Vorhandenes\s*Guthaben|Avoir\s*de\s*vieillesse|Kapital\s*per|Sparkapital)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_asset:
        val = _clean_chf(m_asset.group(1))
        if val is not None:
            data["bvg_current_assets_chf"] = val

    return data

def parse_crypto_statement(text: str) -> Dict[str, Any]:
    """
    Parses Cryptocurrency / Web3 Tax Summaries (Binance, Kraken, Coinbase, Ledger, Trezor, CoinTracking).
    Under Swiss tax law (ESTV circular):
      - 31.12 Crypto Holdings: 100% Tax-Free Private Capital Gains (only micro-wealth tax)
      - Staking, Mining & Airdrop Rewards: Taxable as investment income (Ertrag)
    """
    data = {}
    is_crypto = bool(re.search(
        r'(?:Binance|Kraken|Coinbase|Ledger|Trezor|CoinTracking|Bitcoin|Ethereum|BTC|ETH|'
        r'Kryptow(?:ä|ae)hrungen|Crypto\s*Assets|Cryptocurrency)', text, re.IGNORECASE
    ))
    if not is_crypto:
        return data

    # 1. Total Crypto Wealth per 31.12
    m_val = re.search(
        r'(?:Steuerwert|Gesamtwert|Total\s*Crypto|Portfolio\s*Value|Saldo\s*per\s*31\.12|'
        r'Total\s*Holdings|Holdings\s*Value)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{2,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_val:
        val = _clean_chf(m_val.group(1))
        if val is not None:
            data["crypto_holdings_value_chf"] = val

    # 2. Staking / Mining / Yield Rewards (Taxable as income)
    m_stk = re.search(
        r'(?:Staking\s*Rewards|Staking|Mining|Airdrop|Yield\s*Income|Ertrag\s*Krypto|'
        r'Rewards\s*Total)[^\n\r]*?[:\s]\s*([0-9][0-9\'’`\s]{1,10}(?:\.[0-9]{2})?)',
        text, re.IGNORECASE
    )
    if m_stk:
        val = _clean_chf(m_stk.group(1))
        if val is not None:
            data["crypto_staking_income_chf"] = val

    return data

CARRYOVERS_PATH = os.path.join(ROOT_DIR, "user", "carryovers.json")


def document_tax_years(text: str, filename: str) -> set[int]:
    """Prefer the tax period on the document over a year in its filename."""
    declared = re.findall(
        r"\b(?:Steuerjahr|Steuerperiode|tax\s+(?:year|report)|année\s+fiscale|"
        r"Lohnausweis|Certificat de salaire|Certificato di salario|S(?:ä|ae)ule\s*3a|"
        r"eSteuerausweis|Pensionskassenausweis|Jahr\s*/\s*Année(?:\s*/\s*Anno)?)\s*[:(\-]?\s*(20\d{2})\b",
        text, re.I,
    )
    if declared:
        return {int(year) for year in declared}
    dated = re.findall(
        r"(?:\b31[./]12[./]|\b(?:bis|to|au)\s+\d{1,2}[./]\d{1,2}[./])"
        r"(20\d{2})\b|\b(20\d{2})-12-31\b", text, re.I
    )
    if dated:
        return {int(first or second) for first, second in dated}
    return {int(year) for year in re.findall(r"(?<!\d)20\d{2}(?!\d)", filename)}


JOINT_MEMBERS = ("primary", "spouse")
JOINT_AMOUNTS = ("net_salary_chf", "pillar_3a_chf", "salary_withholding_chf")


def _joint_document_period(text: str) -> tuple[set[int], str | None]:
    if re.search(r"\b(?:Lohnausweis|Certificat de salaire|Certificato di salario)\b", text, re.I):
        return document_tax_years(text, ""), "salary"
    if re.search(r"Jahresabschluss|Geschäftsabschluss|Erfolgsrechnung|comptes? annuels?|conto economico", text, re.I):
        closing = re.findall(r"\b(?:Abschluss\s+(?:per|zum)|clôture\s+au|chiusura\s+al|bis|au|al)\s+"
                             r"(?:\d{1,2}[./]\d{1,2}[./](20\d{2})|(20\d{2})-\d{2}-\d{2})\b", text, re.I)
        return ({int(first or second) for first, second in closing} or document_tax_years(text, ""),
                "business_accounts")
    if re.search(r"\b(?:AHV|AVS)[-/ ](?:Beiträge|Beitrags|cotisations)|Ausgleichskasse|caisse de compensation", text, re.I):
        years = re.findall(r"\b(?:Beitragsjahr|Beitragsperiode|Abrechnungsjahr|année de cotisation|anno contributivo)\s*:?\s*(20\d{2})\b",
                           text, re.I)
        return {int(year) for year in years} or document_tax_years(text, ""), "ahv"
    return document_tax_years(text, ""), None


def scan_joint_documents(target_year: int) -> Dict[str, Any]:
    """Read the joint filing inbox and produce suggestions without changing confirmed data."""
    if target_year != 2027:
        raise ValueError("Joint filing is currently supported for tax year 2027")
    year_dir = Path(DOCS_DIR) / str(target_year)
    folders = [(person, year_dir / person, person, True) for person in (*JOINT_MEMBERS, "shared")]
    evidence, suggested = _scan_activity_documents(target_year, folders, JOINT_MEMBERS)
    token = sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {"tax_year": target_year, "suggested": suggested, "evidence": evidence, "review_token": token}


def scan_personal_documents(target_year: int) -> Dict[str, Any]:
    """Review the personal annual inbox and dated legacy files without changing annual data."""
    if target_year != 2027:
        raise ValueError("Personal activity filing is currently supported for tax year 2027")
    root = Path(DOCS_DIR)
    folders = [("personal", root / str(target_year), str(target_year), True),
               ("personal", root, "", False)]
    evidence, suggested = _scan_activity_documents(target_year, folders, ("personal",))
    payload = {"scope": "personal", "tax_year": target_year, "evidence": evidence}
    token = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {**payload, "suggested": suggested["personal"], "review_token": token}


def _scan_activity_documents(target_year, folders, people):
    evidence = []
    originals = {}
    for person, archive, prefix, trusted_folder in folders:
        if not archive.is_dir() or archive.is_symlink() or archive.parent.is_symlink():
            continue
        for path in sorted(archive.iterdir()):
            if not path.is_file() or path.is_symlink() or path.name.startswith(".") or path.name == "README.md":
                continue
            name = f"{prefix}/{path.name}" if prefix else path.name
            item = {"person": person, "file": name, "status": "unreadable"}
            evidence.append(item)
            try:
                item["sha256"] = sha256(path.read_bytes()).hexdigest()
                raw = extract_text_from_file(str(path))
            except OSError:
                continue
            if not raw.strip():
                continue
            years, evidence_kind = _joint_document_period(raw)
            if years and years != {target_year}:
                item.update(status="wrong_year", detected_tax_years=sorted(years))
                continue
            filename_years = document_tax_years("", path.name) if person == "personal" and not years else set()
            if not years and (not trusted_folder or (filename_years and filename_years != {target_year})):
                item["status"] = "unverified_year"
                continue
            item["year_source"] = "document" if years else "archive_folder"
            signature = sha256(" ".join(raw.casefold().split()).encode("utf-8")).hexdigest()
            candidates = originals.setdefault(signature, [])
            candidates.append(item)
            if len(candidates) > 1:
                if any(candidate["person"] != person for candidate in candidates):
                    for candidate in candidates:
                        candidate["status"] = "owner_conflict"
                else:
                    item["status"] = "duplicate"
                continue
            if evidence_kind == "salary":
                salary = parse_lohnausweis(raw)
                item.update(
                    status="parsed", kind="salary", employer=salary.get("employer_name", ""),
                    amounts={key: salary[key] for key in JOINT_AMOUNTS if key in salary},
                )
            elif evidence_kind:
                item.update(status="manual_evidence", kind=evidence_kind)
            elif re.search(r"S(?:ä|ae)ule\s*3a|Pillar\s*3a|pilier\s*A|Vorsorgekonto\s*3a|pilastro\s*3a", raw, re.I):
                amount = parse_pillar_3a(raw, allow_legacy_amount_fallback=False).get("pillar3a_amount_chf")
                catch_up = re.search(r"nachträg|nachtraeg|Beitragslücke|rachat|riscatto|catch.up", raw, re.I)
                item.update(kind="pillar_3a", status="review" if catch_up or amount is None else "parsed")
                if item["status"] == "parsed":
                    item["amounts"] = {"pillar_3a_chf": amount}
            else:
                item["status"] = "manual_evidence"
            if person == "shared" and "kind" in item:
                item["status"] = "owner_conflict"

    suggested = {}
    for person in people:
        items = [item for item in evidence if item["person"] == person]
        salary_items = [item for item in items if item["status"] == "parsed" and item.get("kind") == "salary"]
        employers = [item["employer"].strip().casefold() for item in salary_items]
        if len(employers) > 1 and ("" in employers or len(set(employers)) < len(employers)):
            for item in salary_items:
                item["status"] = "review"
        totals = {}
        for key in JOINT_AMOUNTS:
            kind = "pillar_3a" if key == "pillar_3a_chf" else "salary"
            relevant = [item for item in items if item.get("kind") == kind and item["status"] != "duplicate"]
            if relevant and all(item["status"] == "parsed" and key in item.get("amounts", {}) for item in relevant):
                totals[key] = sum(round(item["amounts"][key] * 100) for item in relevant) / 100
            else:
                totals[key] = None
        suggested[person] = totals

    return evidence, suggested

# ── Master Scanner ─────────────────────────────────────────────────────────────
def scan_documents_folder(target_year: int) -> Dict[str, Any]:
    """Scans ./documents/ and auto-fills user tax profile."""
    if not os.path.exists(DOCS_DIR):
        os.makedirs(DOCS_DIR, exist_ok=True)

    extracted_summary = {
        "gross_income_chf": None,
        "pillar3a_chf": None,
        "canteen_subsidized": None,
        "bank_balance_chf": None,
        "employer_name": None,
        "employer_provided_ga": False,
        "company_car": False,
        "securities_value_chf": None,
        "dividend_income_chf": None,
        "us_withholding_tax_chf": None,
        "depotgebuehren_chf": None,
        "property_maintenance_chf": 0.0,
        "renovation_items_count": 0,
        "bvg_buyback_potential_chf": None,
        "crypto_value_chf": None,
        "crypto_staking_income_chf": None,
        "energy_carryover_applied_chf": 0.0
    }

    # Check for multi-year energy renovation carryover from previous tax years
    if os.path.exists(CARRYOVERS_PATH):
        try:
            with open(CARRYOVERS_PATH, "r", encoding="utf-8") as cf:
                cdata = json.load(cf)
                if cdata.get("energy_carryover_chf") and cdata.get("source_year", target_year) < target_year:
                    c_amt = float(cdata["energy_carryover_chf"])
                    extracted_summary["energy_carryover_applied_chf"] = c_amt
                    extracted_summary["property_maintenance_chf"] += c_amt
        except Exception:
            pass

    files = [
        (DOCS_DIR, f) for f in sorted(os.listdir(DOCS_DIR))
        if not f.startswith(".") and f != "README.md" and os.path.isfile(os.path.join(DOCS_DIR, f))
    ]
    year_dir = os.path.join(DOCS_DIR, str(target_year))
    if os.path.isdir(year_dir):
        files.extend((year_dir, f) for f in sorted(os.listdir(year_dir)) if not f.startswith("."))
    if not files and extracted_summary["energy_carryover_applied_chf"] == 0:
        return {
            "status": "SUCCESS",
            "documents_found": 0,
            "processed_files": [],
            "extracted_summary": extracted_summary,
            "auto_persisted_to_tax_data": False,
            "message": "No tax files placed in ./documents/ yet."
        }

    processed_files = []

    skipped_files = []
    salary_certificates = set()
    salary_by_employer = {}
    conflicted_salary_files = []
    for folder, fname in files:
        fpath = os.path.join(folder, fname)
        if not os.path.isfile(fpath):
            continue

        raw_text = extract_text_from_file(fpath)
        if not raw_text.strip():
            continue

        content_years = document_tax_years(raw_text, "")
        years = content_years or (document_tax_years("", fname) if target_year <= 2026 else set())
        if (years and years != {target_year}) or (not years and folder == DOCS_DIR and target_year >= 2027):
            skipped_files.append({"filename": fname, "detected_tax_years": sorted(years)})
            continue

        file_findings = []

        # 1. Check Lohnausweis
        lw = parse_lohnausweis(raw_text)
        trusted_salary_year = content_years == {target_year} or folder == year_dir
        if trusted_salary_year and ("salary_withholding_chf" in lw or "net_salary_chf" in lw):
            signature = " ".join(raw_text.casefold().split())
            if signature not in salary_certificates:
                salary_certificates.add(signature)
                employer = " ".join(lw.get("employer_name", "").casefold().split())
                if employer in salary_by_employer:
                    conflicted_salary_files.extend([salary_by_employer[employer][0], fname])
                else:
                    salary_by_employer[employer] = (fname, lw)
                if "salary_withholding_chf" in lw:
                    file_findings.append(f"Salary withholding (Lohnausweis 12): CHF {lw['salary_withholding_chf']:,.2f}")
                if "net_salary_chf" in lw:
                    file_findings.append(f"Net salary (Lohnausweis 11): CHF {lw['net_salary_chf']:,.2f}")
        elif "salary_withholding_chf" in lw:
            conflicted_salary_files.append(fname)
        if lw:
            if "gross_income_chf" in lw and not extracted_summary["gross_income_chf"]:
                extracted_summary["gross_income_chf"] = lw["gross_income_chf"]
                file_findings.append(f"Bruttolohn (Gross): CHF {lw['gross_income_chf']:,.2f}")
            if "canteen_subsidized" in lw:
                extracted_summary["canteen_subsidized"] = True
                file_findings.append("Canteen subsidy detected (Kantine)")
            if lw.get("employer_provided_ga"):
                extracted_summary["employer_provided_ga"] = True
                file_findings.append("GA transit benefit detected in Box 13/15")
            if "employer_name" in lw and not extracted_summary["employer_name"]:
                extracted_summary["employer_name"] = lw["employer_name"]

        # 2. Check 3a
        p3a = parse_pillar_3a(raw_text)
        if p3a and "pillar3a_amount_chf" in p3a and not extracted_summary["pillar3a_chf"]:
            extracted_summary["pillar3a_chf"] = p3a["pillar3a_amount_chf"]
            file_findings.append(f"Pillar 3a: CHF {p3a['pillar3a_amount_chf']:,.2f}")

        # 3. Check Bank Saldo
        bs = parse_bank_statement(raw_text)
        if bs and "bank_balance_31dec_chf" in bs and extracted_summary["bank_balance_chf"] is None:
            extracted_summary["bank_balance_chf"] = bs["bank_balance_31dec_chf"]
            file_findings.append(f"Bank balance 31.12: CHF {bs['bank_balance_31dec_chf']:,.2f}")

        # 4. Check Broker Statement (eSteuerausweis / Depotauszug)
        broker = parse_broker_statement(raw_text)
        if broker:
            if "securities_value_chf" in broker:
                extracted_summary["securities_value_chf"] = (extracted_summary["securities_value_chf"] or 0.0) + broker["securities_value_chf"]
                file_findings.append(f"Securities portfolio per 31.12: CHF {broker['securities_value_chf']:,.2f}")
            if "dividend_income_chf" in broker:
                extracted_summary["dividend_income_chf"] = (extracted_summary["dividend_income_chf"] or 0.0) + broker["dividend_income_chf"]
                file_findings.append(f"Dividend income: CHF {broker['dividend_income_chf']:,.2f}")
            if "us_withholding_tax_chf" in broker:
                extracted_summary["us_withholding_tax_chf"] = (extracted_summary["us_withholding_tax_chf"] or 0.0) + broker["us_withholding_tax_chf"]
                file_findings.append(f"US Withholding Tax (DA-1 eligible): CHF {broker['us_withholding_tax_chf']:,.2f}")
            if "depotgebuehren_chf" in broker:
                extracted_summary["depotgebuehren_chf"] = (extracted_summary["depotgebuehren_chf"] or 0.0) + broker["depotgebuehren_chf"]
                file_findings.append(f"Custody fees (Deductible): CHF {broker['depotgebuehren_chf']:,.2f}")
            if "positions" in broker:
                extracted_summary["securities_details"] = broker
                file_findings.append(f"IBKR Positions: {len(broker['positions'])} holdings identified for Wertschriftenverzeichnis")

        # 5. Check Renovation & Property Maintenance Bills
        reno = parse_renovation_invoice(raw_text)
        if reno and reno.get("total_amount_chf"):
            amt = reno["total_amount_chf"]
            cat = reno["category"]
            if reno.get("tax_deductible"):
                extracted_summary["property_maintenance_chf"] += amt
                extracted_summary["renovation_items_count"] += 1
                file_findings.append(f"Renovation [{cat}]: CHF {amt:,.2f} (100% Tax Deductible)")
                if cat == "ENERGIEMASSNAHME":
                    # Record for multi-year carryover tracking
                    try:
                        os.makedirs(os.path.dirname(CARRYOVERS_PATH), exist_ok=True)
                        with open(CARRYOVERS_PATH, "w", encoding="utf-8") as cf:
                            json.dump({"source_year": target_year, "energy_carryover_chf": amt, "_updated": str(date.today())}, cf, indent=2)
                    except Exception:
                        pass
            else:
                file_findings.append(f"Renovation [{cat}]: CHF {amt:,.2f} (Value-adding: saved for real estate capital gains)")

        # 6. Check Pensionskassenausweis (2nd Pillar Einkaufspotenzial)
        pk = parse_pensionskassen_ausweis(raw_text)
        if pk and "bvg_buyback_potential_chf" in pk:
            extracted_summary["bvg_buyback_potential_chf"] = pk["bvg_buyback_potential_chf"]
            file_findings.append(f"Pensionskasse Einkaufspotenzial: CHF {pk['bvg_buyback_potential_chf']:,.2f} (⚠️ 3-Jahres-Sperrfrist beachten)")

        # 7. Check Crypto / Web3 Statement
        crypto = parse_crypto_statement(raw_text)
        if crypto:
            if "crypto_holdings_value_chf" in crypto:
                extracted_summary["crypto_value_chf"] = crypto["crypto_holdings_value_chf"]
                extracted_summary["securities_value_chf"] = (extracted_summary["securities_value_chf"] or 0.0) + crypto["crypto_holdings_value_chf"]
                file_findings.append(f"Crypto assets per 31.12: CHF {crypto['crypto_holdings_value_chf']:,.2f} (Steuerfreier Kapitalgewinn)")
            if "crypto_staking_income_chf" in crypto:
                extracted_summary["crypto_staking_income_chf"] = crypto["crypto_staking_income_chf"]
                file_findings.append(f"Crypto Staking / Yield rewards: CHF {crypto['crypto_staking_income_chf']:,.2f} (Als Ertrag steuerbar)")

        if file_findings:
            processed_files.append({
                "filename": fname,
                "identified_items": file_findings
            })

    # Auto-persist into ./user/tax_{target_year}.json via user_profile module
    auto_filled_patch = {"income": {}, "deductions": {}, "wealth": {}}
    if len(salary_by_employer) > 1 and "" in salary_by_employer:
        conflicted_salary_files.extend(fname for fname, _ in salary_by_employer.values())
    verified_certificates = [certificate for _, certificate in salary_by_employer.values()]
    paid_amounts = [row["salary_withholding_chf"] for row in verified_certificates if "salary_withholding_chf" in row]
    if user_profile and (paid_amounts or conflicted_salary_files):
        existing_payment = user_profile.cmd_get("tax", target_year).get("payments", {})
        if existing_payment.get("salary_withholding_chf") is None or existing_payment.get("salary_withholding_source") == "certificate_scan":
            paid = None if conflicted_salary_files else sum(round(amount * 100) for amount in paid_amounts) / 100
            auto_filled_patch["payments"] = {
                "salary_withholding_chf": paid, "salary_withholding_source": "certificate_scan",
            }
            extracted_summary["salary_withholding_chf"] = paid
    if extracted_summary["gross_income_chf"]:
        auto_filled_patch["income"]["gross_chf"] = extracted_summary["gross_income_chf"]
    if verified_certificates and not conflicted_salary_files and all("net_salary_chf" in row for row in verified_certificates):
        net_salary = sum(round(row["net_salary_chf"] * 100) for row in verified_certificates) / 100
        auto_filled_patch["income"]["net_salary_chf"] = net_salary
        extracted_summary["net_salary_chf"] = net_salary
    if extracted_summary["crypto_staking_income_chf"]:
        auto_filled_patch["income"]["staking_yield_chf"] = extracted_summary["crypto_staking_income_chf"]
    if extracted_summary["pillar3a_chf"]:
        auto_filled_patch["deductions"]["s4_pillar3a_chf"] = extracted_summary["pillar3a_chf"]
    if extracted_summary["canteen_subsidized"]:
        auto_filled_patch["deductions"]["s2_meals_chf"] = 1600.0
    if extracted_summary["bank_balance_chf"] is not None:
        auto_filled_patch["wealth"]["bank_balance_31dec_chf"] = extracted_summary["bank_balance_chf"]
    if extracted_summary["securities_value_chf"] is not None:
        auto_filled_patch["wealth"]["securities_crypto_chf"] = extracted_summary["securities_value_chf"]
    if extracted_summary.get("securities_details"):
        auto_filled_patch["wealth"]["securities_details"] = extracted_summary["securities_details"]
    if extracted_summary["depotgebuehren_chf"] is not None:
        auto_filled_patch["deductions"]["depotgebuehren_chf"] = extracted_summary["depotgebuehren_chf"]
    if extracted_summary["property_maintenance_chf"] > 0:
        auto_filled_patch["deductions"]["s8_property_maintenance_chf"] = extracted_summary["property_maintenance_chf"]
    if extracted_summary["bvg_buyback_potential_chf"] is not None:
        auto_filled_patch["deductions"]["pillar_2_buyback_potential_chf"] = extracted_summary["bvg_buyback_potential_chf"]

    persisted = False
    if user_profile and any(auto_filled_patch.values()):
        user_profile.cmd_set("tax", auto_filled_patch, target_year)
        persisted = True

    return {
        "status": "SUCCESS",
        "documents_found": len(files),
        "processed_files": processed_files,
        "skipped_files": skipped_files,
        "salary_certificates_need_review": sorted(set(conflicted_salary_files)),
        "extracted_summary": extracted_summary,
        "auto_persisted_to_tax_data": persisted,
        "suggested_greeting_zh": _generate_greeting_zh(extracted_summary, processed_files),
        "suggested_greeting_en": _generate_greeting_en(extracted_summary, processed_files)
    }

def _generate_greeting_zh(ext: Dict[str, Any], files: List[Dict]) -> str:
    if not files:
        return "未能从 ./documents/ 的文件中提取到明确的税单数据，请直接通过对话告知我。"
    lines = ["🎉 已为您自动读取并解析 `./documents/` 中的税务凭证："]
    if ext.get("gross_income_chf"):
        lines.append(f"• **工资单税前收入 (Box 1)**: CHF {ext['gross_income_chf']:,.2f}")
    if ext.get("canteen_subsidized"):
        lines.append("• **食堂餐补 (Box 13G)**: 已自动对应 S2 伙食定额 CHF 1,600")
    if ext.get("pillar3a_chf"):
        lines.append(f"• **第三支柱 (Pillar 3a)**: CHF {ext['pillar3a_chf']:,.2f}")
    if ext.get("bank_balance_chf") is not None:
        lines.append(f"• **12月31日银行总余额**: CHF {ext['bank_balance_chf']:,.2f}")
    if ext.get("securities_value_chf") is not None:
        lines.append(f"• **12月31日股票证券市值**: CHF {ext['securities_value_chf']:,.2f} *(资本利得依法100%免税)*")
    if ext.get("us_withholding_tax_chf") is not None:
        lines.append(f"• **美股股息预扣税 (DA-1)**: CHF {ext['us_withholding_tax_chf']:,.2f} *(已自动锁定跨国双重征税全额退税额)*")
    if ext.get("depotgebuehren_chf") is not None:
        lines.append(f"• **证券托管管理费 (Depotgebühren)**: CHF {ext['depotgebuehren_chf']:,.2f} *(法定100%抵税)*")
    if ext.get("property_maintenance_chf") and ext["property_maintenance_chf"] > 0:
        lines.append(f"• **房产装修维修支出 (共 {ext.get('renovation_items_count', 1)} 笔)**: 确认可扣除 CHF {ext['property_maintenance_chf']:,.2f} *(维持价值/节能100%抵扣)*")
    if ext.get("energy_carryover_applied_chf") and ext["energy_carryover_applied_chf"] > 0:
        lines.append(f"• **上年度节能翻新结转额 (Verlustübertrag)**: 已自动从历史档案载入 CHF {ext['energy_carryover_applied_chf']:,.2f} 抵扣本年税金！")
    if ext.get("bvg_buyback_potential_chf") is not None:
        lines.append(f"• **二柱养老金回购空间 (BVG Einkauf)**: 最大可回购 CHF {ext['bvg_buyback_potential_chf']:,.2f} *(⚠️ 提醒：享受立减税金同时须遵守3年内禁止资本提取法定限制)*")
    if ext.get("crypto_value_chf") is not None:
        lines.append(f"• **加密货币 Web3 市值 (31.12)**: CHF {ext['crypto_value_chf']:,.2f} *(私有资本利得100%免税，仅微额财产税)*")
    if ext.get("crypto_staking_income_chf") is not None:
        lines.append(f"• **加密货币质押/挖矿收益 (Staking/Yield)**: CHF {ext['crypto_staking_income_chf']:,.2f} *(依法归入投资所得申报)*")
    lines.append("\n上述数据已自动填入您的本地纳税档案中！接下来我们只需要确认少量补充信息即可完成全套申报。")
    return "\n".join(lines)

def _generate_greeting_en(ext: Dict[str, Any], files: List[Dict]) -> str:
    if not files:
        return "No tax data could be automatically extracted from ./documents/."
    lines = ["🎉 Automatically parsed your tax documents from `./documents/`:"]
    if ext.get("gross_income_chf"):
        lines.append(f"• Gross income (Lohnausweis Box 1): CHF {ext['gross_income_chf']:,.2f}")
    if ext.get("pillar3a_chf"):
        lines.append(f"• Pillar 3a contribution: CHF {ext['pillar3a_chf']:,.2f}")
    if ext.get("bank_balance_chf") is not None:
        lines.append(f"• Bank balance as of Dec 31: CHF {ext['bank_balance_chf']:,.2f}")
    if ext.get("securities_value_chf") is not None:
        lines.append(f"• Securities & Crypto portfolio: CHF {ext['securities_value_chf']:,.2f} (Capital gains 100% tax-free)")
    if ext.get("us_withholding_tax_chf") is not None:
        lines.append(f"• US Dividend Withholding Tax (DA-1): CHF {ext['us_withholding_tax_chf']:,.2f} (Auto-allocated for double tax treaty credit)")
    if ext.get("depotgebuehren_chf") is not None:
        lines.append(f"• Custody management fees: CHF {ext['depotgebuehren_chf']:,.2f} (100% tax-deductible)")
    if ext.get("property_maintenance_chf") and ext["property_maintenance_chf"] > 0:
        lines.append(f"• Property maintenance deductions: CHF {ext['property_maintenance_chf']:,.2f} (Werterhaltend/Energiespar)")
    if ext.get("bvg_buyback_potential_chf") is not None:
        lines.append(f"• 2nd Pillar Buyback Capacity (BVG Einkauf): CHF {ext['bvg_buyback_potential_chf']:,.2f} (⚠️ Note 3-year withdrawal lock)")
    if ext.get("crypto_staking_income_chf") is not None:
        lines.append(f"• Crypto Staking / Yield rewards: CHF {ext['crypto_staking_income_chf']:,.2f} (Taxable as investment yield)")
    lines.append("\nAll extracted values have been saved to your local tax file!")
    return "\n".join(lines)

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="LLM document ingestion parser for Swiss Tax Advisor")
    sub = parser.add_subparsers(dest="cmd")

    p_scan = sub.add_parser("scan", help="Scan ./documents/ and auto-fill tax profile")
    p_scan.add_argument("year", nargs="?", type=int, default=date.today().year)
    p_joint = sub.add_parser("scan-joint", help="Review source documents for a joint filing")
    p_joint.add_argument("year", type=int, choices=[2027])
    p_personal = sub.add_parser("scan-personal", help="Review source documents for a personal activity filing")
    p_personal.add_argument("year", type=int, choices=[2027])

    p_parse = sub.add_parser("parse-file", help="Parse a specific file")
    p_parse.add_argument("file_path")
    p_parse.add_argument("year", nargs="?", type=int, default=date.today().year)

    args = parser.parse_args()

    if args.cmd == "scan":
        res = scan_documents_folder(args.year)
    elif args.cmd == "scan-joint":
        res = scan_joint_documents(args.year)
    elif args.cmd == "scan-personal":
        res = scan_personal_documents(args.year)
    elif args.cmd == "parse-file":
        txt = extract_text_from_file(args.file_path)
        res = {
            "lohnausweis": parse_lohnausweis(txt),
            "pillar3a": parse_pillar_3a(txt),
            "bank_statement": parse_bank_statement(txt),
            "broker_statement": parse_broker_statement(txt),
            "renovation_invoice": parse_renovation_invoice(txt),
            "pensionskasse": parse_pensionskassen_ausweis(txt),
            "crypto": parse_crypto_statement(txt)
        }
    else:
        parser.print_help()
        sys.exit(1)

    print(json.dumps(res, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
