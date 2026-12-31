"""Published 2027 ordinary income and wealth tariffs for BS, LU and ZG."""

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from joint_activities import sum_chf


LOCAL_BASES = ("local_taxable_income_chf", "local_taxable_wealth_chf")

# Rates are millionths of taxable CHF. Band widths are in CHF.
_LU_SINGLE = ((10000, 0), (2400, 5000), (3200, 10000), (1200, 20000), (1100, 30000),
              (2900, 40000), (4300, 45000), (85500, 50000), (54100, 52500), (26600, 55000), (1915300, 58000))
_LU_FAMILY = ((20000, 0), (4100, 5000), (1000, 15000), (1200, 25000), (2100, 30000),
              (4300, 35000), (66900, 45000), (39100, 50000), (21300, 55000), (1272000, 58000))
_ZG_SINGLE = ((1100, 5000), (2200, 10000), (2800, 20000), (4000, 30000), (5200, 32500),
              (5800, 35000), (5800, 40000), (8000, 45000), (25000, 55000),
              (15100, 65000), (20200, 80000), (25400, 100000), (30000, 90000), (None, 80000))
_ZG_FAMILY = tuple((2 * width if width is not None else None, rate) for width, rate in _ZG_SINGLE)
_ZG_WEALTH = ((255000, 425), (255000, 850), (255000, 1275), (None, 1700))

# Store income and wealth multipliers separately. In Basel city the canton collects the entire amount.
_MUNICIPAL_FACTORS = {
    "BS": {"basel": (1, 1, 0, 0), "stadt basel": (1, 1, 0, 0),
           "riehen": (0.5, 0.5, 0.4, 0.46), "bettingen": (0.5, 0.5, 0.375, 0.365)},
    "LU": {"luzern": (1.4, 1.4, 1.45, 1.45), "lucerne": (1.4, 1.4, 1.45, 1.45)},
    "ZG": {"zug": (0.78, 0.78, 0.52, 0.52), "stadt zug": (0.78, 0.78, 0.52, 0.52)},
}
SUPPORTED_CANTONS = tuple(_MUNICIPAL_FACTORS)
_CANTON_FACTOR = {"LU": 1.4, "ZG": 0.78}
_RULE_SOURCES = {
    "BS": "Basel-Stadt StG §§ 2/27/32/35/36/49–51, Anhang 1 und Gemeindebeschlüsse 2027",
    "LU": "Luzern StG §§ 40/42/52/57/60/62, Kantonsblatt 39/2026 und Steuereinheiten 2027",
    "ZG": "Zug BGS 632.1 §§ 2/35/44, Grund- und Mehrpersonentarif 2027",
}
PORTAL_LINKS = {
    "BS": ("Basel-Stadt Steuererklärung", "https://www.bs.ch/themen/arbeit-und-steuern/steuererklaerung"),
    "LU": ("Luzerner Steuererklärung", "https://steuern.lu.ch/steuererklaerung/steuererklaerung_natp"),
    "ZG": ("Zuger Steuererklärung", "https://zg.ch/de/steuern-finanzen/steuern/natuerliche-personen/steuererklaerung-ausfuellen"),
}


def _decimal(value):
    return Decimal(str(value))


def _money(value):
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _band_tax(base, bands):
    remaining = _decimal(base)
    units = Decimal(0)
    for width, rate in bands:
        portion = remaining if width is None else min(remaining, width)
        units += portion * rate
        remaining -= portion
        if not remaining:
            break
    return units / 1000000


def _employment_fraction(member):
    activities = member.get("activities")
    if activities is None:
        return 1
    employed = set()
    for item in activities:
        if item["kind"] == "employment":
            start, end = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
            employed.update(start + timedelta(days=day) for day in range((end - start).days + 1))
    return len(employed) / 365


def _work_allowance(canton, member):
    wages = member["net_salary_chf"]
    if not wages:
        return 0
    if "local_work_expenses_chf" in member:
        return member["local_work_expenses_chf"]
    fraction = _employment_fraction(member)
    cap = 4300 * fraction if canton == "BS" else max(2000 * fraction, min(4000 * fraction, wages * 0.03))
    return round(min(wages, cap), 2)


