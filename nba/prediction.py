"""Free, read-only Kalshi NBA game-winner market snapshots.

Market identifiers are matched exactly to ESPN teams and Eastern game date.
This module never authenticates, trades, or converts a last trade into an ask.
"""
import math
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

BASE = 'https://external-api.kalshi.com/trade-api/v2'
ET = ZoneInfo('America/New_York')
MONTHS = ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC')
TEAM_CODES = {
    '1': 'ATL', '2': 'BOS', '17': 'BKN', '30': 'CHA', '4': 'CHI',
    '5': 'CLE', '6': 'DAL', '7': 'DEN', '8': 'DET', '9': 'GSW',
    '10': 'HOU', '11': 'IND', '12': 'LAC', '13': 'LAL', '29': 'MEM',
    '14': 'MIA', '15': 'MIL', '16': 'MIN', '3': 'NOP', '18': 'NYK',
    '25': 'OKC', '19': 'ORL', '20': 'PHI', '21': 'PHX', '22': 'POR',
    '23': 'SAC', '24': 'SAS', '28': 'TOR', '26': 'UTA', '27': 'WAS',
}


def value(raw):
    if raw is None or isinstance(raw, bool):
        return None
    try:
        result = float(raw)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError):
        return None


def price(raw):
    result = value(raw)
    return result if result is not None and 0 <= result <= 1 else None


def timestamp(raw):
    try:
        result = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        return result if result.tzinfo else None
    except ValueError:
        return None


def event_identity(game):
    start = timestamp(game.get('date'))
    home = TEAM_CODES.get(str(game.get('home', {}).get('id')))
    away = TEAM_CODES.get(str(game.get('away', {}).get('id')))
    if not start or not home or not away or home == away:
        return None
    day = start.astimezone(ET).date()
    stamp = f'{day.year % 100:02d}{MONTHS[day.month - 1]}{day.day:02d}'
    return f'KXNBAGAME-{stamp}{away}{home}', {away, home}


def source_meta(envelope):
    return {k: v for k, v in envelope.items() if k != 'data'}


class PredictionService:
    def __init__(self, cache):
        self.cache = cache

    def for_game(self, game):
        result = {'configured': True, 'source': 'Kalshi public API', 'contracts': [],
                  'sources': [], 'warnings': [],
                  'message': 'Free game-winner contract snapshots, cached for 60 seconds. Ask prices exclude fees and may move; not player-prop prices. Verify contract rules and available size.'}
        identity = event_identity(game)
        if not identity:
            result['warnings'].append('No verified Kalshi identity for this game; no contracts were matched.')
            return result
        if game.get('state') == 'post':
            result['message'] = 'This game has finished; current purchase prices are withheld.'
            return result
        event_ticker, teams = identity
        result['eventTicker'] = event_ticker
        markets = []
        cursor, cursors = '', set()
        for page in range(4):
            params = {'event_ticker': event_ticker, 'status': 'open', 'limit': 200}
            if cursor:
                params['cursor'] = cursor
            url = BASE + '/markets?' + urlencode(params)
            try:
                envelope = self.cache.get_json(url, ttl=60, source='Kalshi public markets')
            except (RuntimeError, ValueError, OSError):
                result['warnings'].append('Kalshi market refresh failed; no current contract prices are shown.')
                return result
            result['sources'].append(source_meta(envelope))
            if envelope.get('stale') or envelope.get('error'):
                result['warnings'].append('Kalshi data is stale or unavailable; purchase quotes are withheld.')
                return result
            data = envelope.get('data')
            if not isinstance(data, dict) or not isinstance(data.get('markets'), list):
                result['warnings'].append('Kalshi returned an unexpected response; no prices are shown.')
                return result
            markets.extend((m, envelope.get('fetchedAt')) for m in data['markets'] if isinstance(m, dict))
            cursor = data.get('cursor')
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors or page == 3:
                result['warnings'].append('Kalshi pagination was incomplete; matching is unverified and prices are withheld.')
                return result
            cursors.add(cursor)
        matched = {}
        now = datetime.now(timezone.utc)
        for market, observed in markets:
            if market.get('event_ticker') != event_ticker:
                continue
            ticker = market.get('ticker', '')
            if ticker not in {f'{event_ticker}-{team}' for team in teams}:
                result['warnings'].append('Unexpected contract identity for the matched event; prices are withheld.')
                return result
            if ticker in matched:
                result['warnings'].append('Duplicate contract identity makes this response ambiguous; prices are withheld.')
                return result
            # Keep a separate seen entry even for a closed contract to catch ambiguity.
            matched[ticker] = None
            opened, closed = timestamp(market.get('open_time')), timestamp(market.get('close_time'))
            if (market.get('status') != 'active' or market.get('result') or
                    market.get('market_type') != 'binary' or
                    (opened and opened > now) or (closed and closed <= now)):
                continue
            yes = price(market.get('yes_ask_dollars'))
            no = price(market.get('no_ask_dollars'))
            yes_size = value(market.get('yes_ask_size_fp'))
            # A NO purchase lifts the complementary YES bid.
            no_size = value(market.get('yes_bid_size_fp'))
            if yes is None or yes <= 0 or yes_size == 0:
                yes = None
            if no is None or no <= 0 or no_size == 0:
                no = None
            volume = value(market.get('volume_fp'))
            last = price(market.get('last_price_dollars')) if volume != 0 else None
            matched[ticker] = {
                'title': market.get('title') or market.get('yes_sub_title') or ticker,
                'subtitle': market.get('yes_sub_title'), 'ticker': ticker,
                'eventTicker': event_ticker, 'yesAsk': yes, 'noAsk': no,
                'yesAskSize': yes_size, 'noAskSize': no_size,
                'lastPrice': last, 'volume': volume,
                'openInterest': value(market.get('open_interest_fp')),
                'closeTime': market.get('close_time'),
                # updated_time describes the market record, not a quote timestamp.
                'updatedAt': None, 'marketUpdatedAt': market.get('updated_time'),
                'observedAt': observed, 'stale': False,
                'url': f'https://kalshi.com/markets/kxnbagame/pro-basketball/{event_ticker.lower()}',
                'rules': '\n\n'.join(str(market[k]) for k in ('rules_primary', 'rules_secondary') if market.get(k)),
            }
        result['contracts'] = sorted((m for m in matched.values() if m), key=lambda m: m['ticker'])
        if not result['contracts']:
            result['warnings'].append('No active contracts matched this exact NBA matchup and Eastern game date.')
        else:
            result['warnings'].append('Quote update time is not provided. Observed time is when the app retrieved the snapshot; market metadata timestamps are not quote timestamps.')
            if any(m['yesAsk'] is None or m['noAsk'] is None for m in result['contracts']):
                result['warnings'].append('Some sides have no valid ask or displayed liquidity; missing prices are not replaced by last trades.')
        return result
