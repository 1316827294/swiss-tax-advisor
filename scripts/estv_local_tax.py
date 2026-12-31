"""Optional official Swiss tax calculator for confirmed taxable bases."""

import argparse
import json
from urllib.request import Request, urlopen

from joint_activities import amount, sum_chf


SOURCE = "https://swisstaxcalculator.estv.admin.ch/"
_API = SOURCE + "delegate/ost-integration/v1/lg-proxy/operation/c3b67379_ESTV/"
_CONFESSIONS = {"reformed": 1, "roman_catholic": 2, "christ_catholic": 3, "none": 4}


def _request(operation, payload):
    request = Request(_API + operation, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)["response"]


def _normalized(value):
    return " ".join(value.casefold().split())


def review_estv_inputs(data):
    settings = data["estv_calculation"]
    location = settings.get("location_id") if isinstance(settings, dict) else None
    if type(location) is not int or location <= 0:
        raise ValueError("Confirm the official ESTV location_id")
    ages = settings.get("children_ages", [])
    if (not isinstance(ages, list) or len(ages) != data["children_count"]
            or any(type(age) is not int or not 0 <= age <= 120 for age in ages)):
        raise ValueError("Confirm ESTV children_ages for the children in the local calculation")
    confessions = settings.get("confessions")
    count = 2 if data["civil_status"] == "MARRIED" else 1
    if (not isinstance(confessions, list) or len(confessions) != count
            or any(not isinstance(item, str) or item not in _CONFESSIONS for item in confessions)):
        raise ValueError("Confirm the ESTV confessions for each taxpayer, including 'none' when applicable")
    return {"location_id": location, "children_ages": ages, "confessions": confessions}


def calculate_estv_local_tax(review, income, wealth):
    year = review["tax_year"]
    settings = review["estv_calculation"]
    try:
        years = _request("API_getTaxYearRange", {"Calculator": 1})
        if not years["MinYear"] <= year <= years["MaxYear"]:
            return {"local_tax_pending_reason": f"ESTV: Die ordentliche Berechnung für {year} ist noch nicht freigegeben."}
        confessions = [_CONFESSIONS[item] for item in settings["confessions"]]
        raw = _request("API_calculateSimpleTaxes", {
            "SimKey": None, "TaxYear": year, "TaxLocationID": settings["location_id"],
            "Relationship": 2 if review["civil_status"] == "MARRIED" else 1,
            "Confession1": confessions[0], "Confession2": confessions[1] if len(confessions) == 2 else 0,
            "Children": [{"Age": age} for age in settings["children_ages"]],
            "TaxableIncomeCanton": round(income), "TaxableFortune": round(wealth), "TaxableIncomeFed": 0,
        })
        location = raw["Location"]
        commune = location.get("BfsName") or location["City"]
        if (raw.get("TaxYear", year) != year or location["Canton"] != review["canton"]
                or location["TaxLocationID"] != settings["location_id"]
                or _normalized(commune) != _normalized(review["commune"])):
            return {"local_tax_pending_reason": "ESTV: Steuerjahr oder Gemeinde stimmt nicht mit der bestätigten Angabe überein."}
        values = {key: amount(raw[key], key) for key in (
            "IncomeTaxFed", "IncomeTaxCanton", "IncomeTaxCity", "IncomeTaxChurch", "FortuneTaxCanton",
            "FortuneTaxCity", "FortuneTaxChurch", "PersonalTax", "TaxCredit", "TotalTax", "TotalNetTax",
        )}
        cantonal, municipal = values["IncomeTaxCanton"], values["IncomeTaxCity"]
        wealth_due = sum_chf(values[key] for key in ("FortuneTaxCanton", "FortuneTaxCity"))
        church = sum_chf(values[key] for key in ("IncomeTaxChurch", "FortuneTaxChurch"))
        personal = values["PersonalTax"]
        if (values["IncomeTaxFed"] or values["TotalTax"] != sum_chf([cantonal, municipal, wealth_due, church, personal])
                or values["TotalNetTax"] != sum_chf([values["TotalTax"], -values["TaxCredit"]])):
            raise ValueError("Inconsistent official tax amounts")
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return {"local_tax_pending_reason": "ESTV: Die amtliche Berechnung konnte nicht bestätigt werden."}
    return {
        "taxable_income_chf": round(income), "taxable_wealth_chf": round(wealth),
        "cantonal_tax_chf": cantonal, "communal_tax_chf": municipal, "wealth_tax_chf": wealth_due,
        "church_tax_chf": church, "personal_tax_chf": personal, "local_tax_credit_chf": values["TaxCredit"],
        "local_tax_before_withholding_chf": values["TotalNetTax"], "local_tax_basis": "estv_confirmed_taxable_bases",
        "local_tax_source": SOURCE,
    }


def main():
    parser = argparse.ArgumentParser(description="Look up Swiss municipalities and postal districts in the ESTV calculator")
    parser.add_argument("place", nargs="?", help="Municipality name or postal code")
    parser.add_argument("canton", nargs="?", help="Two-letter canton code")
    parser.add_argument("--supported-years", action="store_true", help="Show the published income and wealth tax years")
    args = parser.parse_args()
    if not args.supported_years and (not args.place or not args.canton):
        parser.error("Provide a place and canton or use --supported-years")
    try:
        if args.supported_years:
            result = _request("API_getTaxYearRange", {"Calculator": 1})
        else:
            places = _request("API_searchLocation", {"Search": args.place, "Language": 1, "TaxYear": 2027})
            result = [{"location_id": row["TaxLocationID"], "postcode": row["ZipCode"],
                       "commune": row["BfsName"] or row["City"], "postal_district": row["City"]}
                      for row in places if row["Canton"] == args.canton.upper()]
    except (OSError, KeyError, TypeError, ValueError):
        parser.error("The ESTV lookup is unavailable")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
