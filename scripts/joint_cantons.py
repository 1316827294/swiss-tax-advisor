"""Local 2027 tax calculation and settlement for reviewed Swiss returns."""

from decimal import Decimal, ROUND_HALF_UP

from cantonal_rules_2027 import LOCAL_BASES, SUPPORTED_CANTONS, calculate_cantonal_2027
from estv_local_tax import calculate_estv_local_tax, review_estv_inputs
from joint_activities import amount, sum_chf
from swiss_tax_math import CANTON_26_CONFIG


CANTONS = tuple(CANTON_26_CONFIG)

# Zurich StG §§35/47, inflation-adjusted from 2026. Rates in basis points.
_ZH_INCOME = ((14100, 0), (6400, 200), (8100, 300), (9800, 400), (11200, 500), (14500, 600),
              (32200, 700), (32400, 800), (48500, 900), (57900, 1000), (62900, 1100),
              (72600, 1200), (None, 1300))
_ZH_WEALTH = ((161000, 0), (242000, 5), (402000, 10), (646000, 15), (967000, 20),
              (967000, 25), (None, 30))
_ZH_SINGLE_INCOME = ((7000, 0), (5000, 200), (4800, 300), (8000, 400), (9700, 500), (11200, 600),
                     (13100, 700), (17600, 800), (34000, 900), (33700, 1000), (53300, 1100),
                     (69300, 1200), (None, 1300))
_ZH_SINGLE_WEALTH = ((81000, 0), (241000, 5), (404000, 10), (645000, 15), (968000, 20),
                     (965000, 25), (None, 30))
_ZH_BASES = ("zurich_taxable_income_chf", "zurich_taxable_wealth_chf")


def review_local_inputs(data, year):
    canton = data["canton"]
    has_zurich_bases = any(key in data for key in _ZH_BASES)
    has_confirmed_tax = "confirmed_local_tax" in data
    if "estv_calculation" in data:
        if has_confirmed_tax or has_zurich_bases or data.get("municipality_multiplier") is not None:
            raise ValueError("Use the ESTV calculation separately from local tax totals, Zurich bases and manual multipliers")
        return {"estv_calculation": review_estv_inputs(data),
                **{key: amount(data.get(key), key) for key in LOCAL_BASES}}
    regional = {}
    if any(key in data for key in LOCAL_BASES):
        if canton not in SUPPORTED_CANTONS or has_confirmed_tax or has_zurich_bases:
            raise ValueError("Use local taxable bases only for BS, LU or ZG, separately from an official local total")
        regional.update({key: amount(data.get(key), key) for key in LOCAL_BASES})
    for key, allowed_cantons in (("local_parent_tariff", SUPPORTED_CANTONS),
                                 ("local_no_pension_contributions", ("LU",))):
        if key in data:
            if canton not in allowed_cantons or type(data[key]) is not bool:
                raise ValueError(f"Confirm {key} for an applicable canton")
            regional[key] = data[key]
    if "local_minor_children_count" in data:
        count = data["local_minor_children_count"]
        if canton != "BS" or type(count) is not int or not 0 <= count <= data["children_count"]:
            raise ValueError("Confirm local_minor_children_count for Basel-Stadt")
        regional["local_minor_children_count"] = count
    if has_zurich_bases:
        if canton != "ZH" or has_confirmed_tax or data.get("municipality_multiplier") is None:
            raise ValueError("Use Zurich taxable bases with its municipality_multiplier or a confirmed local tax")
        bases = {key: amount(data.get(key), key) for key in _ZH_BASES}
        if "zurich_parent_tariff" in data:
            parent = data["zurich_parent_tariff"]
            if type(parent) is not bool or (parent and not data["children_count"]):
                raise ValueError("Confirm zurich_parent_tariff and the eligible children")
            bases["zurich_parent_tariff"] = parent
        return bases
    if has_confirmed_tax:
        local = data["confirmed_local_tax"]
        source = local.get("source") if isinstance(local, dict) else None
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Provide a source for confirmed_local_tax before withholding")
        if local.get("tax_year") != year:
            raise ValueError(f"Confirm the local tax amount belongs to tax year {year}")
        return {"confirmed_local_tax": {"source": source.strip(), "tax_year": year,
                                        "before_withholding_chf": amount(local.get("before_withholding_chf"),
                                                                         "confirmed_local_tax.before_withholding_chf")}}
    return regional


