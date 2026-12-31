"""Prepare a reviewed Swiss joint filing dossier for tax year 2027."""

from pathlib import Path

import parse_documents
import swiss_tax_math as tax_math
import user_profile
from cantonal_rules_2027 import PORTAL_LINKS
from filing_export import activity_lines, chf as _chf, write_filing_zip
from joint_activities import standard_work_expenses, sum_chf
from joint_cantons import settle_filing


def _member_amounts(member: dict, year: int) -> dict:
    net_salary = member["net_salary_chf"]
    earned = sum_chf([net_salary, member["self_employment_income_chf"]])
    qualifying_earned = member.get("net_earned_income_chf", earned)
    pension = member.get("has_pension_fund")
    limit = None
    pillar_review = member.get("pillar_3a_review")
    if pillar_review:
        limit = pillar_review["limit_chf"]
    elif pension is not None and (pension or "net_earned_income_chf" in member):
        limit = tax_math.pillar_3a_limit_chf(year, pension, qualifying_earned) if qualifying_earned > 0 else 0.0
    # Ordinary annual employee allowance. Confirmed local or federal work expenses replace this estimate.
    standard_work = standard_work_expenses(net_salary)
    return {
        **member,
        "earned_income_chf": earned,
        "pillar_3a_limit_chf": limit,
        "pillar_3a_allowed_chf": pillar_review["allowed_chf"] if pillar_review else min(member["pillar_3a_chf"], limit or 0.0),
        "federal_work_expenses_chf": member.get("federal_work_expenses_chf", standard_work),
        "bern_work_expenses_chf": member.get("bern_work_expenses_chf", standard_work),
    }


def _joint_calculation(year: int, review: dict, members: dict) -> dict:
    deductions = {"s6": review["childcare_chf"]}
    federal = {}
    for person, member in members.items():
        # Separate, already capped entries let each person's ordinary 3a amount through once.
        deductions[f"pillar_3a_{person}"] = member["pillar_3a_allowed_chf"]
        key = f"work_expenses_{person}"
        deductions[key] = member["bern_work_expenses_chf"]
        federal[key] = member["federal_work_expenses_chf"]
        losses = [loss for activity in member.get("activities", []) for loss in activity.get("prior_losses", [])]
        if losses:
            key = f"prior_business_losses_{person}"
            deductions[key] = sum_chf(loss["bern_applied_chf"] for loss in losses) if review["canton"] == "BE" else 0
            federal[key] = sum_chf(loss["federal_applied_chf"] for loss in losses)

    earned = sum(member["earned_income_chf"] for member in members.values())
    bern_lower = max(0, min(member["earned_income_chf"] - member["bern_work_expenses_chf"]
                            - member["pillar_3a_allowed_chf"] for member in members.values()))
    federal_lower = max(0, min(member["earned_income_chf"] - member["federal_work_expenses_chf"]
                               - member["pillar_3a_allowed_chf"] for member in members.values()))
    deductions["dual_earner"] = max(0, min(earned * 0.02, 9500, bern_lower))
    federal["dual_earner"] = min(federal_lower, max(8600, min(federal_lower * 0.5, 14100)))

    paid = [member["salary_withholding_chf"] for member in members.values()]
    total_paid = None if None in paid else sum_chf(paid)
    income = sum_chf([earned, *(member["other_income_chf"] for member in members.values())])
    external_local = review["canton"] != "BE" or "confirmed_local_tax" in review or "estv_calculation" in review
    result = tax_math.calculate_swiss_tax(
        gross_income_chf=income,
        canton=review["canton"], commune=review["commune"], civil_status=review["civil_status"],
        children_count=review["children_count"], net_wealth_chf=review["net_wealth_chf"],
        insurance_premiums_chf=review["insurance_premiums_chf"],
        tax_year=year, deductions=deductions, federal_deduction_overrides_chf=federal,
        municipality_multiplier=review["municipality_multiplier"],
        federal_only=external_local,
    )
    result["federal_dual_earner_deduction_chf"] = federal["dual_earner"]
    return settle_filing(review, result, total_paid, list(members.values()), external_local=external_local)


