"""Excel snapshot of a completed VaR study's published ES and scenario tails."""
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from .risk_scope import archived_data_scope
from .var_engine import FX_SCENARIO_MODEL


METHODS = {"historical": "Historique", "parametric": "Paramétrique"}
EUR = '#,##0.00;[Red]-#,##0.00;0.00'
PERCENT = '0.00%;[Red]-0.00%;0.00%'
POINTS = '+0.00;[Red]-0.00;0.00'
HEADER_FILL = PatternFill("solid", fgColor="EAF0F5")
SUMMARY_FILL = PatternFill("solid", fgColor="F2F5F8")
BODY_FONT = Font(name="Helvetica Neue", size=10, color="233B50")
EMPHASIS_FONT = Font(name="Helvetica Neue", size=10, color="233B50", bold=True)
NOTE_FONT = Font(name="Helvetica Neue", size=10, color="526574", italic=True)
TITLE_FONT = Font(name="Helvetica Neue", size=14, color="233B50", bold=True)
TITLE_RULE = Border(bottom=Side(style="thin", color="C4D7E5"))
MIDDLE = Alignment(vertical="center")
CENTER = Alignment(vertical="center", horizontal="center")


def _append(sheet, values, *, font=BODY_FONT, fill=None, alignment=MIDDLE, formats=(), border=None):
    row = [None]
    for index, value in enumerate(values):
        cell = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cell.font = font
        cell.alignment = alignment
        if fill:
            cell.fill = fill
        if border:
            cell.border = border
        if index < len(formats) and formats[index]:
            cell.number_format = formats[index]
        row.append(cell)
    sheet.append(row)


def _table(workbook, name, title, caption, notes, headers, widths, count, *, freeze=None):
    sheet = workbook.create_sheet(name)
    sheet.sheet_view.showGridLines = False
    sheet.sheet_format.defaultRowHeight = 14
    sheet.column_dimensions["A"].width = 2
    sheet.row_dimensions[2].height = 21
    sheet.row_dimensions[7].height = 20
    for column, width in enumerate(widths, start=2):
        sheet.column_dimensions[get_column_letter(column)].width = width
    if freeze:
        sheet.freeze_panes = freeze
    sheet.auto_filter.ref = f"B7:{get_column_letter(len(headers) + 1)}{7 + count}"
    sheet.append([None])
    _append(sheet, [title, *([None] * (len(headers) - 1))], font=TITLE_FONT, border=TITLE_RULE)
    _append(sheet, [name])
    sheet.append([None])
    _append(sheet, [caption], font=NOTE_FONT)
    _append(sheet, [notes], font=NOTE_FONT)
    _append(sheet, headers, font=EMPHASIS_FONT, fill=HEADER_FILL, alignment=CENTER)
    return sheet