def _zurich_basic(base, bands, rate_scale):
    remaining = base
    tax_units = 0
    for width, rate in bands:
        portion = remaining if width is None else min(width, remaining)
        tax_units += portion * rate
        remaining -= portion
        if not remaining:
            break
    # Truncate the effective percentage/per-mille rate to three decimals, then the basic tax to francs.
    effective_rate = tax_units * (rate_scale // 10000) // base if base else 0
    return base * effective_rate // rate_scale


def _zurich_scaled(basic, multiplier):
    units = (basic * Decimal(str(multiplier)) * 20).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return float(units / 20)


def local_tax(review, gross, members):
    result = dict(taxable_income_chf=None, taxable_wealth_chf=None, cantonal_tax_chf=None,
                  communal_tax_chf=None, wealth_tax_chf=None, local_tax_before_withholding_chf=None,
                  local_tax_source=None, local_tax_basis=None, local_tax_pending_reason=None, itemized_deductions_chf={})
    if "confirmed_local_tax" in review:
        local = review["confirmed_local_tax"]
        result.update(local_tax_before_withholding_chf=local["before_withholding_chf"], local_tax_basis="confirmed_local_total",
                      local_tax_source=local["source"])
    elif "estv_calculation" in review:
        result.update(calculate_estv_local_tax(review, *(review[key] for key in LOCAL_BASES)))
    elif review["canton"] == "ZH" and _ZH_BASES[0] in review:
        income = int(review[_ZH_BASES[0]]) // 100 * 100
        wealth = int(review[_ZH_BASES[1]]) // 1000 * 1000
        family_tariff = review.get("civil_status") == "MARRIED" or review.get("zurich_parent_tariff", False)
        basic_income = _zurich_basic(income, _ZH_INCOME if family_tariff else _ZH_SINGLE_INCOME, 100000)
        basic_wealth = _zurich_basic(wealth, _ZH_WEALTH if family_tariff else _ZH_SINGLE_WEALTH, 1000000)
        municipal_factor = review["municipality_multiplier"]
        cantonal_total = _zurich_scaled(basic_income + basic_wealth, 0.95)
        municipal_total = _zurich_scaled(basic_income + basic_wealth, municipal_factor)
        cantonal_income = _zurich_scaled(basic_income, 0.95)
        municipal_income = _zurich_scaled(basic_income, municipal_factor)
        local_total = sum_chf([cantonal_total, municipal_total])
        result.update(taxable_income_chf=income, taxable_wealth_chf=wealth, cantonal_tax_chf=cantonal_income,
                      communal_tax_chf=municipal_income, wealth_tax_chf=sum_chf([local_total, -cantonal_income, -municipal_income]),
                      local_tax_before_withholding_chf=local_total,
                      local_tax_basis="confirmed_taxable_bases",
                      local_tax_source="Zürich StG §§ 35/47, Steuerfuss 2027 und bestätigte Steuerfaktoren")
    elif review["canton"] in SUPPORTED_CANTONS:
        result.update(calculate_cantonal_2027(review, gross, members))
    return result


def settle_filing(review, result, paid, members, *, external_local):
    if external_local:
        local = local_tax(review, result["gross_income_chf"], members)
        local_amount = local["local_tax_before_withholding_chf"]
        result.update(local, total_tax_chf=None if local_amount is None else sum_chf([result["federal_tax_chf"], local_amount]))
    else:
        result["local_tax_before_withholding_chf"] = sum_chf(
            result[key] for key in ("cantonal_tax_chf", "communal_tax_chf", "wealth_tax_chf", "church_tax_chf"))
        result["local_tax_source"] = "Bern 2027"
        result["local_tax_basis"] = "reviewed_income_estimate"
    total = result["total_tax_chf"]
    result.update(salary_withholding_chf=paid,
                  settlement_balance_chf=None if total is None or paid is None else sum_chf([total, -paid]))
    return result
