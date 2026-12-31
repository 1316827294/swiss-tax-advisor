#!/usr/bin/env python3
"""
user_profile.py — LLM-facing state machine & utility for Swiss Tax Advisor.

Manages local profile and tax data under ./user/ with zero user friction.
Strictly intended to be invoked by the LLM Agent silently, NEVER by the end user.

Usage:
  python3 scripts/user_profile.py status
  python3 scripts/user_profile.py next-question [year]
  python3 scripts/user_profile.py get profile
  python3 scripts/user_profile.py get tax [year]
  python3 scripts/user_profile.py set profile '<json>'
  python3 scripts/user_profile.py set tax [year] '<json>'
  python3 scripts/user_profile.py save-report <year> <type> '<content>'
"""

import sys
import json
import os
import argparse
import math
from pathlib import Path
from tempfile import NamedTemporaryFile
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from joint_activities import amount as _joint_amount

# Import tax engine for live dashboard
try:
    import swiss_tax_math
except ImportError:
    swiss_tax_math = None

# ── Dynamic Project Root Resolution ───────────────────────────────────────────
def find_project_root() -> str:
    cur = os.path.dirname(os.path.abspath(__file__))
    while cur and cur != os.path.dirname(cur):
        if os.path.exists(os.path.join(cur, "SKILL.md")) or os.path.exists(os.path.join(cur, "scripts")):
            return cur
        cur = os.path.dirname(cur)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ROOT_DIR = find_project_root()
USER_DIR = os.path.join(ROOT_DIR, "user")
REPORTS_DIR = os.path.join(USER_DIR, "reports")
PROFILE_PATH = os.path.join(USER_DIR, "profile.json")

def tax_data_path(year: int) -> str:
    return os.path.join(USER_DIR, f"tax_{year}.json")

def report_dir(year: int) -> str:
    return os.path.join(REPORTS_DIR, str(year))


def joint_tax_data_path(year: int) -> Path:
    return Path(USER_DIR) / f"joint_tax_{year}.json"


def personal_activity_path(year: int) -> Path:
    return Path(USER_DIR) / f"personal_activities_{year}.json"


def _review_filing_member(data: Dict, suggested: Dict, person: str, year: int, evidence: list) -> Dict:
    from joint_activities import review_activities

    if not isinstance(data, dict):
        raise ValueError(f"Review and confirm both people, including {person}")
    if "activities" in data:
        member = review_activities(data, person, year, evidence)
    else:
        member = _review_legacy_joint_member(data, person)
    member["other_income_chf"] = _joint_amount(data.get("other_income_chf", 0), f"{person}.other_income_chf")
    for key in ("federal_work_expenses_chf", "bern_work_expenses_chf", "local_work_expenses_chf"):
        if key in data:
            member[key] = _joint_amount(data[key], f"{person}.{key}")
            if member[key] and ("activities" in member or key == "local_work_expenses_chf") and not member["net_salary_chf"]:
                raise ValueError(f"{person}.{key} requires salary income. Include business costs in the accounts")
    notes = data.get("review_notes", "")
    if not isinstance(notes, str):
        raise ValueError(f"{person}.review_notes must be text")
    differences = [key for key, value in suggested.items()
                   if value is not None and member.get(key) != value]
    if differences and not notes.strip():
        raise ValueError(f"Explain differences from the scanned evidence in {person}.review_notes")
    member["review_notes"] = notes.strip()
    return member


def _review_legacy_joint_member(data: Dict, person: str) -> Dict:
    member = {key: _joint_amount(data.get(key), f"{person}.{key}") for key in ("net_salary_chf", "pillar_3a_chf")}
    if "salary_withholding_chf" not in data:
        raise ValueError(f"Confirm {person}.salary_withholding_chf as an amount, zero, or null")
    paid = data["salary_withholding_chf"]
    member["salary_withholding_chf"] = None if paid is None else _joint_amount(paid, f"{person}.salary_withholding_chf")
    member["self_employment_income_chf"] = _joint_amount(
        data.get("self_employment_income_chf", 0), f"{person}.self_employment_income_chf", signed=True)
    if "net_earned_income_chf" in data:
        member["net_earned_income_chf"] = _joint_amount(data["net_earned_income_chf"], f"{person}.net_earned_income_chf")
    pension = data.get("has_pension_fund")
    if member["pillar_3a_chf"] and type(pension) is not bool:
        raise ValueError(f"Confirm {person}.has_pension_fund for the 3a limit")
    if member["pillar_3a_chf"] and pension is False and "net_earned_income_chf" not in member:
        raise ValueError(f"Confirm {person}.net_earned_income_chf for the 3a limit without a pension fund")
    member["has_pension_fund"] = pension if type(pension) is bool else None
    return member


