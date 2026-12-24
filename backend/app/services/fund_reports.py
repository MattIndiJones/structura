"""Reports built exclusively from the frozen result of a published run."""
import csv
import io
import json
import math
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from ..db.fund_models import FundPublication, FundRun


_POSITION_HEADERS = (
    "Portefeuille", "Référence", "Quantité / nominal", "Devise instrument",
    "Valeur interne locale", "Valeur externe locale", "Devise d’arrêté",
    "Taux de change (arrêté / instrument)", "Valeur interne d’arrêté", "Valeur externe d’arrêté",
)
_POSITION_WIDTHS = (58, 155, 72, 53, 73, 73, 52, 66, 78, 78)
_POSITION_NUMBER_COLUMNS = {2, 4, 5, 7, 8, 9}
_POSITION_CURRENCY_COLUMNS = {3, 6}
_POSITION_FX_COLUMN = 7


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


def _archived_fx_rate(fx: dict, instrument_currency: str | None, reporting_currency: str | None):
    if not instrument_currency or not reporting_currency:
        return None
    quote = fx.get(instrument_currency)
    if not isinstance(quote, dict):
        return None
    if (quote.get("from_ccy", instrument_currency) != instrument_currency
            or quote.get("to_ccy", reporting_currency) != reporting_currency):
        return None
    rate = quote.get("rate")
    if type(rate) in (int, float) and math.isfinite(rate) and rate > 0:
        return rate
    return None


def _positions(payload: dict):
    reporting_currency = payload.get("currency")
    fx = payload.get("fx") or {}
    for position in payload.get("positions", ()):
        instrument_currency = position.get("currency")
        yield (
            position.get("portfolio_id"), position.get("reference") or position.get("instrument"),
            position.get("quantity"), instrument_currency, position.get("mtm_local"),
            position.get("external_mtm_local"), reporting_currency,
            _archived_fx_rate(fx, instrument_currency, reporting_currency),
            position.get("mtm"), position.get("external_mtm"),
        )


def _sections(payload: dict) -> list:
    totals = payload.get("totals", {})
    currency = payload.get("currency")
    amount_header = f"Montant ({currency})" if currency else "Montant en devise d’arrêté"
    return [
        ("Synthèse", ("Mesure", amount_header), [
            ("Actif net interne", totals.get("nav")),
            ("P&L interne", totals.get("pnl")),
            ("Valeur externe comparable", totals.get("external_nav")),
            ("Cash attendu", totals.get("pending_cash")),
        ]),
        ("Positions", _POSITION_HEADERS, list(_positions(payload))),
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
        f"Devise d’arrêté {payload.get('currency') or '—'} · Calcul {publication.run_id}"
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
    doc = SimpleDocTemplate(stream, pagesize=landscape(A4) if payload.get("positions") else A4,
                            rightMargin=38, leftMargin=38,
                            topMargin=36, bottomMargin=36, invariant=True)
    elements = [Paragraph(escape(title), styles["Title"]), Paragraph(escape(subtitle), styles["Normal"])]
    for caption, headers, rows in sections:
        if not rows:
            continue
        elements.append(Paragraph(escape(caption), styles["Heading2"]))
        if headers == _POSITION_HEADERS:
            elements.extend((Paragraph(
                "Le taux indique le montant en devise d’arrêté pour une unité de la devise de l’instrument.",
                styles["Normal"],
            ), Spacer(1, 5)))
            table = _pdf_positions(rows, doc.width - 12, styles["BodyText"])
        else:
            data = [[Paragraph(escape(_label(value)), styles["BodyText"]) for value in row]
                    for row in [headers, *rows]]
            table = LongTable(data, colWidths=[(doc.width - 12) / len(headers)] * len(headers), repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E9EEF4")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), .5, colors.HexColor("#B0BECF")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6F8FB")]),
        ]))
        elements.extend((table, Spacer(1, 8)))
    doc.build(elements)
    return stream.getvalue(), "application/pdf"


def _pdf_positions(rows: list, width: float, body_style: ParagraphStyle) -> LongTable:
    compact = ParagraphStyle("Positions", parent=body_style, fontSize=8.5, leading=10.5)
    numeric = ParagraphStyle("PositionAmount", parent=compact, alignment=TA_RIGHT)
    currency = ParagraphStyle("PositionCurrency", parent=compact, alignment=TA_CENTER)
    headers = [Paragraph(f"<b>{escape(label)}</b>", compact) for label in _POSITION_HEADERS]
    headers[_POSITION_FX_COLUMN] = Paragraph("<b>Taux de change</b>", compact)
    data = [headers]
    for row in rows:
        cells = []
        for column, value in enumerate(row):
            label = _label(value)
            style = compact
            if column in _POSITION_NUMBER_COLUMNS:
                if column == _POSITION_FX_COLUMN and value is not None:
                    label = f"{value:.10g}".replace(".", ",")
                label = label.replace(" ", "\u00a0")
                style = numeric
            elif column in _POSITION_CURRENCY_COLUMNS:
                style = currency
            cells.append(Paragraph(escape(label), style))
        data.append(cells)
    weights_total = sum(_POSITION_WIDTHS)
    table = LongTable(data, colWidths=[width * weight / weights_total for weight in _POSITION_WIDTHS], repeatRows=1)
    table.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("LINEBEFORE", (6, 0), (6, -1), .5, colors.HexColor("#B0BECF")),
    ]))
    return table