def build_var_es_workbook(label: str, batch_id: int, params: dict, details: dict, reduced: bool) -> bytes:
    workbook = Workbook(write_only=True)
    workbook.calculation = CalcProperties(calcMode="autoNoTable", iterate=True, iterateCount=100, iterateDelta=.001)
    historical, parametric = (details[method] for method in METHODS)
    historical_loss = {row["deal_id"]: round(row["loss_eur"] * 100) for row in historical["es_contributions"]}
    deals = sorted(parametric["es_contributions"], key=lambda row: -abs(
        round(row["loss_eur"] * 100) - historical_loss[row["deal_id"]],
    ))
    published_hist, published_param = (round(block["es_eur"] * 100) for block in (historical, parametric))
    total_delta = published_param - published_hist

    origin = archived_data_scope(params, require_view=True)
    scope = {"UAT": "Recette UAT", "PRODUCTION": "Production"}.get(origin, "Historique non qualifié")
    if reduced:
        scope += " | Périmètre calculable après exclusions"
    asof = (params.get("market_data") or {}).get("asof_effective")
    try:
        asof_label = f"Marché au {date.fromisoformat(asof).strftime('%d/%m/%Y')}"
    except (TypeError, ValueError):
        asof_label = "Date de marché indisponible"
    confidence = f"{100 * params.get('confidence', .95):g}".replace(".", ",")
    caption = f"{label} | Étude n° {batch_id} | {scope}"
    fx_scenarios = params.get("fx_model") == FX_SCENARIO_MODEL and bool(params.get("fx_coverage"))
    if fx_scenarios:
        caption += " | Change choqué"
    elif not params.get("fx_model"):
        caption += " | Conversion à change figé"
    comparison = _table(workbook, "Comparatif ES", "Comparaison des contributions à l’Expected Shortfall", caption,
                        f"{asof_label} | Confiance {confidence} % | Horizon {params.get('horizon_days', 1)} j",
                        ("Deal", "Historique (EUR)", "Paramétrique (EUR)", "Écart (EUR)", "Part de l’écart (%)"),
                        (58, 23, 24, 21, 22), len(deals))

    def comparison_row(reference, hist, param, *, summary=False):
        delta = param - hist
        _append(comparison, (reference, hist / 100, param / 100, delta / 100,
                            delta / total_delta if total_delta else "n.d."),
                font=EMPHASIS_FONT if summary else BODY_FONT, fill=SUMMARY_FILL if summary else None,
                formats=(None, EUR, EUR, EUR, PERCENT))

    for deal in deals:
        comparison_row(deal["reference"], historical_loss[deal["deal_id"]], round(deal["loss_eur"] * 100))
    hist_rounding = published_hist - sum(historical_loss.values())
    param_rounding = published_param - sum(round(row["loss_eur"] * 100) for row in deals)
    if hist_rounding or param_rounding:
        comparison_row("Arrondi des contributions", hist_rounding, param_rounding, summary=True)
    comparison_row("Total portefeuille", published_hist, published_param, summary=True)
    comparison.append([None])
    _append(comparison, ["Écart = paramétrique − historique. Part = écart du deal / écart du portefeuille."], font=NOTE_FONT)
    _append(comparison, ["Les contributions sont arrondies au centime par méthode avant comparaison."], font=NOTE_FONT)

    tails = [details[method]["es_tails"] for method in METHODS]
    n_scenarios = sum(len(rows) for tail in tails for rows in tail.values())
    n_shocks = sum(len(row["shocks"] or []) for tail in tails for rows in tail.values() for row in rows)
    n_fx = sum(len(row.get("fx_pct", {})) for tail in tails for rows in tail.values() for row in rows)
    scenarios = _table(workbook, "Scénarios ES", "Scénarios qui expliquent l’écart d’ES par deal", caption,
                       "Effet sur l’écart = perte × poids ES. Le paramétrique est ajouté et l’historique est soustrait.",
                       ("Deal", "Méthode", "Scénario", "Rang portefeuille", "Poids dans l’ES (%)", "Perte portefeuille (EUR)",
                        "Perte du deal (EUR)", "Effet sur l’écart (EUR)", "Chocs archivés"),
                       (58, 19, 23, 21, 22, 30, 25, 28, 22), n_scenarios, freeze="C8")
    shocks = _table(workbook, "Chocs par sous-jacent", "Chocs par sous-jacent appliqués à chaque deal", caption,
                    "Les colonnes Deal, Méthode et Scénario identifient la ligne de la feuille Scénarios ES.",
                    ("Deal", "Méthode", "Scénario", "Sous-jacent", "Ticker", "Choc spot (%)", "Choc vol (pts)"),
                    (58, 19, 23, 30, 16, 20, 20), n_shocks, freeze="C8")
    fx = _table(workbook, "Chocs de change", "Effet de change par deal et scénario", caption,
                "L’effet de change utilise la valeur sous choc dans la devise du deal.",
                ("Deal", "Méthode", "Scénario", "Paire", "Choc (%)", "Effet change sur le P&L (EUR)"),
                (58, 19, 23, 22, 18, 30), n_fx, freeze="C8") if fx_scenarios else None

    for deal in deals:
        deal_id = deal["deal_id"]
        for method, method_label in METHODS.items():
            for row in details[method]["es_tails"][deal_id]:
                key = (deal["reference"], method_label, row["scenario_key"])
                factors = row["shocks"]
                status = "Indisponibles" if factors is None else "Disponibles" if factors or row.get("fx_pct") else "Aucun choc"
                _append(scenarios, (*key, row["rank"], row["weight"], row["portfolio_loss_eur"],
                                    row["deal_loss_eur"], row["gap_impact_eur"], status),
                        formats=(None, None, None, "0", PERCENT, EUR, EUR, EUR))
                for shock in factors or ():
                    _append(shocks, (*key, shock["name"], shock["ticker"], shock["spot_pct"] / 100, shock["vol_pts"]),
                            formats=(None, None, None, None, None, PERCENT, POINTS))
                if fx is not None:
                    for currency, pct in row.get("fx_pct", {}).items():
                        _append(fx, (*key, f"{currency}/EUR", pct / 100, row["fx_delta_eur"]),
                                formats=(None, None, None, None, PERCENT, EUR))

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
