"""Reviewed employment and sole-proprietor schedules for Swiss returns."""

import math
from datetime import date, timedelta

import swiss_tax_math as tax_math


def amount(value, field, *, signed=False):
    if type(value) not in (int, float) or not math.isfinite(value) or (value < 0 and not signed):
        raise ValueError(f"{field} must be a finite {'CHF amount' if signed else 'nonnegative CHF amount'}")
    return round(value, 2)


def sum_chf(values):
    return tax_math.rappen_to_chf(sum(tax_math.chf_to_rappen(value) for value in values))


def standard_work_expenses(net_salary):
    return min(net_salary, max(2000, min(net_salary * 0.03, 4000)))


def _year_date(value, year, field):
    try:
        parsed = date.fromisoformat(value)
        if parsed.year == year and parsed.isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    raise ValueError(f"{field} must be a date in {year} (YYYY-MM-DD)")


def _prior_losses(raw, year, field):
    if not isinstance(raw, list):
        raise ValueError(f"{field}.prior_losses must be a list of confirmed amounts")
    losses = []
    years = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f"{field}.prior_losses entries must be objects")
        origin = item.get("origin_year")
        if type(origin) is not int or not year - 7 <= origin < year:
            raise ValueError("Prior losses must originate in the seven preceding years")
        if origin in years:
            raise ValueError("Duplicate prior loss year within an activity")
        years.add(origin)
        reference = item.get("reference")
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("Provide a source for each confirmed prior loss")
        losses.append({
            "origin_year": origin, "reference": reference.strip(),
            "federal_applied_chf": amount(item.get("federal_applied_chf"), f"{field}.federal_applied_chf"),
            "bern_applied_chf": amount(item.get("bern_applied_chf", 0), f"{field}.bern_applied_chf"),
        })
    return losses


def _review_activity(data, year, field):
    if not isinstance(data, dict):
        raise ValueError(f"{field} must be an activity object")
    identifier = data.get("id")
    kind = data.get("kind")
    pension = data.get("has_pension_fund")
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError(f"{field}.id must identify the activity")
    if kind not in ("employment", "self_employment") or type(pension) is not bool:
        raise ValueError(f"Confirm {field}.kind and {field}.has_pension_fund")
    start = _year_date(data.get("start"), year, f"{field}.start")
    end = _year_date(data.get("end"), year, f"{field}.end")
    if start > end:
        raise ValueError(f"{field}.end cannot precede start")
    activity = {"id": identifier.strip(), "kind": kind, "start": start, "end": end,
                "has_pension_fund": pension}
    if kind == "employment":
        if "prior_losses" in data:
            raise ValueError(f"{field}.prior_losses must be assigned to the business")
        if "salary_withholding_chf" not in data:
            raise ValueError(f"Confirm {field}.salary_withholding_chf as an amount, zero, or null")
        paid = data["salary_withholding_chf"]
        activity["salary_withholding_chf"] = None if paid is None else amount(paid, f"{field}.salary_withholding_chf")
        activity["net_salary_chf"] = amount(data.get("net_salary_chf"), f"{field}.net_salary_chf")
        for key in ("payroll_ahv_chf", "ahv_eligible_income_chf"):
            if key in data:
                activity[key] = amount(data[key], f"{field}.{key}")
        return activity

    closing = _year_date(data.get("closing_date"), year, f"{field}.closing_date")
    if closing < start:
        raise ValueError(f"{field}.closing_date cannot precede start")
    booked = data.get("ahv_in_book_profit")
    if type(booked) is not bool:
        raise ValueError(f"Confirm {field}.ahv_in_book_profit")
    profit = amount(data.get("book_profit_chf"), f"{field}.book_profit_chf", signed=True)
    contributions = amount(data.get("personal_ahv_chf"), f"{field}.personal_ahv_chf")
    adjustment = amount(data.get("tax_adjustments_chf", 0), f"{field}.tax_adjustments_chf", signed=True)
    addback = amount(data.get("pillar_3a_in_book_profit_chf", 0), f"{field}.pillar_3a_in_book_profit_chf")
    ahv_deduction = 0 if booked else contributions
    activity.update(
        closing_date=closing, book_profit_chf=profit, ahv_in_book_profit=booked,
        personal_ahv_chf=contributions, ahv_deducted_chf=ahv_deduction,
        tax_adjustments_chf=adjustment, pillar_3a_in_book_profit_chf=addback,
        taxable_result_chf=sum_chf([profit, adjustment, addback, -ahv_deduction]),
        prior_losses=_prior_losses(data.get("prior_losses", []), year, field),
    )
    return activity