def _review_filing_metadata(year: int, data: Dict, review_token: str) -> Dict:
    from joint_cantons import CANTONS, review_local_inputs

    if data.get("canton") not in CANTONS:
        raise ValueError("Confirm a Swiss canton for tax year 2027")
    canton = data["canton"]
    count = data.get("children_count")
    if type(count) is not int or count < 0:
        raise ValueError("children_count must be a nonnegative integer")
    commune = data.get("commune", "Bern" if canton == "BE" else None)
    if not isinstance(commune, str) or not commune.strip():
        raise ValueError("commune must be a name")
    district_rate = data.get("municipality_multiplier")
    if (canton == "BE" and "confirmed_local_tax" not in data
            and "estv_calculation" not in data
            and district_rate is None and commune.strip().casefold() != "bern"):
        raise ValueError("Confirm municipality_multiplier for the chosen municipality")
    if district_rate is not None and (
        type(district_rate) not in (int, float) or not math.isfinite(district_rate) or district_rate <= 0
    ):
        raise ValueError("municipality_multiplier must be a positive number")
    return {
        "tax_year": year, "canton": canton, "civil_status": data["civil_status"], "review_token": review_token,
        "children_count": count, "commune": commune.strip(),
        "net_wealth_chf": _joint_amount(data.get("net_wealth_chf"), "net_wealth_chf", signed=True),
        "childcare_chf": _joint_amount(data.get("childcare_chf", 0), "childcare_chf"),
        "insurance_premiums_chf": _joint_amount(data.get("insurance_premiums_chf", 0), "insurance_premiums_chf"),
        "municipality_multiplier": district_rate,
        **review_local_inputs(data, year),
    }


def confirm_joint_filing(year: int, data: Dict, review_token: str) -> Dict:
    """Replace this tax year's joint review with the two explicitly confirmed sets of values."""
    from parse_documents import JOINT_MEMBERS, scan_joint_documents

    scan = scan_joint_documents(year)
    if scan["review_token"] != review_token:
        raise ValueError("Evidence changed after the scan. Review the current documents again")
    if any(item["status"] == "owner_conflict" for item in scan["evidence"]):
        raise ValueError("Resolve documents with an owner conflict before confirming the joint filing")
    if not isinstance(data, dict) or data.get("civil_status") != "MARRIED":
        raise ValueError("Confirm a married joint filing for tax year 2027")
    snapshot = _review_filing_metadata(year, data, review_token)
    for person in JOINT_MEMBERS:
        snapshot[person] = _review_filing_member(data.get(person), scan["suggested"][person], person, year, scan["evidence"])
    return _save_filing_review(joint_tax_data_path(year), snapshot)


def _check_personal_salary_evidence(member: Dict, evidence: list) -> None:
    salaries = {item["file"]: item for item in evidence if item.get("kind") == "salary"
                and item["status"] in ("parsed", "review")}
    competing = any(item["status"] == "review" for item in salaries.values())
    if salaries and not any(activity["kind"] == "employment" for activity in member["activities"]):
        if not member["review_notes"]:
            raise ValueError("Explain the exclusion of the scanned salary certificates in review_notes")
    accepted = {}
    for job in member["activities"]:
        if job["kind"] != "employment":
            continue
        certificates = [salaries[name] for name in job["evidence_files"] if name in salaries]
        if salaries and not certificates:
            raise ValueError("Link the accepted salary certificate to its activity")
        if competing and not member["review_notes"]:
            raise ValueError("Link the accepted salary certificates and explain their reconciliation in review_notes")
        for item in certificates:
            employer = " ".join(item["employer"].casefold().split())
            periods = accepted.setdefault(employer, [])
            if any(job["start"] <= end and start <= job["end"] for start, end in periods):
                raise ValueError("Resolve overlapping salary certificates for the same employer before confirming")
            periods.append((job["start"], job["end"]))


def confirm_personal_filing(year: int, data: Dict, review_token: str) -> Dict:
    """Save reviewed 2027 activities for an individual ordinary assessment."""
    from parse_documents import scan_personal_documents

    scan = scan_personal_documents(year)
    if scan["review_token"] != review_token:
        raise ValueError("Evidence changed after the scan. Review the current documents again")
    if (not isinstance(data, dict) or "activities" not in data
            or data.get("civil_status") not in ("SINGLE", "DIVORCED", "SEPARATED", "WIDOWED")):
        raise ValueError("Confirm a separate personal filing with activities and the applicable civil_status")
    snapshot = _review_filing_metadata(year, data, review_token)
    member = _review_filing_member(data, scan["suggested"], "personal", year, scan["evidence"])
    _check_personal_salary_evidence(member, scan["evidence"])
    if (not member["review_notes"]
            and any(item["status"] == "manual_evidence" and item.get("kind") == "business_accounts" for item in scan["evidence"])
            and not any(activity["kind"] == "self_employment" for activity in member["activities"])):
        raise ValueError("Explain the exclusion of the scanned business accounts in review_notes")
    deductions = data.get("deductions_chf", {})
    if not isinstance(deductions, dict) or set(deductions) - {"s1", "s2", "s7", "s8", "depotgebuehren"}:
        raise ValueError("Confirm deductions_chf using s1, s2, s7, s8 or depotgebuehren; 3a comes from the activity review")
    deductions = {key: _joint_amount(value, f"deductions_chf.{key}") for key, value in deductions.items()}
    if not member["net_salary_chf"] and any(deductions.get(key) for key in ("s1", "s2")):
        raise ValueError("Employment deductions require net salary. Include business costs in the accounts")
    parent = data.get("parent_tariff", False)
    if type(parent) is not bool or (parent and not snapshot["children_count"]):
        raise ValueError("Confirm parent_tariff and the eligible children for a personal filing")
    church_multiplier = data.get("church_multiplier")
    if church_multiplier is not None and (
        type(church_multiplier) not in (int, float) or not math.isfinite(church_multiplier) or church_multiplier < 0
    ):
        raise ValueError("church_multiplier must be a finite nonnegative factor")
    snapshot.update(personal=member, deductions_chf=deductions, parent_tariff=parent, church_multiplier=church_multiplier)
    return _save_filing_review(personal_activity_path(year), snapshot)