def _dossier_markdown(year: int, review: dict, members: dict, calc: dict) -> str:
    lines = [
        f"# Gemeinsames Steuerdossier {year} · Entwurf",
        "",
        f"Kanton {review['canton']} · {review['commune']} · gemeinsam veranlagt · Kinder: {review['children_count']}",
        "",
        "| Person | Nettolohn (Ziffer 11) | Selbständigkeit | Übriges Einkommen | Ordentliche 3a-Einzahlung | 3a-Höchstbetrag | Abziehbare 3a | Quellensteuer (Ziffer 12) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for person, title in (("primary", "Person 1 (primary)"), ("spouse", "Person 2 (spouse)")):
        member = members[person]
        values = [_chf(member[key]) for key in (
            "net_salary_chf", "self_employment_income_chf", "other_income_chf", "pillar_3a_chf",
            "pillar_3a_limit_chf", "pillar_3a_allowed_chf", "salary_withholding_chf",
        )]
        lines.append("| " + " | ".join([title, *values]) + " |")
    lines.extend(activity_lines(members, review["canton"]))
    lines.extend([
        "",
        "## Gemeinsame Berechnung",
        "",
        f"- Einkommen vor den aufgeführten Abzügen: {_chf(calc['gross_income_chf'])}",
        f"- Nettovermögen: {_chf(review['net_wealth_chf'])}",
        f"- Steuerbares Einkommen (Kanton / Bund): {_chf(calc['taxable_income_chf'])} / {_chf(calc['federal_taxable_income_chf'])}",
        f"- Zweiverdienerabzug (Kanton / Bund): {_chf(calc['itemized_deductions_chf'].get('dual_earner'))} / {_chf(calc['federal_dual_earner_deduction_chf'])}",
        f"- Bundessteuer: {_chf(calc['federal_tax_chf'])}",
        f"- Kantonssteuer: {_chf(calc['cantonal_tax_chf'])}",
        f"- Gemeindesteuer: {_chf(calc['communal_tax_chf'])}",
        f"- Vermögenssteuer: {_chf(calc['wealth_tax_chf'])}",
        f"- Geschätzte Gesamtsteuer vor Anrechnung: {_chf(calc['total_tax_chf'])}",
        f"- Lokaler Steuerbetrag vor Anrechnung: {_chf(calc['local_tax_before_withholding_chf'])}",
        f"- Schweizer Quellensteuer auf Lohn zur einmaligen Anrechnung: {_chf(calc['salary_withholding_chf'])}",
    ])
    if calc["local_tax_source"]:
        lines.append(f"- Quelle der lokalen Berechnung: {calc['local_tax_source']}")
    if calc.get("local_tax_pending_reason"):
        lines.append(f"- {calc['local_tax_pending_reason']}")
    balance = calc["settlement_balance_chf"]
    if balance is None:
        lines.append("- Der Saldo bleibt offen, bis der lokale Steuerbetrag und die Quellensteuer beider Personen bestätigt sind.")
    else:
        label = "Voraussichtliche Rückerstattung" if balance < 0 else "Voraussichtliche Nachzahlung"
        lines.append(f"- **{label}: {_chf(abs(balance))}**")
    lines.extend([
        "",
        "## Abgleich mit der Steuererklärung",
        "",
        f"Öffnen Sie die gemeinsame Erklärung für {year} im kantonalen Portal. Erfassen Sie Lohnausweise, Geschäftsabschlüsse, "
        "AHV-Belege und 3a-Bescheinigungen bei der jeweiligen Person.",
        "Prüfen Sie die gemeinsame Anrechnung der Quellensteuer auf Lohn anhand der Schlussabrechnung. "
        "Ausländische Quellensteuern (DA-1) und 3a-Nachzahlungen für frühere Beitragslücken separat prüfen.",
        "Kirchensteuer, Zürcher Personalsteuer und interkantonale Ausscheidung mit der Behörde abgleichen. "
        "Weitere Verlustvorträge anhand der Veranlagung prüfen.",
        "",
        "Belegindex: `evidence.json`. Originalbelege bleiben in den jeweiligen Jahresordnern.",
        "",
        "[ESTV-Kreisschreiben 18a](https://www.estv.admin.ch/dam/de/sd-web/yQgKmvu80LEr/dbst-ks-2025-1-018a-dv-de.pdf)",
    ])
    if review["canton"] == "BE":
        lines.append("[TaxMe](https://www.taxme.ch) · [Berner NOV-Abrechnung](https://www.taxinfo.sv.fin.be.ch/taxinfo/17b153fb-98d7-40ee-b9f4-288dd5138603)")
    elif review["canton"] == "ZH":
        lines.append("[Zürcher Steuererklärung](https://www.zh.ch/de/steuern-finanzen/steuern/steuern-natuerliche-personen/steuererklaerung-natuerliche-personen.html)")
    elif review["canton"] in PORTAL_LINKS:
        label, link = PORTAL_LINKS[review["canton"]]
        lines.append(f"[{label}]({link})")
    return "\n".join(lines) + "\n"


def generate_joint_dossier(year: int) -> dict:
    scan = parse_documents.scan_joint_documents(year)
    review = user_profile.read_joint_filing(year)
    if review.get("tax_year") != year or review.get("review_token") != scan["review_token"]:
        raise ValueError("The evidence changed. Re-scan and review the joint filing before export")
    members = {person: _member_amounts(review[person], year) for person in parse_documents.JOINT_MEMBERS}
    calculation = _joint_calculation(year, review, members)
    markdown = _dossier_markdown(year, review, members, calculation)

    path = Path(user_profile.report_dir(year)) / f"joint_dossier_{year}.zip"
    write_filing_zip(path, f"joint_dossier_{year}.md", markdown, {
        "tax_year": year, "evidence": scan["evidence"], "suggested": scan["suggested"],
        "reviewed": review, "members": members, "calculation": calculation,
    })
    return {
        "status": "SUCCESS", "tax_year": year, "path": str(path), "content": markdown,
        "members": members, "calculation": calculation,
    }