def _ordinary_bases(review, gross, members, family):
    canton = review["canton"]
    married = review["civil_status"] == "MARRIED"
    children = review["children_count"]
    minor_children = review.get("local_minor_children_count", 0 if not children else None)
    if canton == "LU" and children:
        return None, "Luzern: bestätigte Faktoren für Kinder-, Betreuungs- und Familienabzüge erforderlich."
    if canton == "BS" and ((children and (minor_children is None or not married)) or (family and not married)):
        return None, ("Basel-Stadt: Minderjährige bestätigen; bei Einzelveranlagung mit Familienabzügen "
                      "bestätigte Steuerfaktoren verwenden.")
    if any(activity.get("prior_losses") for member in members for activity in member.get("activities", [])):
        return None, "Steuerfaktoren nach kantonaler Verlustverrechnung bestätigen."
    if (any(review.get("deductions_chf", {}).get(key) for key in ("s1", "s2"))
            and any(member["net_salary_chf"] and "local_work_expenses_chf" not in member for member in members)):
        return None, "Kantonale Berufskosten als Gesamtbetrag bestätigen."

    work = [_work_allowance(canton, member) for member in members]
    pillar = [member["pillar_3a_allowed_chf"] if "pillar_3a_allowed_chf" in member
              else member["pillar_3a_review"]["allowed_chf"] for member in members]
    lower_earner = min(sum_chf([member["net_salary_chf"], member["self_employment_income_chf"], -expense, -pension])
                       for member, expense, pension in zip(members, work, pillar))
    extras = review.get("deductions_chf", {})
    deductions = {"employment_expenses": sum_chf(work), "pillar_3a": sum_chf(pillar),
                  "property_maintenance": extras.get("s8", 0), "securities_expenses": extras.get("depotgebuehren", 0)}
    if canton == "BS":
        deductions.update(insurance_premiums=8400 if married else 4200, social=38200 if married else 19600,
                          children=9100 * children, childcare=min(review["childcare_chf"], 26100 * children),
                          education=min(extras.get("s7", 0), 19200),
                          dual_earner=min(1100, max(0, lower_earner)) if married else 0)
        allowance = (150000 if married else 75000) + 15000 * minor_children
    else:
        insurance = 5200 if married else 2700
        if review.get("local_no_pension_contributions"):
            insurance += 1500 if married else 700
        deductions.update(insurance_premiums=min(review["insurance_premiums_chf"], insurance),
                          education=min(extras.get("s7", 0), 13100),
                          dual_earner=min(5000, max(0, lower_earner)) if married else 0)
        net_income = max(0, sum_chf([gross, -sum_chf(deductions.values())]))
        deductions["low_income"] = round(max(0, (81100 if family else 50700) - net_income) * 0.14, 2)
        allowance = 125000 if married else 62500
    return (max(0, sum_chf([gross, -sum_chf(deductions.values())])),
            max(0, sum_chf([review["net_wealth_chf"], -allowance])), deductions), None


def _basic_taxes(canton, income, wealth, married, family, child_deduction=False):
    if canton == "BS":
        first, second = (427200, 635900) if family else (213600, 318000)
        income_tax = _band_tax(income, ((first, 210000), (second - first, 272500), (None, 282500)))
        first, second = (400000, 1200000) if married else (250000, 750000)
        wealth_tax = _band_tax(wealth, ((first, 4500), (second - first, 6500), (None, 7900)))
        if income <= (20000 if married or child_deduction else 14000):
            for cap, factor in ((100000, "0.25"), (200000, "0.50"), (400000, "0.75")):
                if wealth <= cap:
                    wealth_tax *= Decimal(factor)
                    break
        return income_tax, wealth_tax
    if canton == "LU":
        bands = _LU_FAMILY if family else _LU_SINGLE
        ceiling = 1432000 if family else 2106600
        income_tax = _band_tax(income, bands) if income <= ceiling else _decimal(income) * Decimal("0.056" if family else "0.057")
        return income_tax, _decimal(wealth) * Decimal("0.00075")
    return _band_tax(income, _ZG_FAMILY if family else _ZG_SINGLE), _band_tax(wealth, _ZG_WEALTH)


def calculate_cantonal_2027(review, gross, members):
    canton = review["canton"]
    if review["tax_year"] != 2027:
        return {}
    married = review["civil_status"] == "MARRIED"
    family = married or review.get("local_parent_tariff", False)
    if LOCAL_BASES[0] in review:
        income, wealth = (review[key] for key in LOCAL_BASES)
        deductions = {}
        basis = "confirmed_taxable_bases"
    elif canton in ("BS", "LU"):
        bases, reason = _ordinary_bases(review, gross, members, family)
        if bases is None:
            return {"local_tax_pending_reason": reason}
        income, wealth, deductions = bases
        basis = "reviewed_income_estimate"
    else:
        return {"local_tax_pending_reason": "Zug: steuerbares Einkommen und Vermögen für 2027 bestätigen."}

    if canton != "ZG":
        income, wealth = int(income) // 100 * 100, int(wealth) // 1000 * 1000
    income_tax, wealth_tax = _basic_taxes(canton, income, wealth, married, family, review["children_count"] > 0)
    commune = " ".join(review["commune"].casefold().split())
    factors = _MUNICIPAL_FACTORS[canton].get(commune)
    if canton != "BS" and review.get("municipality_multiplier") is not None:
        factors = (_CANTON_FACTOR[canton],) * 2 + (review["municipality_multiplier"],) * 2
    result = {"taxable_income_chf": income, "taxable_wealth_chf": wealth, "itemized_deductions_chf": deductions,
              "local_tax_source": _RULE_SOURCES[canton], "local_tax_basis": basis}
    if factors is None:
        if canton in _CANTON_FACTOR:
            result["cantonal_tax_chf"] = _money(income_tax * _decimal(_CANTON_FACTOR[canton]))
        return {**result, "local_tax_pending_reason": "Steuerfuss der Gemeinde für 2027 bestätigen."}
    if review.get("church_multiplier"):
        return {**result, "local_tax_pending_reason": "Örtliche Gesamtsteuer einschliesslich Kirchensteuer bestätigen."}

    canton_income, canton_wealth, commune_income, commune_wealth = map(_decimal, factors)
    state_income = income_tax * canton_income
    municipal_income = income_tax * commune_income
    combined_wealth = wealth_tax * (canton_wealth + commune_wealth)
    if canton == "LU":
        income_cap = _decimal(income) * Decimal("0.224" if family else "0.228")
        municipal_income = min(municipal_income, max(0, income_cap - state_income))
        combined_wealth = min(combined_wealth, _decimal(wealth) * Decimal("0.003"))
    state, municipal, wealth_due = map(_money, (state_income, municipal_income, combined_wealth))
    return {**result, "cantonal_tax_chf": state, "communal_tax_chf": municipal, "wealth_tax_chf": wealth_due,
            "local_tax_before_withholding_chf": sum_chf([state, municipal, wealth_due])}