def _save_filing_review(path: Path, snapshot: Dict) -> Dict:
    _ensure_user_dir()
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            json.dump(snapshot, temp, indent=2, ensure_ascii=False)
            temp.close()
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)
    return {"status": "confirmed", "tax_year": snapshot["tax_year"], "path": str(path)}


def read_joint_filing(year: int) -> Dict:
    return _read_filing_review(joint_tax_data_path(year), "joint")


def read_personal_filing(year: int) -> Dict:
    return _read_filing_review(personal_activity_path(year), "personal activity")


def _read_filing_review(path: Path, label: str) -> Dict:
    try:
        review = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(review, dict):
            raise ValueError("Invalid review")
        return review
    except FileNotFoundError:
        raise ValueError(f"Review and confirm the {label} filing before export") from None
    except (OSError, ValueError):
        raise ValueError(f"The confirmed {label} filing could not be read") from None

# ── Default Schemas ────────────────────────────────────────────────────────────
def default_profile() -> Dict[str, Any]:
    return {
        "_version": "2.1",
        "_created": str(date.today()),
        "_updated": str(date.today()),
        "personal": {
            "name": None,
            "birth_year": None,
            "ahv_masked": None,
            "permit_type": None,     # CITIZEN / C / B / L
            "language": "ZH"         # ZH / EN / DE / FR / IT
        },
        "address": {
            "canton": None,          # 2-letter uppercase, e.g. ZH, BE, VD
            "commune": None,
            "zip": None
        },
        "civil_status": {
            "status": None,          # SINGLE / MARRIED / REGISTERED_PARTNER / DIVORCED
            "children_count": None,
            "spouse_employed": False,
            "spouse_gross_income_chf": 0
        },
        "religion": {
            "church_tax_liable": None, # True / False
            "denomination": None      # NONE / ROMAN_CATHOLIC / REFORMED / OTHER
        },
        "employment": {
            "type": "EMPLOYED",      # EMPLOYED / SELF_EMPLOYED / MIXED
            "work_commune": None,    # City/commune of workplace for commute necessity check
            "has_second_job": False
        },
        "recurring": {
            "commute_type": None,    # PUBLIC_TRANS / CAR / BIKE_WALK
            "commute_km_one_way": None,
            "lunch_type": None,      # CANTEEN / RESTAURANT_SELF
            "health_franchise_chf": None, # 300 / 500 / 1000 / 1500 / 2000 / 2500
            "has_real_estate": False,
            "has_securities_or_crypto": False
        },
        "onboarding_complete": False,
        "onboarding_missing_fields": []
    }

def default_tax_data(year: int) -> Dict[str, Any]:
    return {
        "_version": "2.1",
        "tax_year": year,
        "_updated": str(date.today()),
        "payments": {"salary_withholding_chf": None},
        "income": {
            "gross_chf": None,
            "bonus_chf": 0,
            "fringe_benefits_chf": 0,
            "second_job_income_chf": 0,
            "spouse_gross_chf": 0
        },
        "deductions": {
            "s1_commute_chf": None,
            "s2_meals_chf": None,
            "s4_pillar3a_chf": None,
            "s4_pillar3a_spouse_chf": 0,
            "s6_kita_chf": 0,
            "s7_education_chf": 0,
            "s8_property_maintenance_chf": 0,
            "insurance_premiums_chf": None,
            "annual_medical_spend_chf": None
        },
        "wealth": {
            "bank_balance_31dec_chf": None,
            "securities_crypto_chf": 0,
            "real_estate_value_chf": 0,
            "debts_and_mortgages_chf": 0,
            "debt_interest_chf": 0
        },
        "completeness_pct": 0,
        "missing_fields": []
    }

