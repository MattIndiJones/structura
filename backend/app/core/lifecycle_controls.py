"""Official lifecycle replay and reconciliation controls.

Indicative history may create a proposal.  Only validated official fixings may
validate it.  Observation-date products can be replayed from those fixings;
payoffs requiring an intra-period path are failed closed until an official
daily/continuous path feed is available.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, timedelta

from .market_snapshot import snapshot_rate
from .payscript.engine import eval_script_on_history
from .payscript.parser import effective_T_max, parse_script, resolve_constats


_PATH_OBSERVABLE = re.compile(
    r"\b(?:WOF_MIN|BOF_MAX|WOF_MAX|S_MIN\s*\[|S_MAX\s*\[|REALVOL)",
    re.IGNORECASE,
)
_KI_STATE = re.compile(r"(?:^|_)(?:KI|KNOCK_?IN|BREACH(?:ED)?)(?:$|_)", re.IGNORECASE)


def terminal_cash_fraction(outcome: str, result: dict) -> float | None:
    """Return the terminal cash leg, excluding any earlier paid coupons."""
    field = {"callé": "settlement_amount", "final": "maturity_payout", "ki": "maturity_payout"}.get(outcome)
    amount = result.get(field) if field else None
    return float(amount) if type(amount) in (int, float) and math.isfinite(amount) else None


def official_input_hash(deal, events: list) -> str:
    """Hash every contractual and official input used by the replay."""
    market = json.loads(deal.market_snapshot_json or "{}")
    payload = {
        "deal_id": deal.id,
        "contract_version": getattr(deal, "contract_version", 1),
        "script_snapshot": deal.script_snapshot,
        "T": deal.T,
        "value_date": deal.value_date,
        "strike_date": deal.strike_date,
        "market": {
            "r": market.get("r"),
            "user_params": market.get("user_params") or {},
            "constats": market.get("constats") or {},
        },
        "events": [
            {
                "id": event.id,
                "event_index": event.event_index,
                "event_date": event.event_date,
                "t_years": event.t_years,
                "spots": json.loads(event.spots_json or "{}"),
                "fixing_status": event.fixing_status,
                "data_category": event.data_category,
                "fixing_version_id": getattr(event, "current_fixing_version_id", None),
                "fixing_version": getattr(event, "fixing_version", 0),
                "fixing_record_sha256": getattr(event, "fixing_record_sha256", None),
                "fixing_evidence_sha256": getattr(event, "fixing_evidence_sha256", None),
                "fixing_provider": getattr(event, "fixing_provider", None),
                "fixing_external_reference": getattr(
                    event, "fixing_external_reference", None),
                "fixing_entered_by": getattr(event, "fixing_entered_by", None),
                "validated_by": getattr(event, "validated_by", None),
            }
            for event in sorted(events, key=lambda row: (row.t_years, row.event_index))
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def path_dependency_reasons(script_snapshot: str) -> list[str]:
    """Return explicit observables that cannot be proven from event fixings."""
    return sorted({match.group(0).upper().replace(" ", "")
                   for match in _PATH_OBSERVABLE.finditer(script_snapshot or "")})


def semantic_maturity_outcome(compiled, replay: dict) -> tuple[str, str]:
    """Read an explicit KI/breach state set by the script, never the payout.

    PARAM values live in the same memo as SET variables, so parameters are
    excluded before inspecting semantic state names.
    """
    memo = (replay.get("state") or {}).get("memo") or {}
    param_names = {param.name.upper() for param in compiled.params}
    states = {
        str(name).upper(): value for name, value in memo.items()
        if str(name).upper() not in param_names and _KI_STATE.search(str(name).upper())
    }
    breached = []
    for name, value in states.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            is_set = math.isfinite(float(value)) and abs(float(value)) > 1e-12
        else:
            is_set = bool(value)
        if is_set:
            breached.append(name)
    if breached:
        return "ki", "EXPLICIT_SCRIPT_STATE:" + ",".join(sorted(breached))
    return "final", "MATURITY_NO_EXPLICIT_KI_STATE"


def _fenetres(ech: dict) -> list[dict]:
    """Les fenêtres réduites d'un échéancier figé : celles des constatations, et
    celle de départ. La fenêtre de départ fixe S₀ — l'oublier ici laissait le
    rejeu reporter le cours du strike sur toute la fenêtre sans rien dire, sur
    le niveau même contre lequel toutes les constatations se mesurent."""
    fenetres = list(ech.get("constatations") or [])
    if ech.get("depart"):
        fenetres.append(ech["depart"])
    return [f for f in fenetres if f.get("reduction") and f.get("releves")]


def _dates_de_releve(ech: dict) -> set[str]:
    return {r["date"] for f in _fenetres(ech) for r in f["releves"] if r.get("date")}


def _dates_de_depart(deal) -> set[str]:
    try:
        ech = json.loads(getattr(deal, "schedule_json", "") or "{}") or {}
    except (TypeError, ValueError):
        return set()
    depart = ech.get("depart") or {}
    return {r["date"] for r in depart.get("releves") or [] if r.get("date")}


def releves_sans_fixing(deal, events: list) -> list[str]:
    """Dates de relevé qu'une fenêtre réduite exige — d'une constatation ou de
    départ — et qui n'ont pas de cours officiel.

    Le rejeu construit une série constante par morceaux entre les événements
    fixés. C'est exact tant qu'un script ne lit que ces dates-là ; ça cesse de
    l'être dès qu'une constatation moyenne sa fenêtre, puisque les relevés non
    fixés y entreraient avec la valeur reportée du dernier cours connu. La
    moyenne serait alors calculée sur des valeurs inventées, et rien ne le
    dirait — exactement le défaut que la règle « aucune moyenne partielle
    silencieuse » interdit.

    Un deal sans échéancier figé — booké avant ce champ, ou script non
    résoluble — ne déclare aucune fenêtre : rien à vérifier."""
    try:
        ech = json.loads(getattr(deal, "schedule_json", "") or "{}")
    except (TypeError, ValueError):
        return []
    attendus = _dates_de_releve(ech)
    if not attendus:
        return []
    fixes = {
        e.event_date for e in events
        if e.event_date and any(
            float(v or 0) > 0 for v in json.loads(e.spots_json or "{}").values())
    }
    return sorted(attendus - fixes)


def _reductions_declarees(deal) -> set[str]:
    """Les règles d'agrégation que l'échéancier figé déclare."""
    try:
        ech = json.loads(getattr(deal, "schedule_json", "") or "{}")
    except (TypeError, ValueError):
        return set()
    return {f["reduction"] for f in _fenetres(ech)}


def _avertissement_report(deal, dates: list[str]) -> dict:
    """Ce que le report a coûté, et il ne coûte pas la même chose partout.

    Sur `AVG`, un cours reporté pèse 1/N : l'erreur est bornée et généralement
    petite. Sur `MIN` ou `MAX`, elle ne l'est pas — si le cours manquant était
    justement le plus bas, le minimum reporté ressort trop haut et le produit
    ne knock-in pas. Ce n'est plus une imprécision, c'est un basculement de
    décision, et l'avertissement doit le dire au lieu de rester générique."""
    reductions = _reductions_declarees(deal)
    extremes = reductions & {"MIN", "MAX"}
    touche_s0 = bool(set(dates) & _dates_de_depart(deal))
    message = (
        f"{len(dates)} relevé(s) de fenêtre sans fixing officiel : le cours de "
        f"la dernière date connue a été reporté. La constatation porte donc en "
        f"partie sur une valeur reportée, pas sur un cours du contrat."
    )
    if touche_s0:
        message += (
            " La fenêtre de départ est concernée : S₀ lui-même porte en partie "
            "sur une valeur reportée, et toutes les constatations se mesurent "
            "contre lui."
        )
    if extremes:
        message += (
            f" Réduction {'/'.join(sorted(extremes))} : un report peut RENVERSER "
            f"la décision — si le cours manquant était l'extrême de la fenêtre, "
            f"le niveau constaté est faux dans le sens favorable. À confirmer "
            f"avant toute application."
        )
    return {
        "code": "OFFICIAL_WINDOW_CARRIED_FORWARD",
        "dates": dates,
        "reductions": sorted(reductions),
        "peut_renverser_la_decision": bool(extremes),
        "fenetre_de_depart": touche_s0,
        "message": message,
    }


