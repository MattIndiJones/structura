from copy import deepcopy
from datetime import date
import pytest
from backend.app.services.calibration_sessions import qualify_calibration_sessions

TICKER = 'QISTRA.TEST'

def history(dates, *, holidays=()):
    return {'dates': dates, 'prices': {TICKER: [100. + i for i in range(len(dates))]},
            'sources': {TICKER: {'kind': 'published_index', 'storage': 'QISTRA_COMMON_MARKET',
                'publication_calendar': {'code': 'TEST_CALENDAR', 'start_date': '2025-01-01', 'end_date': '2025-12-31',
                                         'weekmask': [0,1,2,3,4], 'holidays': list(holidays)}}},
            'return_breaks': [1], 'observation_dates': {TICKER: dates}}

def no_exchange_lookup(_ticker):
    raise AssertionError('A published index has no Yahoo listing exchange')

def test_published_calendar_qualifies_easter_gap_without_filling():
    dates = ['2025-04-17', '2025-04-22']
    original = history(dates, holidays=['2025-04-18', '2025-04-21'])
    unchanged = deepcopy(original)
    result = qualify_calibration_sessions(original, [TICKER], date(2025,4,22), venue_loader=no_exchange_lookup)
    assert original == unchanged
    assert result['dates'] == dates and result['prices'] == original['prices']
    assert result['return_breaks'] == []
    assert result['session_qualification']['calendars'][TICKER] == 'QISTRA/TEST_CALENDAR'
    assert result['session_qualification']['price_substitutions'] == 0

def test_missing_expected_publication_stays_blocking():
    with pytest.raises(ValueError, match='2025-04-16'):
        qualify_calibration_sessions(history(['2025-04-15','2025-04-17']), [TICKER], date(2025,4,17), venue_loader=no_exchange_lookup)

def test_missing_calendar_does_not_guess_from_quotes_or_exchange():
    data = history(['2025-04-15','2025-04-16'])
    del data['sources'][TICKER]['publication_calendar']
    with pytest.raises(ValueError, match='calendrier de publication QISTRA absent'):
        qualify_calibration_sessions(data, [TICKER], date(2025,4,16), venue_loader=no_exchange_lookup)

def test_published_run_does_not_cover_later_market_dates():
    data = history(['2025-04-15','2025-04-16'])
    data['sources'][TICKER]['publication_calendar']['end_date'] = '2025-04-16'
    with pytest.raises(ValueError, match='hors période'):
        qualify_calibration_sessions(data, [TICKER], date(2025,4,17), venue_loader=no_exchange_lookup)


def test_normal_published_history_keeps_easter_levels_without_carry():
    import pandas as pd
    from backend.app.services.market_history import align_history
    dates = ['2025-04-17', '2025-04-22']
    source = history(dates, holidays=['2025-04-18','2025-04-21'])['sources']
    levels = {TICKER: pd.Series([100., 101.], index=pd.to_datetime(dates))}
    result = align_history([TICKER], levels, dates[0], dates[-1], False, source, {})
    assert not result.get('error') and result['dates'] == dates
    assert result['prices'][TICKER] == [100.,101.] and result['carry_age_days'][TICKER] == [0,0]


def test_normal_published_history_blocks_a_single_missing_publication():
    import pandas as pd
    from backend.app.services.market_history import align_history
    dates = ['2025-04-15','2025-04-17']
    levels = {TICKER: pd.Series([100.,101.], index=pd.to_datetime(dates))}
    result = align_history([TICKER], levels, dates[0], dates[-1], False, history(dates)['sources'], {})
    assert result.get('error') and '2025-04-16' in result['missing_reasons'][TICKER]['reason']


def test_mixed_history_does_not_fill_an_index_on_its_declared_holiday():
    import pandas as pd
    from backend.app.services.market_history import align_history
    dates = ['2025-04-17','2025-04-22']
    source = history(dates, holidays=['2025-04-18','2025-04-21'])['sources']
    source['OTHER'] = {}
    levels = {TICKER: pd.Series([100.,101.],index=pd.to_datetime(dates)),
              'OTHER': pd.Series([200.,201.,202.],index=pd.to_datetime(['2025-04-17','2025-04-21','2025-04-22']))}
    result = align_history([TICKER,'OTHER'], levels, dates[0], dates[-1], False, source, {})
    assert not result.get('error') and result['dates']==dates
    assert result['prices'][TICKER]==[100.,101.]
