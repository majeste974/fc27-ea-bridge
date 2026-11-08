"""Bounded, read-only EA search; never select a namesake automatically."""
import re
import time
import threading
from fc_clubs_api import FC27API
from fc_clubs_api.assets import club_crest_url

PLATFORMS = ('common-gen5', 'nx')
slots = threading.BoundedSemaphore(2)


def variants(name):
    name = re.sub(r'[‐‑‒–—−]', '-', name)
    name = re.sub(r'\s+', ' ', name.strip()).upper()
    plain = re.sub(r'\bE[\s-]*SPORTS?\b|\bFC\b', ' ', name)
    plain = re.sub(r'\s+', ' ', plain).strip(' -')
    values = [name, re.sub(r'E[\s-]*SPORT', 'ESPORT', name), plain,
              plain.split(' ')[0], plain + ' ESPORT', plain + ' E-SPORT', plain + ' FC']
    return list(dict.fromkeys(v for v in values if len(v) >= 3))[:7]


def club_card(row, platform, fallback=None):
    cid = str(row.get('clubId', fallback) or '')
    name = row.get('clubName') or row.get('name')
    if not re.fullmatch(r'[1-9][0-9]{0,14}', cid) or not isinstance(name, str) or not name.strip():
        return None
    details = row.get('clubInfo') or row
    kit = details.get('customKit') or {}
    crest = club_crest_url(team_id=details.get('teamId'), crest_asset_id=kit.get('crestAssetId'), selected_kit_type=kit.get('selectedKitType')) if kit.get('crestAssetId') or details.get('teamId') else None
    return {'id': cid, 'name': name, 'platform': platform,
            'crestUrl': crest, 'division': row.get('divisionId', row.get('division')), 
            'matches': row.get('gamesPlayed', row.get('totalGames')),
            'crestId': (row.get('customKit') or (row.get('clubInfo') or {}).get('customKit') or {}).get('crestAssetId')}


def info(club_id, platform):
    data = FC27API(platform=platform, timeout=5).get_json('clubs/info', {'clubIds': club_id})
    if not isinstance(data, dict):
        raise ValueError('INVALID_EA_RESPONSE')
    row = data.get(str(club_id))
    if row is None:
        return None
    if not isinstance(row, dict):
        raise ValueError('INVALID_EA_RESPONSE')
    card = club_card(row, platform, club_id)
    if not card or card['id'] != str(club_id):
        raise ValueError('INVALID_EA_IDENTITY')
    return card


def search_clubs(name, platform):
    if not slots.acquire(blocking=False):
        raise RuntimeError('SEARCH_BUSY')
    try:
        choices = variants(name)
        scopes = ('allTimeLeaderboard/search', 'currentSeasonLeaderboard/search')
        plan = [(q, scope, 20) for q in choices for scope in scopes]
        plan += [(choices[0], scope, depth) for depth in (100, 200) for scope in scopes]
        found, failures, success = {}, [], 0
        deadline = time.monotonic() + 13
        for q, endpoint, depth in plan[:18]:
            remaining = deadline - time.monotonic()
            if remaining < .3:
                failures.append('budget_exhausted')
                break
            try:
                rows = FC27API(platform=platform, timeout=min(2, remaining)).get_json(
                    endpoint, {'clubName': q, 'maxResultCount': depth})
                if not isinstance(rows, list):
                    raise ValueError('INVALID_EA_RESPONSE')
                success += 1
                for row in rows[:200]:
                    card = club_card(row, platform) if isinstance(row, dict) else None
                    if card:
                        found.setdefault(card['id'], card)
            except Exception as error:
                failures.append(type(error).__name__)
            # Stop at the shallow stage only when enough choices are available.
            if len(found) >= 50:
                failures.append('result_limit')
                break
        if not success:
            raise RuntimeError('EA_SEARCH_UNAVAILABLE')
        cards = sorted(found.values(), key=lambda c: (c['name'].casefold() != name.casefold(), c['name'].casefold(), c['id']))[:100]
        return {'ok': True, 'clubs': cards, 'partial': bool(failures),
                'ambiguous': len(cards) > 1, 'platform': platform, 'readOnly': True}
    finally:
        slots.release()
