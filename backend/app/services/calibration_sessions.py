"""Qualify realized-calibration samples against known exchange sessions.

No Following or price filling is applied to calibration returns. The optional
consumer keeps genuine simultaneous closes and requires every expected quote.
"""
from bisect import bisect_right
from datetime import date, timedelta, timezone

from ..core.fixing_finality import VENUES, session_calendar
from ..core.venue_closures import PUBLICATION_CALENDARS, venue_calendar


def publication_sessions(ticker, source, first, last):
    """Require the dated methodology calendar of a published Research index."""
    settings = source.get('publication_calendar')
    if not isinstance(settings, dict) or not settings.get('code'):
        raise ValueError(f'{ticker} : calendrier de publication QISTRA absent ; republiez le run avec son calendrier.')
    try:
        lower, upper = date.fromisoformat(settings['start_date']), date.fromisoformat(settings['end_date'])
        mask = settings['weekmask']
        if not isinstance(mask, list) or not mask or any(type(day) is not int or day not in range(7) for day in mask):
            raise ValueError('weekmask')
        holidays = {date.fromisoformat(day) for day in settings['holidays']}
        opened = {date.fromisoformat(day) for day in settings.get('opened_dates', [])}
        if not lower <= first <= last <= upper:
            raise ValueError('coverage')
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'{ticker} : calendrier QISTRA invalide ou hors période du run publié.') from None
    expected = {day.isoformat() for i in range((last-first).days+1)
                if (day := first + timedelta(days=i)) in opened or (day.weekday() in mask and day not in holidays)}
    return 'QISTRA/' + settings['code'], expected


def calibration_calendar(ticker, source, venue_loader):
    name = venue_calendar(ticker, source)
    if not name and venue_loader is not None:
        reference = venue_loader(ticker)
        name = VENUES.get(reference.get('exchange'))
        if name:
            source.update(reference, calendar_reference_provider='YAHOO_FINANCE')
    if not name:
        raise ValueError(f'{ticker} : place de cotation inconnue ; précisez ses hypothèses dans le Pricer.')
    return name


def calibration_session_days(name, first, last):
    for year in range(first.year, last.year + 1):
        lower, upper = max(first, date(year, 1, 1)), min(last, date(year, 12, 31))
        calendar = session_calendar(name, year)
        for day in calendar.sessions_in_range(lower.isoformat(), upper.isoformat()):
            yield day, calendar


def provider_gap_days(ticker, calendar, first, last):
    """Sessions of `calendar` on which the feed of `ticker` publishes no close.

    The index is computed on those days: they are known gaps, not closures."""
    publication = PUBLICATION_CALENDARS.get(ticker.upper())
    if not publication or publication == calendar:
        return set()
    published = {day.date().isoformat() for day, _ in calibration_session_days(publication, first, last)}
    return {day.date().isoformat() for day, _ in calibration_session_days(calendar, first, last)} - published


def previous_close_covers_gap(ticker, source, market_date, target):
    """True when every session after `market_date` up to `target` is a known
    provider gap: the last published close is then the previous value."""
    calendar = venue_calendar(ticker, source)
    first, last = date.fromisoformat(market_date) + timedelta(days=1), date.fromisoformat(target)
    if not calendar or first > last:
        return False
    sessions = {day.date().isoformat() for day, _ in calibration_session_days(calendar, first, last)}
    return bool(sessions) and sessions <= provider_gap_days(ticker, calendar, first, last)


def return_breaks(dates, gaps):
    """Positions in the sorted `dates` of the closes whose return spans a gap."""
    positions = {bisect_right(dates, gap) for gap in gaps}
    return sorted(position for position in positions if 0 < position < len(dates))


