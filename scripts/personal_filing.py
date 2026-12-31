"""Reviewed 2027 personal returns with employment and sole-proprietor income."""

from pathlib import Path

import parse_documents
import swiss_tax_math as tax_math
import user_profile
from cantonal_rules_2027 import PORTAL_LINKS
from filing_export import activity_lines, chf, write_filing_zip
from joint_activities import standard_work_expenses, sum_chf
from joint_cantons import settle_filing


def _calculation(review: dict) -> dict:
    member = review["personal"]
    deductions = dict(review["deductions_chf"])
    work = standard_work_expenses(member["net_salary_chf"])
    losses = [loss for activity in member["activities"] for loss in activity.get("prior_losses", [])]
    deductions.update(
        s6=review["childcare_chf"],
        pillar_3a_reviewed=member["pillar_3a_review"]["allowed_chf"],
        work_expenses=member.get("bern_work_expenses_chf", work),
        prior_business_losses=sum_chf(loss["bern_applied_chf"] for loss in losses) if review["canton"] == "BE" else 0,
    )
    federal = {
        "work_expenses": member.get("federal_work_expenses_chf", work),
        "prior_business_losses": sum_chf(loss["federal_applied_chf"] for loss in losses),
    }
    income = sum_chf(member[key] for key in ("net_salary_chf", "self_employment_income_chf", "other_income_chf"))
    external_local = review["canton"] != "BE" or "confirmed_local_tax" in review or "estv_calculation" in review
    calc = tax_math.calculate_swiss_tax(
        gross_income_chf=income, canton=review["canton"], commune=review["commune"],
        civil_status=review["civil_status"], children_count=review["children_count"], tax_year=review["tax_year"],
        insurance_premiums_chf=review["insurance_premiums_chf"], net_wealth_chf=review["net_wealth_chf"],
        deductions=deductions, federal_deduction_overrides_chf=federal,
        parent_tariff=review["parent_tariff"], municipality_multiplier=review["municipality_multiplier"],
        church_tax="REFORMED" if review["church_multiplier"] else "NONE", church_multiplier=review["church_multiplier"],
        federal_only=external_local,
    )
    calc["federal_activity_deductions_chf"] = {**federal, "pillar_3a_reviewed": deductions["pillar_3a_reviewed"]}
    return settle_filing(review, calc, member["salary_withholding_chf"], [member], external_local=external_local)


def _markdown(review: dict, calc: dict) -> str:
    person = review["personal"]
    pillar = person["pillar_3a_review"]
    year = review["tax_year"]
    canton = review["canton"]
    lines = [
        f"# Persönliches Steuerdossier {year} · Entwurf",
        "",
        f"Kanton {canton} · {review['commune']} · {review['civil_status']}",
        "",
        f"- Nettolohn laut Ziffer 11: {chf(person['net_salary_chf'])}",
        f"- Steuerbarer Geschäftserfolg (Gewinn oder Verlust): {chf(person['self_employment_income_chf'])}",
        f"- Übriges Einkommen: {chf(person['other_income_chf'])}",
        f"- Ordentliche 3a-Einzahlungen: {chf(person['pillar_3a_chf'])}",
        f"- Geprüfter 3a-Höchstbetrag / Abzug: {chf(pillar['limit_chf'])} / {chf(pillar['allowed_chf'])}",
        *activity_lines({"Einzelperson": person}, canton),
        "",
        "## Berechnung und Quellensteuer",
        "",
        f"- Einkommen vor den persönlichen Abzügen: {chf(calc['gross_income_chf'])}",
        f"- Nettovermögen: {chf(review['net_wealth_chf'])}",
        f"- Steuerbares Einkommen (Kanton / Bund): {chf(calc['taxable_income_chf'])} / {chf(calc['federal_taxable_income_chf'])}",
        f"- Bundessteuer: {chf(calc['federal_tax_chf'])}",
        f"- Kantonssteuer auf Einkommen: {chf(calc['cantonal_tax_chf'])}",
        f"- Gemeindesteuer auf Einkommen: {chf(calc['communal_tax_chf'])}",
        f"- Vermögenssteuer: {chf(calc['wealth_tax_chf'])}",
        f"- Lokaler Steuerbetrag vor Anrechnung: {chf(calc['local_tax_before_withholding_chf'])}",
        f"- Geschätzte Gesamtsteuer vor Anrechnung: {chf(calc['total_tax_chf'])}",
        f"- Schweizer Quellensteuer auf Lohn zur einmaligen Anrechnung: {chf(calc['salary_withholding_chf'])}",
    ]
    if calc["local_tax_source"]:
        lines.append(f"- Quelle des lokalen Steuerbetrags: {calc['local_tax_source']}")
    if calc.get("local_tax_pending_reason"):
        lines.append(f"- {calc['local_tax_pending_reason']}")
    balance = calc["settlement_balance_chf"]
    if balance is None:
        lines.append("- Der Saldo bleibt offen, bis sowohl der lokale Steuerbetrag als auch die Quellensteuer vorliegen.")
    else:
        label = "Voraussichtliche Rückerstattung" if balance < 0 else "Voraussichtliche Nachzahlung"
        lines.append(f"- **{label}: {chf(abs(balance))}**")
    lines.extend([
        "", "## Abgleich mit der Steuererklärung", "",
        f"Übertragen Sie die Lohnausweise und Geschäftsabschlüsse in die ordentliche Steuererklärung {year}.",
        "Prüfen Sie die AHV-Korrekturen, den persönlichen 3a-Abzug und die Anrechnung der Schweizer Quellensteuer "
        "in der Schlussabrechnung. Erfassen Sie DA-1, provisorische Steuerzahlungen und 3a-Nachzahlungen separat.",
        "", "Belegindex: `evidence.json`. Die Originalbelege verbleiben im lokalen Archiv.",
    ])
    if canton == "BE":
        lines.append("[TaxMe](https://www.taxme.ch)")
    elif canton == "ZH":
        lines.append("[Zürcher Steuererklärung](https://www.zh.ch/de/steuern-finanzen/steuern/steuern-natuerliche-personen/steuererklaerung-natuerliche-personen.html)")
    elif canton in PORTAL_LINKS:
        label, link = PORTAL_LINKS[canton]
        lines.append(f"[{label}]({link})")
    return "\n".join(lines) + "\n"


def generate_personal_dossier(year: int, *, scan: dict | None = None) -> dict:
    scan = scan if scan is not None else parse_documents.scan_personal_documents(year)
    review = user_profile.read_personal_filing(year)
    if review.get("tax_year") != year or review.get("review_token") != scan["review_token"]:
        raise ValueError("The evidence changed. Re-scan and review the personal filing before export")
    calc = _calculation(review)
    content = _markdown(review, calc)
    directory = Path(user_profile.report_dir(year))
    zip_path = directory / f"personal_dossier_{year}.zip"
    write_filing_zip(zip_path, f"steuerdossier_{year}.md", content, {
        "tax_year": year, "evidence": scan["evidence"], "suggested": scan["suggested"],
        "reviewed": {key: value for key, value in review.items() if key != "personal"},
        "personal": review["personal"], "calculation": calc,
    })
    report = user_profile.cmd_save_report(year, "steuerdossier", content)
    return {"status": "SUCCESS", "type": "steuerdossier", "path": report["path"], "zip_path": str(zip_path),
            "content": content, "calculation": calc}