def _inside(when, activities):
    return any(activity["start"] <= when <= activity["end"] for activity in activities)


def _fully_covered(business, overlaps):
    cursor = date.fromisoformat(business["start"])
    end = date.fromisoformat(business["end"])
    for activity in sorted(overlaps, key=lambda item: item["start"]):
        first, last = date.fromisoformat(activity["start"]), date.fromisoformat(activity["end"])
        if first > cursor:
            break
        cursor = max(cursor, last + timedelta(days=1))
        if cursor > end:
            return True
    return False


def _review_payments(raw, activities, year):
    if not isinstance(raw, list):
        raise ValueError("pillar_3a_contributions must be a list")
    payments = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each pillar_3a_contributions entry must be an object")
        when = _year_date(item.get("date"), year, "pillar_3a_contributions.date")
        paid = amount(item.get("amount_chf"), "pillar_3a_contributions.amount_chf")
        reference = item.get("reference", "")
        if not isinstance(reference, str) or not _inside(when, activities):
            raise ValueError("Confirm each 3a payment reference and its date within an activity")
        identity = (when, paid, reference.strip())
        if identity in seen:
            raise ValueError("Duplicate 3a payment in pillar_3a_contributions")
        seen.add(identity)
        payments.append({"date": when, "amount_chf": paid, "reference": reference.strip()})
    return payments


def _pillar_3a(year, jobs, businesses, paid, payments):
    covered = [activity for activity in jobs + businesses if activity["has_pension_fund"]]
    small = tax_math.pillar_3a_limit_chf(year)
    maximum = tax_math.ANNUAL_RULES["federal"][str(year)]["pillar3aWithoutPensionChf"]
    if not covered:
        if any("ahv_eligible_income_chf" not in job for job in jobs):
            if paid:
                raise ValueError("Confirm employment ahv_eligible_income_chf for 3a without a pension fund")
            return {"basis": "unconfirmed", "limit_chf": None, "allowed_chf": 0.0}
        base = sum_chf([job["ahv_eligible_income_chf"] for job in jobs]
                       + [business["taxable_result_chf"] for business in businesses])
        limit = round(tax_math.pillar_3a_limit_chf(year, False, base), 2)
        return {"basis": "no_pension", "eligible_income_chf": base, "limit_chf": limit, "allowed_chf": min(paid, limit)}

    uncovered = []
    for business in businesses:
        overlaps = [activity for activity in covered
                    if business["start"] <= activity["end"] and activity["start"] <= business["end"]]
        if not overlaps:
            uncovered.append(business)
        elif paid and not _fully_covered(business, overlaps):
            raise ValueError("Split the self-employment period at the pension coverage change and confirm each result")
    if not uncovered:
        limit = small if any(activity.get("net_salary_chf", activity.get("taxable_result_chf", 0)) > 0
                             for activity in jobs + businesses) else 0.0
        return {"basis": "pension", "limit_chf": limit, "allowed_chf": min(paid, limit)}
    if paid and (any(activity["kind"] != "employment" for activity in covered)
                 or any(not job["has_pension_fund"] for job in jobs)):
        raise ValueError("Confirm 3a treatment separately for a transition with other pension coverage changes")
    if paid and not payments:
        raise ValueError("Provide dated pillar_3a_contributions for a midyear transition")
    if any(not _inside(item["date"], covered + uncovered) for item in payments):
        raise ValueError("Each 3a payment must match a covered job or an uninsured business period")
    base = sum_chf(business["taxable_result_chf"] for business in uncovered)
    business_limit = round(tax_math.pillar_3a_limit_chf(year, False, base), 2)
    covered_paid = sum_chf(item["amount_chf"] for item in payments if _inside(item["date"], covered))
    return {
        "basis": "transition", "eligible_income_chf": base, "covered_limit_chf": small,
        "uninsured_business_limit_chf": business_limit, "covered_paid_chf": covered_paid,
        "uninsured_business_paid_chf": sum_chf([paid, -covered_paid]),
        "limit_chf": min(maximum, sum_chf([small, business_limit])),
        "allowed_chf": min(maximum, sum_chf([min(covered_paid, small), min(sum_chf([paid, -covered_paid]), business_limit)])),
    }