def qualify_calibration_sessions(history, tickers, asof, *, venue_loader=None):
    """Require complete known sessions from each security's first actual quote."""
    from ..runtime import business_now

    clock = business_now()
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    expected_by_ticker, calendars, omitted, pending_by_ticker, gaps_by_ticker = {}, {}, {}, {}, {}
    sources = {tk: dict(source) for tk, source in history.get('sources', {}).items()}
    for ticker in tickers:
        source = sources.setdefault(ticker, {})
        actual = set(history.get('observation_dates', {}).get(ticker, history['dates']))
        first = date.fromisoformat(min(actual))
        expected, pending = set(), set()
        published = source.get('kind') == 'published_index' and source.get('storage') == 'QISTRA_COMMON_MARKET'
        if published:
            name, expected = publication_sessions(ticker, source, first, asof)
            source['calendar_reference_provider'] = 'QISTRA_INDEX_DEFINITION'
        else:
            name = calibration_calendar(ticker, source, venue_loader)
        for day, calendar in (() if published else calibration_session_days(name, first, asof)):
            session_date = day.date()
            if (session_date == asof == clock.astimezone(calendar.tz).date()
                    and clock < calendar.session_close(day).to_pydatetime()):
                pending.add(session_date.isoformat())
            else:
                expected.add(session_date.isoformat())
        gaps = set() if published else (provider_gap_days(ticker, name, first, asof) & expected) - actual
        if gaps:
            expected -= gaps
            gaps_by_ticker[ticker] = sorted(gaps)
        missing = sorted(expected-actual)
        if missing:
            raise ValueError(f'{ticker} : {len(missing)} clôture(s) manquante(s) sur une séance ouverte '
                             f'({name}), première le {missing[0]}. Aucun cours remplacé pour estimer la volatilité.')
        calendars[ticker], expected_by_ticker[ticker] = name, expected
        omitted[ticker] = len(actual-expected-pending)
        pending_by_ticker[ticker] = sorted(pending)
    common = set.intersection(*(expected_by_ticker[ticker] for ticker in tickers))
    indices = [index for index, day in enumerate(history['dates']) if day in common]
    dates = [history['dates'][i] for i in indices]
    # A return across a known provider gap covers two sessions: it is left out.
    breaks = return_breaks(dates, sorted(set().union(*gaps_by_ticker.values())))
    has_publication_calendar = any(name.startswith('QISTRA/') for name in calendars.values())
    warnings = [*history.get('warnings', []), {'code': 'PUBLICATION_CALENDAR_SAMPLE' if has_publication_calendar else 'EXCHANGE_SESSION_SAMPLE',
        'message': ('Volatilité réalisée sur publications QISTRA et clôtures communes ; calendriers méthodologiques respectés, aucun cours remplacé.'
                    if has_publication_calendar else 'Volatilité réalisée sur clôtures communes réelles ; fermetures de bourse exclues, aucun cours remplacé.')}]
    if gaps_by_ticker:
        named = ', '.join(f'{tk} : {len(days)} séance(s)' for tk, days in gaps_by_ticker.items())
        warnings.append({'code': 'PROVIDER_PUBLICATION_GAPS',
            'message': f'Séances sans clôture publiée par le fournisseur ({named}) : {len(breaks)} rendement(s) '
                       f'qui les enjambent écarté(s), aucun cours remplacé.'})
    return {**history, 'dates': dates, 'sources': sources,
        'prices': {tk: [history['prices'][tk][i] for i in indices] for tk in tickers},
        'return_breaks': breaks,
        'effective_dates': {tk: max(set(history.get('observation_dates', {}).get(tk, history['dates'])) & expected_by_ticker[tk], default=None) for tk in tickers},
        'start_effective': dates[0] if dates else None, 'end_effective': dates[-1] if dates else None,
        'asof_effective': dates[-1] if dates else None,
        'session_qualification': {'method': 'COMPLETE_PUBLICATION_AND_EXCHANGE_SESSIONS' if has_publication_calendar else 'COMPLETE_EXCHANGE_SESSIONS', 'calendars': calendars,
            'excluded_non_session_bars': omitted, 'pending_sessions': pending_by_ticker,
            'provider_gaps': gaps_by_ticker, 'excluded_returns': [dates[k] for k in breaks],
            'price_substitutions': 0},
        'warnings': warnings}
