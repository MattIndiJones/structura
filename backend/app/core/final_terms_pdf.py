"""Render the frozen equity booking as a versioned terms summary."""

from datetime import date
from decimal import Decimal
from html import escape
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, Preformatted, SimpleDocTemplate, Spacer, TableStyle

from .product.models import ProductTerms


FINAL_TERMS_TEMPLATE_VERSION = 1
_BLUE = colors.HexColor("#173653")
_PALE_BLUE = colors.HexColor("#EDF3F7")
_GRAY = colors.HexColor("#435770")


def _display_date(value, *, required=False):
    if not value and not required:
        return "—"
    try:
        return date.fromisoformat(value).strftime("%d/%m/%Y")
    except (TypeError, ValueError) as exc:
        raise ValueError("Une date contractuelle figée manque ou est invalide.") from exc


def _number(value):
    return format(Decimal(str(value)), ",f").translate(str.maketrans({",": " ", ".": ","}))


def _parameter_rows(terms):
    rows = []
    for parameter in terms.parameters:
        label = f"{parameter.description} ({parameter.name})" if parameter.description else parameter.name
        values = parameter.value if isinstance(parameter.value, tuple) else (parameter.value,)
        for rank, value in enumerate(values, 1):
            name = f"{label} · rang {rank}" if parameter.kind == "array" else label
            formatted = _number(Decimal(str(value)) * 100) + " %" if parameter.is_pct else _number(value)
            rows.append((name, formatted))
    return rows


def _schedule_rows(schedule):
    if not isinstance(schedule, dict) or not isinstance(schedule.get("constatations"), list):
        raise ValueError("L’échéancier contractuel n’est pas figé sur ce booking.")
    for observation in schedule["constatations"]:
        yield (
            str(observation.get("calendrier") or "Observation") + f" · {observation['rang']}",
            _display_date(observation.get("date"), required=True),
            _display_date(observation.get("date_paiement")),
            _window(observation),
        )


def _window(window):
    dates = [_display_date(item.get("date"), required=True) for item in window.get("releves", ())]
    reduction = {"AVG": "Moyenne", "MIN": "Minimum", "MAX": "Maximum"}.get(window.get("reduction"), "Relevés")
    return f"{reduction} · " + ", ".join(dates) if dates else "—"


def render_final_terms_pdf(contract: dict, terms: ProductTerms, terms_fingerprint: str, *, fixing=None) -> bytes:
    terms.require_complete()
    schedule = contract.get("schedule")
    observations = list(_schedule_rows(schedule))
    levels = contract.get("underlyings")
    if not isinstance(levels, list) or not levels:
        raise ValueError("Les niveaux initiaux ne sont pas figés sur ce booking.")
    level_rows = []
    for item in levels:
        level = item.get("s0_abs")
        if type(level) not in (int, float) or not Decimal(str(level)).is_finite() or level <= 0:
            raise ValueError("Un niveau initial du booking manque ou est invalide.")
        level_rows.append((item["name"], item.get("ticker") or "—", _number(level)))
    if not contract.get("contrepartie") or contract.get("sens") not in {"achat", "vente"}:
        raise ValueError("La contrepartie ou le sens du booking manque.")

    styles = getSampleStyleSheet()
    styles["Title"].textColor = _BLUE
    styles["Heading2"].textColor = _BLUE
    styles["BodyText"].textColor = _GRAY

    def paragraph(value, style="BodyText"):
        return Paragraph(escape(str(value)), styles[style])

    def table(headers, rows, widths):
        cells = [[paragraph(header) for header in headers]]
        cells.extend([paragraph(value) for value in row] for row in rows)
        block = LongTable(cells, colWidths=widths, repeatRows=1, splitInRow=1, hAlign="LEFT")
        block.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), _PALE_BLUE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.35, _PALE_BLUE),
        ]))
        return block

    reference = contract["reference"]
    version = contract["contract_version"]
    product_version = contract["product_terms_version"]
    direction = "Achat" if contract["sens"] == "vente" else "Vente"
    structure = contract.get("payoff_family") or contract.get("product_type") or "PayScript"
    metadata = (
        ("Structure", structure),
        ("Contrepartie", contract["contrepartie"]),
        ("Sens de la position", direction),
        ("Nominal", f"{_number(contract['nominal'])} {contract['devise']}"),
        ("Prix traité", f"{_number(contract['price_traded'])} % du nominal"),
        ("Négociation", _display_date(contract.get("trade_date"), required=True)),
        ("Fixing initial", _display_date(contract.get("strike_date"), required=True)),
        ("Date de valeur", _display_date(contract.get("value_date"), required=True)),
        ("Maturité", _display_date(contract.get("maturity_date"), required=True)),
        ("Paiement final prévu", _display_date(contract.get("payment_date"))),
    )
    story = [
        paragraph("Term Sheet final", "Title"),
        paragraph(f"{reference} · Deal v{version} · Termes produit v{product_version}", "Heading2"),
        paragraph("Synthèse interne des termes contractuels enregistrés au booking. À rapprocher de la documentation de l’émetteur avant diffusion."),
        Spacer(1, 9),
        table(("Terme", "Valeur enregistrée"), metadata, (160, 350)),
        paragraph("Sous-jacents et niveaux initiaux", "Heading2"),
        table(("Sous-jacent", "Ticker", "Niveau enregistré"), level_rows, (270, 110, 130)),
    ]
    if fixing:
        story.append(paragraph(
            f"Fixing officiel du {_display_date(fixing['event_date'], required=True)} · "
            f"Version {fixing['version']} · Archive n°{fixing['version_id']} · Empreinte {fixing['record_sha256']}"
        ))
    if contract.get("payoff_description"):
        story.append(paragraph(contract["payoff_description"]))
    if contract.get("documentation_reference"):
        story.append(paragraph(f"Référence documentaire · {contract['documentation_reference']}"))
    if terms.parameters:
        story.extend([
            paragraph("Paramètres contractuels", "Heading2"),
            table(("Paramètre", "Valeur"), _parameter_rows(terms), (335, 175)),
        ])
    story.append(paragraph("Échéancier figé", "Heading2"))
    if schedule.get("depart"):
        story.append(paragraph(f"Fenêtre de départ · {_window(schedule['depart'])}"))
    if observations:
        story.append(table(("Constatation", "Date", "Paiement", "Relevés"), observations, (154, 80, 80, 196)))
    else:
        story.append(paragraph("Aucune constatation intermédiaire inscrite à l’échéancier."))
    story.extend([
        paragraph("Annexe · Payoff PayScript archivé", "Heading2"),
        Preformatted(terms.script, styles["Code"], maxLineLength=95),
        paragraph(f"Empreinte des termes · {terms_fingerprint}"),
    ])

    def footer(canvas, document):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(_GRAY)
        canvas.drawString(43, 26, f"{reference} · Deal v{version} · Modèle v{FINAL_TERMS_TEMPLATE_VERSION}")
        canvas.drawRightString(A4[0] - 43, 26, str(document.page))

    pdf = BytesIO()
    document = SimpleDocTemplate(pdf, pagesize=A4, leftMargin=42, rightMargin=42, topMargin=36,
                                 bottomMargin=43, title=f"Term Sheet final · {reference} · v{version}",
                                 author="Structura", invariant=True)
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return pdf.getvalue()
