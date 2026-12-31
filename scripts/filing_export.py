"""Export reviewed activities and supporting evidence for Swiss tax returns."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile


def chf(amount: float | None) -> str:
    return "Noch zu bestätigen" if amount is None else f"CHF {amount:,.2f}"


def activity_lines(members: dict, canton: str) -> list[str]:
    if not any("activities" in member for member in members.values()):
        return []
    lines = ["", "## Tätigkeiten und AHV pro Person", "",
             "| Person | Tätigkeit / Zeitraum | Nettolohn oder steuerbarer Erfolg | AHV laut Beleg | AHV zusätzlich abgezogen | 3a-Aufrechnung | Quellensteuer |",
             "|---|---|---:|---:|---:|---:|---:|"]
    losses = []
    for person, member in members.items():
        for activity in member.get("activities", []):
            title = activity["id"].replace("|", r"\|").replace("\n", " ")
            period = f"{activity['start']} bis {activity['end']}"
            pension = "mit PK" if activity["has_pension_fund"] else "ohne PK"
            if activity["kind"] == "employment":
                kind = "Angestellt"
                figures = [activity["net_salary_chf"], activity.get("payroll_ahv_chf"), 0, 0]
                withholding = chf(activity["salary_withholding_chf"])
            else:
                kind = "Selbständig"
                figures = [activity[key] for key in ("taxable_result_chf", "personal_ahv_chf",
                                                      "ahv_deducted_chf", "pillar_3a_in_book_profit_chf")]
                withholding = "—"
                losses.extend((person, title, loss) for loss in activity.get("prior_losses", []))
            lines.append("| " + " | ".join([person, f"{title} ({kind}, {period}, {pension})",
                                            *(chf(value) for value in figures), withholding]) + " |")
    if losses:
        lines.extend(["", "### Bestätigte Verlustvorträge", ""])
        for person, title, loss in losses:
            cantonal = f", Bern {chf(loss['bern_applied_chf'])}" if canton == "BE" else ""
            lines.append(f"- {person} · {title} · {loss['origin_year']}: "
                         f"Bund {chf(loss['federal_applied_chf'])}{cantonal} · {loss['reference']}")
    for person, member in members.items():
        pillar = member.get("pillar_3a_review", {})
        if pillar.get("basis") == "transition":
            lines.append(f"\n- {person}, 3a beim Tätigkeitswechsel: mit Pensionskasse "
                         f"{chf(pillar['covered_paid_chf'])} von {chf(pillar['covered_limit_chf'])}, "
                         f"selbständig ohne Pensionskasse {chf(pillar['uninsured_business_paid_chf'])} "
                         f"von {chf(pillar['uninsured_business_limit_chf'])}.")
    return lines


def write_filing_zip(path: Path, markdown_name: str, markdown: str, manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        with ZipFile(temp_path, mode="w", compression=ZIP_DEFLATED) as archive:
            archive.writestr(markdown_name, markdown)
            archive.writestr("evidence.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