# ── Question Registry for Progressive Onboarding ──────────────────────────────
# Defines the ordered interview funnel, why each field matters, and questions.
QUESTION_PIPELINE = [
    # Level 1: Profile & Residency
    {
        "field": "address.canton",
        "category": "profile",
        "title_zh": "居住州 (Canton)",
        "prompt_zh": "您好！我是您的瑞士本地税务顾问。在为您生成精确的报税底稿前，我需要了解您的基本情况。\n请问您目前居住在瑞士的哪个州（Canton）？",
        "prompt_en": "Hello! I am your Swiss tax advisor. Before generating your precise tax filing, I'll guide you through a few essential questions.\nWhich canton do you currently live in?",
        "prompt_de": "Grüezi! Ich bin Ihr Schweizer Steuerassistent. In welchem Kanton haben Sie Ihren Wohnsitz?",
        "options": ["ZH (Zürich)", "BE (Bern)", "VD (Vaud)", "GE (Genève)", "BS (Basel-Stadt)", "ZG (Zug)", "其他/Other"],
        "why": "各州基础税率、抵扣上限和税表完全不同"
    },
    {
        "field": "address.commune",
        "category": "profile",
        "title_zh": "居住市镇 (Commune/Gemeinde)",
        "prompt_zh": "请问您具体住在哪个市镇（Commune / Gemeinde）？如果有邮编也可以提供。",
        "prompt_en": "Which municipality (Commune / Gemeinde) do you reside in? (Zip code is also welcome)",
        "prompt_de": "In welcher Gemeinde (oder PLZ) wohnen Sie?",
        "options": [],
        "why": "市镇税率乘数 (Steuerfuss) 决定市镇税额"
    },
    {
        "field": "civil_status.status",
        "category": "profile",
        "title_zh": "婚姻状况",
        "prompt_zh": "请问您的婚姻状况是？（单身 / 已婚 / 注册伴侣 / 离异）",
        "prompt_en": "What is your civil status? (Single / Married / Registered partner / Divorced)",
        "prompt_de": "Wie ist Ihr Zivilstand? (Ledig / Verheiratet / Eingetragene Partnerschaft / Geschieden)",
        "options": ["单身 / Ledig", "已婚 / Verheiratet", "注册伴侣", "离异 / Geschieden"],
        "why": "已婚家庭适用合并计税双人税率表及双职工扣除"
    },
    {
        "field": "civil_status.children_count",
        "category": "profile",
        "title_zh": "子女与抚养人",
        "prompt_zh": "您有几个需要共同申报或抚养的未成年子女？（若无请填 0）",
        "prompt_en": "How many dependent minor children do you declare? (Enter 0 if none)",
        "prompt_de": "Wie viele minderjährige Kinder haben Sie zu deklarieren? (0 falls keine)",
        "options": ["0", "1", "2", "3+"],
        "why": "每名子女可享受各州几千至上万法郎的子女抵扣 (Kinderabzug)"
    },
    {
        "field": "personal.permit_type",
        "category": "profile",
        "title_zh": "居留身份",
        "prompt_zh": "请问您的居留证类型是？（瑞士公民 / C 许可 / B 许可 / L 许可 / 跨境 G 证）",
        "prompt_en": "What is your residence permit? (Swiss Citizen / C permit / B permit / L permit / Cross-border G)",
        "prompt_de": "Welchen Aufenthaltsstatus haben Sie? (Schweizer Bürger / C-Ausweis / B-Ausweis / L-Ausweis / G-Grenzgänger)",
        "options": ["瑞士公民 / Schweizer", "C 许可 / C-Ausweis", "B 许可 / B-Ausweis", "L / G 许可"],
        "why": "B 许可通常被扣缴源泉税 (Quellensteuer)，需要评估是否申请转正申报 (NOV)"
    },
    {
        "field": "religion.church_tax_liable",
        "category": "profile",
        "title_zh": "宗教与教会税",
        "prompt_zh": "请问您的宗教信仰状况是？\n（无宗教信仰 / 罗马天主教 / 基督教改革宗 / 其他）\n💡 提示：在瑞士，官方承认的教会成员需缴纳约 8%~15% 的教会税（Kirchensteuer）；无宗教者依法完全免缴。",
        "prompt_en": "What is your religious affiliation? (No religion / Roman Catholic / Reformed / Other)\n💡 Note: Members of official state churches pay an 8%–15% church surcharge. Declaring no religion exempts you completely.",
        "prompt_de": "Gehören Sie einer Landeskirche an? (Keine / Römisch-katholisch / Evangelisch-reformiert)\n💡 Hinweis: Konfessionslose zahlen keine Kirchensteuer.",
        "options": ["无宗教 (免交教会税)", "罗马天主教 (Röm.-Kath.)", "基督教改革宗 (Evang.-Ref.)"],
        "why": "教会税直接影响总税额约 8%~15%"
    },
    {
        "field": "employment.type",
        "category": "profile",
        "title_zh": "职业形态",
        "prompt_zh": "您的工作性质是？（普通受雇员工 / 自由职业自雇人士 / 混合）",
        "prompt_en": "Are you primarily employed (Angestellter) or self-employed (Selbstständig)?",
        "prompt_de": "Sind Sie angestellt oder selbstständig erwerbend?",
        "options": ["受雇员工 (Angestellt)", "自雇人士 (Selbstständig)", "混合/兼职"],
        "why": "自雇人士与受雇员工的 3a 养老金扣除上限及业务成本抵扣截然不同"
    },

    # Level 2: Tax Data — Income
    {
        "field": "income.gross_chf",
        "category": "tax",
        "title_zh": "年度税前总收入 (Gross Income)",
        "prompt_zh": "接下来核对您的年度收入：请问您该年度的税前总收入（CHF）大概是多少？\n（可查看工资单 Lohnausweis 第 1 栏，若尚未拿到可提供预估年薪）",
        "prompt_en": "Now let's check your annual income: What was your gross income in CHF? (See Lohnausweis Box 1, or estimated base salary)",
        "prompt_de": "Wie hoch war Ihr Bruttolohn gemäss Lohnausweis Ziffer 1?",
        "options": [],
        "why": "瑞士个人所得税计税基石"
    },

    # Level 3: Tax Data — Deductions (Proactive Tax Saving)
    {
        "field": "deductions.s4_pillar3a_chf",
        "category": "tax",
        "title_zh": "第三支柱养老金 (Pillar 3a)",
        "prompt_zh": "您该年度向第三支柱（Pillar 3a）缴纳了多少法郎？\n💡 提示：雇员最高可存 7,258 CHF（自雇最高 36,288 CHF），这笔款项 100% 全额抵扣税前收入，是最立竿见影的节税手段。（若未存请填 0）",
        "prompt_en": "How much did you contribute to Pillar 3a? (Max 7,258 CHF for employees; 100% tax-deductible. Enter 0 if none)",
        "prompt_de": "Wie viel haben Sie in die Säule 3a einbezahlt? (Max. CHF 7'258 für Angestellte, 0 falls keine)",
        "options": ["存满上限 (CHF 7,258)", "部分存入", "未存入 (0)"],
        "why": "立竿见影的全额减税项，边际税率直接退税"
    },
    {
        "field": "recurring.commute_type",
        "category": "tax_helper",
        "title_zh": "日常通勤方式与工作地点",
        "prompt_zh": "请问您的工作地点在哪个城市/市镇？平时上下班乘坐什么交通工具？\n💡 税法实务重要核算规则：\n税务局严格按照【居住地到工作地】必要且最经济的公交通勤区间票（Streckenabo）核算。\n• 跨城通勤：若点对点年票费用 ≥ SBB GA（3,995 CHF），才可全额按 GA 申报（联邦直接税受 3,200 CHF 法定上限限制）；\n• 同城工作：通常仅认可当地交通网络月票/年票（通常 750~1,000 CHF），超出部分视为私人休闲支出剔除。\n若有具体年票/月票金额亦可直接告知。",
        "prompt_en": "Where is your workplace located (city/commune), and how do you commute?\n💡 Swiss Tax Rule: Commute deductions are based on necessity between residence and workplace. Full SBB GA (CHF 3,995) is only recognized if your cross-city point-to-point pass reaches or exceeds this cost. Intra-city commute is restricted to local network passes (approx. CHF 750–1,000). Federal tax caps at CHF 3,200.",
        "prompt_de": "Wo befindet sich Ihr Arbeitsort und wie pendeln Sie?\n💡 Hinweis: Das Generalabonnement (GA) ist nur abzugsfähig, wenn ein Streckenabonnement zwischen Wohn- und Arbeitsort mindestens so viel kosten würde. Innerorts gilt nur das lokale Verbundabonnement.",
        "options": ["公共交通 (跨城Streckenabo/GA)", "公共交通 (同城市区通勤卡)", "自驾小汽车 (需具备必要条件)", "自行车/步行 (定额 700 CHF)"],
        "why": "按工作地与居住地最经济必要交通核算 S1，防止同城虚报 GA 导致税务局稽查剔除"
    },
    {
        "field": "recurring.lunch_type",
        "category": "tax_helper",
        "title_zh": "午餐与外食",
        "prompt_zh": "关于工作日午餐：雇主是否有食堂提供餐补，还是完全需要您自费在外部就餐？\n💡 提示：自费外食法定定额抵扣 3,200 CHF，有食堂补贴定额扣 1,600 CHF。",
        "prompt_en": "For workday lunches: Does your company offer a subsidized canteen, or do you pay out-of-pocket at restaurants?\n💡 Note: External dining allows a flat CHF 3,200 deduction (canteen: CHF 1,600).",
        "prompt_de": "Verpflegung: Haben Sie eine Betriebskantine mit Verbilligung oder verpflegen Sie sich auswärts?",
        "options": ["完全外部就餐 (定额 3,200 CHF)", "公司有食堂餐补 (定额 1,600 CHF)"],
        "why": "折算 S2 伙食定额抵扣"
    },
    {
        "field": "deductions.annual_medical_spend_chf",
        "category": "tax",
        "title_zh": "自负医疗开销",
        "prompt_zh": "该年度您自费承担的医疗与牙科自付费用（扣除医保报销后）大概有多少？\n💡 提示：通常超出净收入 5% 的部分方可抵税，如无大额自费请填 0。",
        "prompt_en": "Roughly how much did you pay out-of-pocket for medical and dental expenses? (Only excess over 5% of net income is deductible; enter 0 if none)",
        "prompt_de": "Wie hoch waren Ihre selbst getragenen Krankheits- und Unfallkosten? (0 falls keine)",
        "options": ["0", "小额日常", "大额自费 (>2,000 CHF)"],
        "why": "S3 医疗自负大额抵扣"
    },

    # Level 4: Wealth & Bank Accounts
    {
        "field": "wealth.bank_balance_31dec_chf",
        "category": "tax",
        "title_zh": "年末存款与财富申报",
        "prompt_zh": "最后是财产税申报：截至 12 月 31 日，您名下所有瑞士及海外银行账户的总存款余额大概是多少？\n（若有股票、基金或房产贷款亦可一并说明；瑞士大部分州对个人存款有几万至十几万法郎的免征额）",
        "prompt_en": "Finally, for wealth tax: What was your total bank account balance across all accounts as of Dec 31? (Enter 0 or approximate balance)",
        "prompt_de": "Wie hoch waren Ihre gesamten Bankguthaben per 31. Dezember?",
        "options": ["< 50,000 CHF (通常免征)", "50,000 - 150,000 CHF", "> 150,000 CHF"],
        "why": "申报财产税及核对银行利息预扣税 (Verrechnungssteuer)"
    }
]

