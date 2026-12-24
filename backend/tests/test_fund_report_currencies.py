import csv
import io
import json
import re
from datetime import date

from reportlab import rl_config

from backend.app.db.fund_models import FundPublication, FundRun
from backend.app.services.fund_reports import render_fund_publication


def _render(payload: dict, format: str) -> tuple[bytes, str]:
    publication = FundPublication(fund_id=1, run_id=7, as_of_date=date(2026, 12, 22),
                                  version=2, published_by=1)
    return render_fund_publication(publication, FundRun(result_json=json.dumps(payload)), format)


def _position_rows(payload: dict) -> list[dict]:
    content, content_type = _render(payload, "csv")
    assert content_type == "text/csv; charset=utf-8"
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
    header = rows.index(["Positions"]) + 1
    end = rows.index([], header)
    return [dict(zip(rows[header], row)) for row in rows[header + 1:end]]


def test_fund_csv_distinguishes_local_and_reporting_currency():
    rows = _position_rows({
        "currency": "EUR",
        "fx": {
            "USD": {"from_ccy": "USD", "to_ccy": "EUR", "rate": 0.923456789012},
            "CHF": {"from_ccy": "CHF", "to_ccy": "EUR", "rate": 1.06},
        },
        "positions": [
            {"portfolio_id": 1, "reference": "NOTE-USD", "quantity": 10000, "currency": "USD",
             "mtm_local": 10000, "external_mtm_local": 9500, "mtm": 9234.56789012,
             "external_mtm": 8772.839495614},
            {"portfolio_id": 2, "reference": "NOTE-CHF", "quantity": 5000, "currency": "CHF",
             "mtm_local": 5000, "external_mtm_local": 5100, "mtm": 5300, "external_mtm": 5406},
        ],
    })

    assert rows == [
        {"Portefeuille": "1", "Référence": "NOTE-USD", "Quantité / nominal": "10000", "Devise instrument": "USD",
         "Valeur interne locale": "10000", "Valeur externe locale": "9500", "Devise d’arrêté": "EUR",
         "Taux de change (arrêté / instrument)": "0.923456789012", "Valeur interne d’arrêté": "9234.56789012",
         "Valeur externe d’arrêté": "8772.839495614"},
        {"Portefeuille": "2", "Référence": "NOTE-CHF", "Quantité / nominal": "5000", "Devise instrument": "CHF",
         "Valeur interne locale": "5000", "Valeur externe locale": "5100", "Devise d’arrêté": "EUR",
         "Taux de change (arrêté / instrument)": "1.06", "Valeur interne d’arrêté": "5300",
         "Valeur externe d’arrêté": "5406"},
    ]


def test_fund_csv_preserves_legacy_marks_without_inventing_local_values_or_fx():
    rows = _position_rows({
        "currency": "EUR",
        "fx": {"CHF": {"from_ccy": "CHF", "to_ccy": "EUR", "rate": None, "raw_rate": 1.06}},
        "positions": [
            {"currency": "USD", "mtm": 9200, "external_mtm": 8740},
            {"currency": "CHF", "mtm_local": 0, "external_mtm_local": 5100},
        ],
    })

    legacy, missing_fx = rows
    assert legacy["Devise instrument"] == "USD"
    assert legacy["Devise d’arrêté"] == "EUR"
    assert legacy["Valeur interne d’arrêté"] == "9200"
    assert legacy["Valeur externe d’arrêté"] == "8740"
    assert legacy["Valeur interne locale"] == ""
    assert legacy["Valeur externe locale"] == ""
    assert legacy["Taux de change (arrêté / instrument)"] == ""
    assert missing_fx["Taux de change (arrêté / instrument)"] == ""
    assert missing_fx["Valeur interne locale"] == "0"
    assert missing_fx["Valeur externe locale"] == "5100"
    assert missing_fx["Valeur interne d’arrêté"] == ""


def test_fund_pdf_repeats_position_headers_and_includes_all_50_lines(monkeypatch):
    monkeypatch.setattr(rl_config, "pageCompression", 0)
    positions = [
        {"portfolio_id": 1, "reference": f"TEST-FONDS50-20261222-{index:02d}-001", "quantity": 2_500_000,
         "currency": "USD", "mtm_local": 12_500.0, "external_mtm_local": 12_000.0,
         "mtm": 11_500.0, "external_mtm": 11_040.0}
        for index in range(1, 50)
    ]
    positions.append({
        "portfolio_id": 2, "reference": "TEST-FONDS50-20261222-50-001", "quantity": 2_000_000,
        "currency": "CHF", "mtm_local": 10_000.0, "mtm": 10_600.0,
    })
    pdf, content_type = _render({
        "currency": "EUR", "totals": {"nav": 574_100.0}, "positions": positions,
        "fx": {"USD": {"rate": 0.92}, "CHF": {"rate": 1.06}},
    }, "pdf")

    assert content_type == "application/pdf"
    assert len(re.findall(rb"/Type /Page\b", pdf)) >= 2
    assert pdf.count(b"(Portefeuille)") >= 2
    assert all(position["reference"].encode() in pdf for position in positions)
    assert b"(USD)" in pdf and b"(CHF)" in pdf and b"(EUR)" in pdf
    assert b"(0,92)" in pdf and b"(1,06)" in pdf
    assert b"(12 500,00)" in pdf and b"(11 500,00)" in pdf  # USD local and EUR reporting mark
    assert b"(10 000,00)" in pdf and b"(10 600,00)" in pdf  # CHF local and EUR reporting mark