def horizon_contractuel(deal, compiled) -> float:
    """L'horizon d'`AT MATURITY`, en années depuis le strike.

    La date de maturité du deal, comme au booking (`_derive_observation_times`),
    et non `deal.T`, la maturité saisie dans le formulaire de pricing : les deux
    divergent dès qu'un calendrier est en jeu. Un rejeu qui lit chaque date à sa
    date lirait sinon le remboursement quelques jours après la maturité — ou ne
    le lirait pas du tout, l'historique s'arrêtant avant."""
    origine = deal.strike_date or deal.value_date
    horizon = float(deal.T or 0.0)
    if origine and deal.maturity_date:
        jours = (date.fromisoformat(deal.maturity_date) - date.fromisoformat(origine)).days
        if jours > 0:
            horizon = jours / 365.25
    return effective_T_max(compiled, horizon)


def replay_official_fixings(deal, events: list) -> tuple[dict | None, list[dict]]:
    """Replay a terminal proposal from validated observation-date fixings.

    La série est celle des fixings officiels, un cours par date. Le rejeu exige
    le fixing de la constatation principale à la date contractuelle de maturité.
    Entre deux fixings, la série est constante par morceaux. Any running/path
    observable is rejected before construction.

    Elle était posée auparavant sur une grille synthétique de 252 pas par an.
    Deux relevés quotidiens y partageaient un pas : le second fixing écrasait le
    premier, et la moyenne comptait un cours deux fois et l'autre jamais
    (CONSTATATIONS_PERIODE_DESIGN.md §22, §23).
    """
    reasons = path_dependency_reasons(deal.script_snapshot)
    if reasons:
        return None, [{
            "code": "OFFICIAL_PATH_REQUIRED",
            "observables": reasons,
            "message": (
                "Le payoff dépend du chemin entre les constatations. Un flux "
                "officiel daily/continu est requis; les seuls fixings événementiels "
                "ne constituent pas une preuve suffisante."
            ),
        }]

    market = json.loads(deal.market_snapshot_json or "{}")
    origin = deal.strike_date or deal.value_date
    compiled = resolve_constats(
        parse_script(deal.script_snapshot),
        market.get("constats") or {},
        anchor=date.fromisoformat(origin) if origin else None,
        currency=(deal.devise or "").strip().upper() or None,
    )
    underlyings = json.loads(deal.underlyings_json or "[]")
    names = [row.get("name") for row in underlyings]
    tickers = [row.get("ticker") for row in underlyings]
    if not names or any(not name for name in names) or any(not ticker for ticker in tickers):
        return None, [{"code": "OFFICIAL_REPLAY_UNDERLYINGS_INVALID"}]

    ordered = sorted(events, key=lambda row: (row.t_years, row.event_index))
    strike = next((event for event in ordered if abs(event.t_years) < 1e-9), None)
    if not strike:
        return None, [{"code": "OFFICIAL_REPLAY_STRIKE_MISSING"}]
    strike_spots = json.loads(strike.spots_json or "{}")
    if any(float(strike_spots.get(name, 0) or 0) <= 0 for name in names):
        return None, [{"code": "OFFICIAL_REPLAY_STRIKE_INVALID"}]

    try:
        maturity_date = date.fromisoformat(deal.maturity_date)
    except (TypeError, ValueError):
        return None, [{"code": "OFFICIAL_REPLAY_MATURITY_DATE_INVALID",
                       "message": "La date contractuelle de maturité du deal est absente ou invalide."}]
    maturity_day = maturity_date.isoformat()
    # A late submission still belongs to the contractual observation day.
    # A tenor or a subsequent market close cannot stand in for that event.
    maturity_event = next((event for event in ordered if event.event_date == maturity_day
                           and getattr(event, "parent_event_id", None) is None), None)

    # Un cours par date. Deux lignes à la même date — deux fenêtres qui se
    # chevauchent — doivent porter le même fixing : un sous-jacent n'a qu'une
    # clôture par jour, et en garder une en silence déciderait peut-être sur la
    # mauvaise.
    par_date: dict[str, dict[str, float]] = {}
    for event in ordered:
        if not event.event_date:
            return None, [{"code": "OFFICIAL_REPLAY_EVENT_DATE_MISSING",
                           "event_id": event.id}]
        if event.event_date > maturity_day:
            return None, [{"code": "OFFICIAL_REPLAY_EVENT_AFTER_MATURITY",
                           "event_id": event.id, "event_date": event.event_date,
                           "expected_date": maturity_day,
                           "message": "Une constatation ne peut pas être postérieure à la maturité contractuelle."}]
        spots = json.loads(event.spots_json or "{}")
        cours = {}
        for name, ticker in zip(names, tickers):
            value = float(spots.get(name, 0) or 0)
            if not math.isfinite(value) or value <= 0:
                return None, [{
                    "code": "OFFICIAL_REPLAY_FIXING_INVALID",
                    "event_id": event.id,
                    "underlying": name,
                }]
            cours[ticker] = value
        deja = par_date.get(event.event_date)
        if deja is not None and any(abs(deja[tk] - cours[tk]) > 1e-9 for tk in tickers):
            return None, [{
                "code": "OFFICIAL_REPLAY_FIXING_CONFLICT",
                "event_id": event.id,
                "event_date": event.event_date,
                "message": (
                    "Deux fixings officiels différents pour la même date : le "
                    "rejeu ne choisit pas entre eux."
                ),
            }]
        par_date[event.event_date] = cours
    dates = sorted(par_date)
    prices = {ticker: [par_date[jour][ticker] for jour in dates] for ticker in tickers}

    origine = date.fromisoformat(origin)
    horizon = horizon_contractuel(deal, compiled)
    if maturity_event is not None and origine + timedelta(days=round(horizon * 365.25)) != maturity_date:
        return None, [{"code": "OFFICIAL_REPLAY_MATURITY_CALENDAR_MISMATCH",
                       "event_id": maturity_event.id, "expected_date": maturity_day,
                       "message": "Le calendrier résolu du payoff ne correspond pas à la maturité du deal."}]
    if maturity_event is None and maturity_day in par_date:
        return None, [{"code": "OFFICIAL_REPLAY_MATURITY_FIXING_MISSING",
                       "expected_date": maturity_day,
                       "message": "La constatation principale de maturité n’est pas fixée."}]

    replay = eval_script_on_history(
        compiled,
        dates,
        prices,
        dates.index(strike.event_date),
        horizon,
        market.get("user_params") or {},
        tickers,
        snapshot_rate(market),
        origine=origine,
    )
    if replay is None:
        return None, [{"code": "OFFICIAL_REPLAY_UNAVAILABLE"}]

    # Un relevé sans fixing hérite du dernier cours connu — la série est
    # constante par morceaux. Le rejeu aboutit donc toujours, mais il ne doit
    # pas se taire : la moyenne porte alors sur une valeur reportée, pas sur un
    # cours du contrat. L'avertissement voyage AVEC le résultat, jamais à côté.
    reportes = releves_sans_fixing(deal, events)
    if reportes:
        replay["avertissements"] = [_avertissement_report(deal, reportes)]

    realized_payout = round(sum(flow["cf"] for flow in replay["cash_flows"]), 8)
    non_strike = [event for event in ordered if event.t_years > 0]
    terminal_time = None
    if replay["early_recall"]:
        terminal_time, tolerance = replay["T_actual"], 1e-5
        trigger = min(non_strike, key=lambda row: abs(row.t_years - terminal_time))
        point = next((point for point in compiled.echeancier.constatations
                      if abs(point.t - terminal_time) < tolerance), None)
        payment = point.jour_paiement if point and point.jour_paiement else date.fromisoformat(trigger.event_date)
        terminal_amount = sum(flow["cf"] for flow in replay["cash_flows"]
                              if abs(flow["t"] - terminal_time) < tolerance)
        result = {
            "outcome": "callé",
            "outcome_basis": "SCRIPT_STOP",
            "event_id": trigger.id,
            "event_date": trigger.event_date,
            "t_years": trigger.t_years,
            "settlement_date": payment.isoformat(),
            "settlement_amount": round(terminal_amount, 8),
            "realized_payout": realized_payout,
        }
    elif maturity_event is None:
        # Coupons paid by the supplied observations remain part of the replay,
        # but the lifecycle itself is not terminal until a contractual maturity
        # fixing has actually been supplied.
        trigger = max(ordered, key=lambda row: row.t_years)
        result = {
            "outcome": "en_cours",
            "event_id": trigger.id,
            "event_date": trigger.event_date,
            "realized_payout": realized_payout,
        }
    else:
        trigger = maturity_event
        terminal_time, tolerance = horizon, 1e-6
        outcome, basis = semantic_maturity_outcome(compiled, replay)
        maturity_payout = sum(
            flow["cf"] for flow in replay["cash_flows"]
            if abs(flow["t"] - terminal_time) < tolerance)
        result = {
            "outcome": outcome,
            "outcome_basis": basis,
            "event_id": trigger.id,
            "event_date": trigger.event_date,
            "maturity_payout": round(maturity_payout, 8),
            "realized_payout": realized_payout,
        }
    if terminal_time is not None:
        result["coupon_cash_flows"] = [
            {"payment_date": flow["payment_date"], "fraction": flow["cf"]}
            for flow in replay["cash_flows"] if terminal_time - flow["t"] >= tolerance
        ]
    result["input_kind"] = "VALIDATED_EVENT_FIXINGS"
    return result, []