# ── Helpers ────────────────────────────────────────────────────────────────────
def _ensure_user_dir():
    os.makedirs(USER_DIR, exist_ok=True)
    os.makedirs(REPORTS_DIR, exist_ok=True)
    gi = os.path.join(USER_DIR, ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w", encoding="utf-8") as f:
            f.write("*.json\nreports/\n!.gitignore\n!README.md\n!profile.example.json\n")

def _get_nested(d: Dict, dotted_key: str) -> Any:
    keys = dotted_key.split(".")
    cur = d
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur

def _set_nested(d: Dict, dotted_key: str, value: Any):
    keys = dotted_key.split(".")
    cur = d
    for k in keys[:-1]:
        if k not in cur or not isinstance(cur[k], dict):
            cur[k] = {}
        cur = cur[k]
    cur[keys[-1]] = value

def _load_json(path: str, default_fn) -> Dict:
    _ensure_user_dir()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default_fn()
    return default_fn()

def _save_json(path: str, data: Dict):
    _ensure_user_dir()
    data["_updated"] = str(date.today())
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def _deep_merge(base: Dict, update: Dict):
    for k, v in update.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v

# ── Progress and Next Question Calculation ─────────────────────────────────────
def get_onboarding_pipeline_state(year: int) -> Tuple[List[Dict], List[Dict], int]:
    profile = _load_json(PROFILE_PATH, default_profile)
    tax = _load_json(tax_data_path(year), lambda: default_tax_data(year))

    completed = []
    pending = []

    for item in QUESTION_PIPELINE:
        field = item["field"]
        target = profile if item["category"] in ("profile", "tax_helper") else tax
        val = _get_nested(target, field)
        
        # Check if field has meaningful value
        is_done = False
        if val is not None:
            is_done = True
        elif field == "deductions.s4_pillar3a_chf" and _get_nested(tax, "deductions.s4_pillar3a_chf") is not None:
            is_done = True

        if is_done:
            completed.append(item)
        else:
            pending.append(item)

    total = len(QUESTION_PIPELINE)
    percent = int(100 * len(completed) / total) if total > 0 else 0
    return completed, pending, percent

def make_progress_bar(percent: int) -> str:
    total_blocks = 10
    filled = int(percent / 10)
    return "[" + "■" * filled + "□" * (total_blocks - filled) + "]"

def compute_live_tax_metrics(profile: Dict, tax: Dict, year: int) -> Optional[Dict[str, Any]]:
    if not swiss_tax_math:
        return None
    gross = _get_nested(tax, "income.gross_chf")
    canton = _get_nested(profile, "address.canton") or "BE"
    if not gross or gross <= 0:
        return None

    commune = _get_nested(profile, "address.commune") or "Default"
    status = _get_nested(profile, "civil_status.status") or "SINGLE"
    children = _get_nested(profile, "civil_status.children_count") or 0
    church = "ROMAN_CATHOLIC" if _get_nested(profile, "religion.church_tax_liable") else "NONE"

    deductions = {}
    s1 = _get_nested(tax, "deductions.s1_commute_chf")
    if s1: deductions["s1"] = s1
    s2 = _get_nested(tax, "deductions.s2_meals_chf")
    if s2: deductions["s2"] = s2
    s4 = _get_nested(tax, "deductions.s4_pillar3a_chf")
    if s4: deductions["s4"] = s4

    try:
        pension = tax.get("pension", {})
        has_pension = pension.get("has_pension_fund", True)
        net_earned = pension.get("net_earned_income_chf")
        cur_res = swiss_tax_math.calculate_swiss_tax(
            gross_income_chf=gross,
            canton=canton,
            commune=commune,
            civil_status=status,
            children_count=children,
            church_tax=church,
            deductions=deductions,
            tax_year=year,
            salary_withholding_chf=_get_nested(tax, "payments.salary_withholding_chf") or 0,
            has_pension_fund=has_pension,
            net_earned_income_chf=net_earned,
        )
        cur_tax = cur_res.get("total_tax_chf", 0.0)

        # Potential savings if 3a is maxed out
        deductions_max_3a = dict(deductions)
        deductions_max_3a["s4"] = swiss_tax_math.pillar_3a_limit_chf(year, has_pension, net_earned)
        max_3a_res = swiss_tax_math.calculate_swiss_tax(
            gross_income_chf=gross,
            canton=canton,
            commune=commune,
            civil_status=status,
            children_count=children,
            church_tax=church,
            deductions=deductions_max_3a,
            tax_year=year,
            has_pension_fund=has_pension,
            net_earned_income_chf=net_earned,
        )
        max_3a_tax = max_3a_res.get("total_tax_chf", 0.0)
        savings = max(0.0, cur_tax - max_3a_tax)

        return {
            "has_estimate": True,
            "canton": canton,
            "estimated_total_tax_chf": cur_tax,
            "salary_withholding_chf": cur_res["salary_withholding_chf"],
            "settlement_balance_chf": cur_res["settlement_balance_chf"],
            "effective_tax_rate_pct": round((cur_tax / gross) * 100, 1),
            "pillar_3a_potential_savings_chf": savings,
            "dashboard_badge": f"💰 当前预估总税负: CHF {cur_tax:,.0f} | 3a填满预计立省: CHF {savings:,.0f}"
        }
    except Exception:
        return None

# ── Commands ───────────────────────────────────────────────────────────────────
def cmd_status(year: Optional[int] = None) -> Dict:
    _ensure_user_dir()
    y = year or date.today().year
    completed, pending, pct = get_onboarding_pipeline_state(y)
    profile = _load_json(PROFILE_PATH, default_profile)
    tax = _load_json(tax_data_path(y), lambda: default_tax_data(y))

    if not pending:
        next_action = "READY_TO_CALCULATE"
    else:
        next_item = pending[0]
        next_action = f"ASK_QUESTION — field: {next_item['field']}"

    live_metrics = compute_live_tax_metrics(profile, tax, y)

    return {
        "status": "READY_TO_CALCULATE" if not pending else "NEEDS_INFO",
        "tax_year": y,
        "progress_percent": pct,
        "progress_bar": make_progress_bar(pct),
        "completed_count": len(completed),
        "total_questions": len(QUESTION_PIPELINE),
        "next_field": pending[0]["field"] if pending else None,
        "next_action": next_action,
        "live_tax_dashboard": live_metrics,
        "profile_summary": {
            "canton": _get_nested(profile, "address.canton"),
            "commune": _get_nested(profile, "address.commune"),
            "civil_status": _get_nested(profile, "civil_status.status"),
            "permit": _get_nested(profile, "personal.permit_type"),
            "church_tax_liable": _get_nested(profile, "religion.church_tax_liable")
        },
        "tax_summary": {
            "gross_income": _get_nested(tax, "income.gross_chf"),
            "pillar_3a": _get_nested(tax, "deductions.s4_pillar3a_chf")
        }
    }

def cmd_next_question(year: Optional[int] = None) -> Dict:
    _ensure_user_dir()
    y = year or date.today().year
    completed, pending, pct = get_onboarding_pipeline_state(y)
    profile = _load_json(PROFILE_PATH, default_profile)
    tax = _load_json(tax_data_path(y), lambda: default_tax_data(y))
    live_metrics = compute_live_tax_metrics(profile, tax, y)

    if not pending:
        return {
            "status": "READY_TO_CALCULATE",
            "progress_percent": 100,
            "progress_bar": make_progress_bar(100),
            "live_tax_dashboard": live_metrics,
            "message": "All required tax information is collected. You can now execute calculation scripts."
        }

    q = pending[0]
    badge = live_metrics.get("dashboard_badge", "") if live_metrics else ""
    return {
        "status": "IN_PROGRESS",
        "step_index": len(completed) + 1,
        "total_steps": len(QUESTION_PIPELINE),
        "progress_percent": pct,
        "progress_bar": make_progress_bar(pct),
        "field": q["field"],
        "category": q["category"],
        "title": q["title_zh"],
        "why_it_matters": q["why"],
        "prompts": {
            "zh": q["prompt_zh"],
            "en": q["prompt_en"],
            "de": q["prompt_de"]
        },
        "options": q["options"],
        "live_tax_dashboard": live_metrics,
        "agent_instructions": (
            f"Ask the user this question conversationally. Attach progress bar: {make_progress_bar(pct)} {pct}%. "
            f"{('Attach live badge: ' + badge + '. ') if badge else ''}"
            f"Do not mention code or script names. Save the answer with: "
            f"python3 scripts/user_profile.py set {'profile' if q['category'] in ('profile', 'tax_helper') else 'tax ' + str(y)} '<json>'"
        )
    }

def cmd_set(resource: str, patch: Dict, year: Optional[int] = None) -> Dict:
    _ensure_user_dir()
    y = year or date.today().year

    # Record pre-update metrics for hot-edit comparison
    old_prof = _load_json(PROFILE_PATH, default_profile)
    old_tax = _load_json(tax_data_path(y), lambda: default_tax_data(y))
    old_metrics = compute_live_tax_metrics(old_prof, old_tax, y)

    # Intelligent heuristics for user friendly inputs
    if resource == "profile":
        # Religion heuristic
        if "religion" in patch:
            rel = patch["religion"]
            if isinstance(rel, dict):
                denom = str(rel.get("denomination", "")).upper()
                if any(x in denom for x in ["NONE", "KEINE", "无", "NO", "WITHOUT"]):
                    patch["religion"]["church_tax_liable"] = False
                    patch["religion"]["denomination"] = "NONE"
                elif any(x in denom for x in ["CATHOLIC", "RÖM", "天主"]):
                    patch["religion"]["church_tax_liable"] = True
                    patch["religion"]["denomination"] = "ROMAN_CATHOLIC"
                elif any(x in denom for x in ["REFORM", "EVANG", "基督", "新教"]):
                    patch["religion"]["church_tax_liable"] = True
                    patch["religion"]["denomination"] = "REFORMED"

        # Canton uppercase
        if "address" in patch and isinstance(patch["address"], dict):
            if "canton" in patch["address"] and patch["address"]["canton"]:
                patch["address"]["canton"] = str(patch["address"]["canton"]).upper().strip()

        data = _load_json(PROFILE_PATH, default_profile)
        _deep_merge(data, patch)
        _save_json(PROFILE_PATH, data)

    elif resource == "tax":
        path = tax_data_path(y)
        data = _load_json(path, lambda: default_tax_data(y))
        payments = patch.get("payments", {})
        if "salary_withholding_chf" in payments:
            paid = payments["salary_withholding_chf"]
            if paid is not None and (not isinstance(paid, (float, int)) or isinstance(paid, bool)
                                     or not math.isfinite(paid) or paid < 0):
                raise ValueError("Salary withholding must be a nonnegative CHF amount")
            payments.setdefault("salary_withholding_source", "manual")

        # Commute heuristic with necessity and intra-city vs cross-city logic
        if "recurring" in patch and "commute_type" in patch["recurring"]:
            ctype = str(patch["recurring"]["commute_type"]).upper()
            prof = _load_json(PROFILE_PATH, default_profile)
            res_commune = str(_get_nested(prof, "address.commune") or "").strip().lower()
            work_commune = str(_get_nested(prof, "employment.work_commune") or "").strip().lower()

            if "deductions" not in patch or "s1_commute_chf" not in patch["deductions"]:
                if "GA" in ctype or "GENERAL" in ctype:
                    # Check if intra-commune (same city)
                    if res_commune and work_commune and res_commune == work_commune:
                        # Intra-commune: Only local network pass allowed (e.g. Libero/ZVV ~800 CHF)
                        patch.setdefault("deductions", {})["s1_commute_chf"] = 800
                    else:
                        # Cross-commune: Point-to-point Streckenabo reaches GA cost
                        patch.setdefault("deductions", {})["s1_commute_chf"] = 3995
                elif any(k in ctype for k in ["BIKE", "VELO", "WALK", "车", "步"]):
                    patch.setdefault("deductions", {})["s1_commute_chf"] = 700
                elif any(k in ctype for k in ["LOCAL", "市内", "同城", "NETZ"]):
                    patch.setdefault("deductions", {})["s1_commute_chf"] = 800

        # Lunch heuristic
        if "recurring" in patch and "lunch_type" in patch["recurring"]:
            ltype = str(patch["recurring"]["lunch_type"]).upper()
            if "CANTEEN" in ltype or "食堂" in ltype:
                patch.setdefault("deductions", {})["s2_meals_chf"] = 1600
            elif "RESTAURANT" in ltype or "外食" in ltype or "SELF" in ltype:
                patch.setdefault("deductions", {})["s2_meals_chf"] = 3200

        _deep_merge(data, patch)
        _save_json(path, data)

    _, pending, pct = get_onboarding_pipeline_state(y)
    new_prof = _load_json(PROFILE_PATH, default_profile)
    new_tax = _load_json(tax_data_path(y), lambda: default_tax_data(y))
    new_metrics = compute_live_tax_metrics(new_prof, new_tax, y)

    hot_edit_delta = None
    hot_edit_summary = None
    if old_metrics and new_metrics and old_metrics.get("estimated_total_tax_chf") and new_metrics.get("estimated_total_tax_chf"):
        old_val = old_metrics["estimated_total_tax_chf"]
        new_val = new_metrics["estimated_total_tax_chf"]
        diff = old_val - new_val
        if abs(diff) > 0.05:
            hot_edit_delta = round(diff, 2)
            if diff > 0:
                hot_edit_summary = f"🎉 调整生效：预估总税负从 CHF {old_val:,.0f} 降至 CHF {new_val:,.0f}，本次调整成功为您省下 CHF {diff:,.0f} 税金！"
            else:
                hot_edit_summary = f"📊 调整生效：预估总税负从 CHF {old_val:,.0f} 调整至 CHF {new_val:,.0f} (差额 +CHF {-diff:,.0f})。"

    return {
        "status": "saved",
        "progress_percent": pct,
        "progress_bar": make_progress_bar(pct),
        "is_ready_to_calculate": len(pending) == 0,
        "next_field": pending[0]["field"] if pending else None,
        "live_tax_dashboard": new_metrics,
        "hot_edit_delta": hot_edit_delta,
        "hot_edit_summary": hot_edit_summary
    }

def cmd_get(resource: str, year: Optional[int] = None) -> Dict:
    _ensure_user_dir()
    if resource == "profile":
        return _load_json(PROFILE_PATH, default_profile)
    elif resource == "tax":
        y = year or date.today().year
        return _load_json(tax_data_path(y), lambda: default_tax_data(y))
    return {"error": f"Unknown resource: {resource}"}

def cmd_save_report(year: int, report_type: str, content: str) -> Dict:
    _ensure_user_dir()
    rdir = report_dir(year)
    os.makedirs(rdir, exist_ok=True)
    ext = "txt" if report_type == "fristerstreckung" else "md"
    filename = f"{report_type}_{year}.{ext}"
    path = os.path.join(rdir, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return {"status": "saved", "path": path}

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="LLM-facing user profile utility for Swiss Tax Advisor")
    sub = parser.add_subparsers(dest="cmd")

    p_status = sub.add_parser("status", help="Check overall completeness and pipeline state")
    p_status.add_argument("year", nargs="?", type=int)

    p_next = sub.add_parser("next-question", help="Get the exact next question and progress bar for the LLM")
    p_next.add_argument("year", nargs="?", type=int)

    p_get = sub.add_parser("get", help="Read profile or tax data")
    p_get.add_argument("resource", choices=["profile", "tax"])
    p_get.add_argument("year", nargs="?", type=int)

    p_set = sub.add_parser("set", help="Write/merge into profile or tax data")
    p_set.add_argument("resource", choices=["profile", "tax"])
    p_set.add_argument("year_or_json")
    p_set.add_argument("json_data", nargs="?")

    p_rep = sub.add_parser("save-report", help="Save a generated report to user/reports/")
    p_rep.add_argument("year", type=int)
    p_rep.add_argument("report_type")
    p_rep.add_argument("content")
    for command, handler in (("confirm-joint", confirm_joint_filing), ("confirm-personal", confirm_personal_filing)):
        review_parser = sub.add_parser(command, help="Save the reviewed filing values")
        review_parser.add_argument("year", type=int, choices=[2027])
        review_parser.add_argument("review_token")
        review_parser.add_argument("json_data", help="Reviewed values as JSON, or - to read from stdin")
        review_parser.set_defaults(review_handler=handler)

    args = parser.parse_args()

    if args.cmd == "status":
        result = cmd_status(args.year)
    elif args.cmd == "next-question":
        result = cmd_next_question(args.year)
    elif args.cmd == "get":
        result = cmd_get(args.resource, args.year)
    elif args.cmd == "set":
        if args.resource == "tax" and args.json_data:
            year = int(args.year_or_json)
            patch = json.loads(args.json_data)
            result = cmd_set("tax", patch, year)
        else:
            patch = json.loads(args.year_or_json)
            result = cmd_set(args.resource, patch)
    elif args.cmd == "save-report":
        result = cmd_save_report(args.year, args.report_type, args.content)
    elif args.cmd in ("confirm-joint", "confirm-personal"):
        try:
            data = json.load(sys.stdin) if args.json_data == "-" else json.loads(args.json_data)
            result = args.review_handler(args.year, data, args.review_token)
        except (ValueError, OSError) as err:
            parser.error(str(err))
    else:
        parser.print_help()
        sys.exit(1)

    print(json.dumps(result, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
