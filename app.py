
import os
import re
import hmac
import time
import threading
import json
from concurrent.futures import Future, ThreadPoolExecutor, as_completed

from datetime import datetime, timezone
from flask import Flask, jsonify, request
from fc_clubs_api import FC27API
from club_search import search_clubs, info, PLATFORMS

app = Flask(__name__)

VERSION = "7.9.0"
CACHE_SECONDS = 300
MAX_RESPONSE_BYTES = 1_500_000

cache = {}
cache_lock = threading.Lock()
inflight_cache = {}


def reply(data, status=200):
    response = jsonify(data)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.before_request
def protect_bridge():
    if request.path in ("/", "/health"):
        return None

    expected = os.environ.get(
        "FC27_BRIDGE_SECRET", ""
    )

    provided = request.headers.get(
        "X-FC27-Bridge-Key", ""
    )

    if (
        len(expected) < 32
        or not hmac.compare_digest(
            provided, expected
        )
    ):
        return reply({
            "ok": False,
            "error": "UNAUTHORIZED",
            "message": "Accès réservé au serveur FC27."
        }, 401)

    return None


def cached_result(key, callback, ttl=CACHE_SECONDS, stale_ttl=0):
    if os.getenv("FC27_BRIDGE_COALESCE_REQUESTS") != "1":
        return _load_cached_result(key, callback, ttl, stale_ttl)

    # Calls with distinct freshness requirements never share a response.
    flight_key = (key, ttl, stale_ttl)
    with cache_lock:
        flight = inflight_cache.get(flight_key)
        owner = flight is None
        if owner:
            flight = inflight_cache[flight_key] = Future()

    if not owner:
        return flight.result(timeout=10)

    try:
        result = _load_cached_result(key, callback, ttl, stale_ttl)
        flight.set_result(result)
        return result
    except BaseException as error:
        flight.set_exception(error)
        raise
    finally:
        with cache_lock:
            del inflight_cache[flight_key]


def _load_cached_result(key, callback, ttl, stale_ttl):
    now = time.time()

    with cache_lock:
        saved = cache.get(key)

        if saved and saved["expires"] > now:
            return {
                **saved["result"],
                "cached": True,
                "stale": False
            }

    try:
        result = callback()
    except Exception:
        # Public recent-match display only. Official imports never opt in.
        if stale_ttl and saved and time.time() <= saved["expires"] + stale_ttl:
            return {**saved["result"], "cached": True, "stale": True}
        raise

    with cache_lock:
        if len(cache) > 100:
            cache.clear()

        cache[key] = {
            "expires": time.time() + ttl,
            "result": result
        }

    return {
        **result,
        "cached": False,
        "stale": False
    }


def handle_error(error):
    app.logger.exception(
        "FC27 EA Bridge request failed"
    )

    return reply({
        "ok": False,
        "error": type(error).__name__,
        "message": (
            "Données EA indisponibles. "
            "Consulter les logs Render."
        )
    }, 502)


def validate_club_id(club_id):
    return bool(
        re.fullmatch(r"\d{1,16}", club_id)
    )


def safe_ea_data(data):
    """
    Vérifie que les données peuvent être
    renvoyées en JSON et limite leur taille.
    """
    encoded = json.dumps(
        data,
        ensure_ascii=False,
        default=str
    )

    if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ValueError(
            "EA_RESPONSE_TOO_LARGE"
        )

    return json.loads(encoded)


def count_items(data):
    if isinstance(data, (list, tuple, dict)):
        return len(data)

    return None


@app.get("/")
@app.get("/health")
def health():
    return reply({
        "ok": True,
        "service": "FC27 EA Python Bridge",
        "version": VERSION,
        "status": "online",
        "mode": "read-only"
    })


@app.get("/api/search")
def search():
    club_name = request.args.get(
        "q", ""
    ).strip()

    if (
        len(club_name) < 3
        or len(club_name) > 60
        or re.search(r"[<>\x00-\x1f]", club_name)
    ):
        return reply({
            "ok": False,
            "error": "INVALID_CLUB_NAME"
        }, 400)

    platform = request.args.get("platform", "common-gen5")
    if platform not in PLATFORMS:
        return reply({"ok": False, "error": "PLATFORM_UNSUPPORTED"}, 400)
    try:
        result = cached_result("search-v2:" + platform + ":" + club_name.casefold(),
                               lambda: search_clubs(club_name, platform), ttl=60)
        # Legacy consumers retain their fields, but namesakes are never selected.
        exact = [c for c in result["clubs"] if c["name"].casefold() == club_name.casefold()]
        one = exact[0] if len(exact) == 1 else result["clubs"][0] if len(result["clubs"]) == 1 else None
        return reply({**result, "found": bool(one), "clubId": one["id"] if one else None,
                      "club": one["name"] if one else club_name})
    except Exception as error:
        return handle_error(error)


