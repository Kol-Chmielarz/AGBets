"""Optional, explicitly requested odds retrieval with quota-conscious caching."""
import os
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlencode

from nba.consensus import scan

BASE = 'https://api.the-odds-api.com/v4/sports/basketball_nba'
DEFAULT_BOOKS = 'hardrockbet_fl,draftkings,fanduel,betmgm,williamhill_us,pinnacle,bovada,kalshi,polymarket_us,polymarket'
EXCHANGES = {'kalshi', 'polymarket', 'polymarket_us'}


def normalize(value):
    plain = unicodedata.normalize('NFKD', str(value))
    name = re.sub(r'[^a-z0-9]', '', plain.encode('ascii', 'ignore').decode().lower())
    return {'laclippers': 'losangelesclippers', 'lalakers': 'losangeleslakers'}.get(name, name)


def metadata(envelope):
    return {k: v for k, v in envelope.items() if k != 'data'}


class OddsService:
    def __init__(self, cache):
        self.cache = cache

    def for_game(self, game, include_props=True):
        key = os.getenv('ODDS_API_KEY', '').strip()
        if not key:
            return {'configured': False, 'markets': [], 'consensus': [], 'sources': [], 'warnings': [],
                    'message': 'Add ODDS_API_KEY to .env and restart to load Hard Rock Florida and other available books. Manual prop research works now. No subscription was purchased.'}
        headers = {'x-api-key': key}
        requested = [b.strip() for b in os.getenv('ODDS_BOOKMAKERS', DEFAULT_BOOKS).split(',') if b.strip()]
        if not requested or len(requested) > 10 or any(not re.fullmatch(r'[a-z0-9_]+', b) for b in requested):
            raise ValueError('ODDS_BOOKMAKERS must contain one to ten valid bookmaker keys.')
        events = self.cache.get_json(BASE + '/events', ttl=300, source='The Odds API', headers=headers)
        target_date = datetime.fromisoformat(game['date'].replace('Z', '+00:00'))
        home = normalize(game['home']['name'])
        away = normalize(game['away']['name'])
        matched = []
        for event in events['data']:
            if normalize(event['home_team']) != home or normalize(event['away_team']) != away:
                continue
            start = datetime.fromisoformat(event['commence_time'].replace('Z', '+00:00'))
            if abs((start - target_date).total_seconds()) <= 6 * 3600:
                matched.append(event)
        if len(matched) != 1:
            return {'configured': True, 'markets': [], 'consensus': [], 'sources': [metadata(events)],
                    'message': 'No unique current odds event matches this matchup and start time. Historical prices are not supplied by this endpoint.', 'warnings': []}
        event = matched[0]
        markets = 'h2h,spreads,totals' + (',player_threes' if include_props else '')
        query = urlencode({'bookmakers': ','.join(requested), 'markets': markets,
                           'oddsFormat': 'american', 'dateFormat': 'iso'})
        result = self.cache.get_json(f"{BASE}/events/{event['id']}/odds?{query}", ttl=120,
                                     source='The Odds API', headers=headers)
        rows = []
        returned = set()
        now = datetime.now(timezone.utc)
        for book in result['data'].get('bookmakers', []):
            returned.add(book['key'])
            for market in book.get('markets', []):
                stamp = market.get('last_update') or book.get('last_update')
                try:
                    age = max(0, (now - datetime.fromisoformat(stamp.replace('Z', '+00:00'))).total_seconds())
                except (ValueError, TypeError, AttributeError):
                    age = None
                rows.append({'bookmaker': book.get('title', book['key']), 'bookmakerKey': book['key'],
                             'pricingType': 'prediction_market' if book['key'] in EXCHANGES else 'sportsbook',
                             'market': market['key'], 'updatedAt': stamp, 'ageSeconds': age,
                             'stale': bool(result.get('stale')) or age is None or age > 180,
                             'outcomes': [{'name': o['name'], 'player': o.get('description'),
                                           'price': o['price'], 'point': o.get('point')}
                                          for o in market.get('outcomes', [])]})
        missing = [b for b in requested if b not in returned]
        warnings = []
        if missing:
            warnings.append('No quotes returned for: ' + ', '.join(missing) + '. Coverage depends on event and market.')
        if result.get('stale'):
            warnings.append(result.get('error', 'Cached odds are stale.'))
        if any(r['stale'] for r in rows):
            warnings.append('Some quotes are older than three minutes or have unknown timestamps; verify the current executable price.')
        if any(r['pricingType'] == 'prediction_market' for r in rows):
            warnings.append('Prediction-market quotes are separate instruments. Check contract settlement, fees, spread, liquidity and availability before comparing them with sportsbook bets.')
        consensus = scan(rows)
        return {'configured': True, 'eventId': event['id'], 'markets': rows, 'consensus': consensus,
                'sources': [metadata(events), metadata(result)], 'warnings': warnings,
                'quota': result.get('quota', {}), 'requestedBooks': requested, 'missingBooks': missing,
                'message': 'On-demand quotes, cached for two minutes. Up to four credits per uncached event with ten selected books (one region cost). Returned availability varies.'}