def review_activities(data, person, year, evidence):
    raw = data["activities"]
    if not isinstance(raw, list):
        raise ValueError(f"{person}.activities must be a list")
    available = {item["file"]: item for item in evidence if item["person"] == person
                 and item["status"] in ("parsed", "manual_evidence", "review")}
    used_files = set()
    used_ids = set()
    used_activities = set()
    used_loss_references = set()
    activities = []
    for index, item in enumerate(raw):
        activity = _review_activity(item, year, f"{person}.activities[{index}]")
        if activity["id"] in used_ids:
            raise ValueError(f"Duplicate activity id for {person}")
        used_ids.add(activity["id"])
        files = item.get("evidence_files", [])
        if not isinstance(files, list):
            raise ValueError("evidence_files must be a list of paths from the joint scan")
        allowed_kinds = (None, "salary") if activity["kind"] == "employment" else (None, "business_accounts", "ahv")
        for name in files:
            if (not isinstance(name, str) or name not in available or name in used_files
                    or available[name].get("kind") not in allowed_kinds):
                raise ValueError(f"Use current-year evidence belonging to {person} once, for its own activity")
            used_files.add(name)
        activity["evidence_files"] = files
        signature = (
            activity["kind"], activity["start"], activity["end"], activity.get("closing_date"),
            activity.get("net_salary_chf"), activity.get("salary_withholding_chf"), activity.get("book_profit_chf"),
        )
        if not files and signature in used_activities:
            raise ValueError(f"Possible duplicate activity for {person}. Link separate evidence for each activity")
        used_activities.add(signature)
        for loss in activity.get("prior_losses", []):
            identity = (loss["origin_year"], loss["reference"].casefold())
            if identity in used_loss_references:
                raise ValueError(f"Duplicate prior loss reference for {person}")
            used_loss_references.add(identity)
        activities.append(activity)
    jobs = [activity for activity in activities if activity["kind"] == "employment"]
    businesses = [activity for activity in activities if activity["kind"] == "self_employment"]
    withheld = [job["salary_withholding_chf"] for job in jobs]
    totals = {
        "net_salary_chf": sum_chf(job["net_salary_chf"] for job in jobs),
        "self_employment_income_chf": sum_chf(business["taxable_result_chf"] for business in businesses),
        "salary_withholding_chf": None if None in withheld else sum_chf(withheld),
    }
    for key in (*totals, "has_pension_fund", "net_earned_income_chf"):
        if key in data:
            raise ValueError(f"Enter {person}.{key} through activities only")
    paid = amount(data.get("pillar_3a_chf"), f"{person}.pillar_3a_chf")
    payments = _review_payments(data.get("pillar_3a_contributions", []), activities, year)
    if "pillar_3a_contributions" in data and paid != sum_chf(item["amount_chf"] for item in payments):
        raise ValueError("pillar_3a_chf must reconcile to the dated contributions")
    if sum_chf(business["pillar_3a_in_book_profit_chf"] for business in businesses) > paid:
        raise ValueError("3a booked as a business expense exceeds the reviewed ordinary 3a payments")
    return {**totals, "activities": activities, "pillar_3a_chf": paid, "pillar_3a_contributions": payments,
            "pillar_3a_review": _pillar_3a(year, jobs, businesses, paid, payments)}
