"""Reports built exclusively from the frozen result of a published run."""
import csv
import io
import json
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from ..db.fund_models import FundPublication, FundRun


def _label(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return str(value)


def _safe_csv(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def _sections(payload: dict) -> list:
    totals = payload.get("totals", {})
    return [
        ("Synthèse", ("Mesure", "Montant"), [
            ("Actif net interne", totals.get("nav")),
            ("P&L interne", totals.get("pnl")),
            ("Valeur externe comparable", totals.get("external_nav")),
            ("Cash attendu", totals.get("pending_cash")),
        ]),
        ("Positions", ("Portefeuille", "Référence", "Quantité", "Devise", "Valeur interne", "Valeur externe"), [
            (p.get("portfolio_id"), p.get("reference") or p.get("instrument"), p.get("quantity"),
             p.get("currency"), p.get("mtm"), p.get("external_mtm"))
            for p in payload.get("positions", [])
        ]),
        ("Trésorerie", ("Portefeuille", "Devise", "Confirmé", "Attendu", "Projeté"), [
            (p.get("portfolio_id"), p.get("currency"), p.get("balance"), p.get("pending"), p.get("projected"))
            for p in payload.get("cash", [])
        ]),
        ("Facteurs", ("Facteur", "Mesure", "Unité", "Net", "Brut"), [
            (r.get("label") or r.get("factor"), r.get("measure"), r.get("unit"), r.get("net"), r.get("gross"))
            for r in payload.get("risk_by_factor", [])
        ]),
        ("Scénarios", ("Scénario", "Impact", "% actif net", "Lignes manquantes"), [
            (s.get("label"), s.get("net"), s.get("pct_nav"), len(s.get("missing") or []))
            for s in payload.get("scenarios", [])
        ]),
        ("Limites", ("Mesure", "Valeur", "Limite", "Unité", "État"), [
            (row.get("label"), row.get("value"), row.get("limit"), row.get("unit"), row.get("status"))
            for row in payload.get("limits", [])
        ]),
        ("Couverture", ("Mesure", "Nombre"), [
            (label, payload.get("coverage", {}).get(key)) for key, label in
            (("positions", "Positions"), ("internal", "Valorisations internes"),
             ("external", "Valorisations externes"), ("risk", "Positions couvertes en risque"))
        ]),
        ("Exceptions", ("Portefeuille", "Position", "Diagnostic"), [
            (row.get("portfolio_id"), row.get("position_key"), row.get("message"))
            for row in payload.get("exceptions", [])
        ]),
        ("Décisions", ("Portefeuille", "Sujet", "État", "Commentaire"), [
            (row.get("portfolio_id"), row.get("subject"), row.get("state"), row.get("note"))
            for row in payload.get("decisions", [])
        ]),
    ]


def render_fund_publication(publication: FundPublication, run: FundRun, format: str) -> tuple[bytes, str]:
    payload = json.loads(run.result_json)
    title = f"Arrêté de gestion · {payload.get('fund_name') or f'Fonds {publication.fund_id}'}"
    subtitle = (
        f"{publication.as_of_date.isoformat()} · Version {publication.version} · "
        f"{payload.get('currency') or '—'} · Calcul {publication.run_id}"
    )
    sections = _sections(payload)
    if format == "csv":
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, delimiter=";")
        writer.writerow([_safe_csv(title), subtitle])
        for caption, headers, rows in sections:
            writer.writerow([])
            writer.writerow([caption])
            writer.writerow(headers)
            writer.writerows([_safe_csv(value) for value in row] for row in rows)
        return stream.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"

    stream = io.BytesIO()
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(stream, pagesize=A4, rightMargin=38, leftMargin=38,
                            topMargin=36, bottomMargin=36, invariant=True)
    elements = [Paragraph(escape(title), styles["Title"]), Paragraph(escape(subtitle), styles["Normal"])]
    for caption, headers, rows in sections:
        if not rows:
            continue
        elements.append(Paragraph(escape(caption), styles["Heading2"]))
        data = [[Paragraph(escape(_label(value)), styles["BodyText"]) for value in row]
                for row in [headers, *rows]]
        table = LongTable(data, colWidths=[doc.width / len(headers)] * len(headers), repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E9EEF4")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), .5, colors.HexColor("#B0BECF")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6F8FB")]),
        ]))
        elements.extend((table, Spacer(1, 8)))
    doc.build(elements)
    return stream.getvalue(), "application/pdf"