@app.get("/api/club/<club_id>/info")
def club_info(club_id):
    platform = request.args.get("platform", "common-gen5")
    if platform not in PLATFORMS:
        return reply({"ok": False, "error": "PLATFORM_UNSUPPORTED"}, 400)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", club_id):
        return reply({"ok": False, "error": "INVALID_CLUB_ID"}, 400)
    try:
        return reply(cached_result("info:" + platform + ":" + club_id,
                     lambda: {"ok": True, "clubs": [card] if (card := info(club_id, platform)) else [],
                              "platform": platform, "readOnly": True}, ttl=20))
    except Exception as error:
        return handle_error(error)


@app.get("/api/club/<club_id>/summary")
def club_summary(club_id):
    if not validate_club_id(club_id):
        return reply({
            "ok": False,
            "error": "INVALID_CLUB_ID"
        }, 400)

    try:
        def load():
            api = FC27API()

            members = api.get_member_stats(
                int(club_id)
            )

            matches = api.get_club_matches(
                int(club_id),
                match_type="friendlyMatch",
                count=10
            )

            return {
                "ok": True,
                "clubId": int(club_id),
                "membersCount": count_items(members),
                "friendlyMatchesCount": count_items(matches),
                "eaConnection": "success",
                "readOnly": True,
                "testedAt": datetime.now(
                    timezone.utc
                ).isoformat()
            }

        result = cached_result(
            "summary:" + club_id,
            load
        )

        return reply(result)

    except Exception as error:
        return handle_error(error)


@app.get("/api/club/<club_id>/members")
def club_members(club_id):
    if not validate_club_id(club_id):
        return reply({
            "ok": False,
            "error": "INVALID_CLUB_ID"
        }, 400)

    try:
        def load():
            api = FC27API()

            members = api.get_member_stats(
                int(club_id)
            )

            members = safe_ea_data(members)

            return {
                "ok": True,
                "clubId": int(club_id),
                "source": "EA FC27",
                "readOnly": True,
                "membersCount": count_items(members),
                "data": members,
                "fetchedAt": datetime.now(
                    timezone.utc
                ).isoformat()
            }

        result = cached_result(
            "members:" + club_id,
            load
        )

        return reply(result)

    except Exception as error:
        return handle_error(error)


@app.get("/api/club/<club_id>/friendlies")
def club_friendlies(club_id):
    if not validate_club_id(club_id):
        return reply({
            "ok": False,
            "error": "INVALID_CLUB_ID"
        }, 400)

    # Opt-in only: legacy callers keep their flattened match records.
    output_format = request.args.get("format", "records")
    if output_format not in ("records", "raw"):
        return reply({"ok": False, "error": "INVALID_FORMAT"}, 400)

    try:
        def load():
            api = FC27API()

            matches = api.get_club_matches(
                int(club_id),
                match_type="friendlyMatch",
                count=10,
                output=output_format
            )

            matches = safe_ea_data(matches)

            return {
                "ok": True,
                "clubId": int(club_id),
                "source": "EA FC27",
                "matchType": "friendlyMatch",
                "readOnly": True,
                "matchesCount": count_items(matches),
                "data": matches,
                "fetchedAt": datetime.now(
                    timezone.utc
                ).isoformat()
            }

        result = cached_result(
            "friendlies:" + club_id + ":" + output_format,
            load,
            ttl=60
        )

        return reply(result)

    except Exception as error:
        return handle_error(error)


@app.get("/api/club/<club_id>/matches")
def club_recent_matches(club_id):
    if not validate_club_id(club_id):
        return reply({"ok": False, "error": "INVALID_CLUB_ID"}, 400)
    platform = request.args.get("platform", "common-gen5")
    if platform not in PLATFORMS:
        return reply({"ok": False, "error": "PLATFORM_UNSUPPORTED"}, 400)
    try:
        def load():
            kinds = ("friendlyMatch", "leagueMatch", "playoffMatch")
            rows, unavailable = [], []
            def read(kind):
                api = FC27API() if platform == "common-gen5" else FC27API(platform=platform)
                data = api.get_club_matches(int(club_id), match_type=kind, count=10, output="raw")
                if not isinstance(data, list):
                    raise ValueError("Invalid EA response")
                return [{**m, "relMatchType": kind} for m in data if isinstance(m, dict)]
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = {pool.submit(read, kind): kind for kind in kinds}
                for future in as_completed(futures):
                    try:
                        rows.extend(future.result())
                    except Exception:
                        unavailable.append(futures[future])
            if len(unavailable) == len(kinds):
                raise RuntimeError("All EA categories unavailable")
            rows.sort(key=lambda m: int(m.get("timestamp") or 0), reverse=True)
            unique = {}
            for match in rows:
                unique.setdefault(str(match.get("matchId")), match)
            data = safe_ea_data(list(unique.values()))
            return {"ok": True, "clubId": int(club_id), "platform": platform, "source": "EA FC27", "readOnly": True,
                    "data": data, "matchesCount": len(data), "unavailableTypes": sorted(unavailable),
                    "fetchedAt": datetime.now(timezone.utc).isoformat()}
        return reply(cached_result("recent:" + ("nx:" if platform == "nx" else "") + club_id, load, ttl=60, stale_ttl=900))
    except Exception as error:
        return handle_error(error)


@app.get("/test")
def test():
    return club_summary("66712")


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(
            os.environ.get("PORT", 10000)
        )
    )
