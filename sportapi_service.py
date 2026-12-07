"""Server-side SportAPI.ai client with bounded caching and no browser credentials."""
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from local_time import to_yemen, yemen_now

BASE_URL = "https://sportapi.ai/api"

logger = logging.getLogger("MarzouqiFlix")
_lock = threading.RLock()
_cache = {}
_binary_cache = {}

COUNTRY_AR = {
    "EG": "مصر", "EGY": "مصر", "Egypt": "مصر", "SA": "السعودية", "KSA": "السعودية",
    "Saudi Arabia": "السعودية", "AE": "الإمارات", "UAE": "الإمارات", "United Arab Emirates": "الإمارات",
    "QA": "قطر", "QAT": "قطر", "Qatar": "قطر", "KW": "الكويت", "KWT": "الكويت", "Kuwait": "الكويت",
    "BH": "البحرين", "BHR": "البحرين", "Bahrain": "البحرين", "OM": "عُمان", "Oman": "عُمان",
    "IQ": "العراق", "IRQ": "العراق", "Iraq": "العراق", "JO": "الأردن", "Jordan": "الأردن",
    "LB": "لبنان", "Lebanon": "لبنان", "SY": "سوريا", "Syria": "سوريا", "YE": "اليمن", "Yemen": "اليمن",
    "MA": "المغرب", "MAR": "المغرب", "Morocco": "المغرب", "DZ": "الجزائر", "ALG": "الجزائر", "Algeria": "الجزائر",
    "TN": "تونس", "TUN": "تونس", "Tunisia": "تونس", "LY": "ليبيا", "Libya": "ليبيا", "SD": "السودان", "Sudan": "السودان",
    "PS": "فلسطين", "Palestine": "فلسطين", "ZA": "جنوب إفريقيا", "ZAF": "جنوب إفريقيا", "South Africa": "جنوب إفريقيا",
    "NG": "نيجيريا", "NGA": "نيجيريا", "Nigeria": "نيجيريا", "GH": "غانا", "GHA": "غانا", "Ghana": "غانا",
    "SN": "السنغال", "SEN": "السنغال", "Senegal": "السنغال", "KE": "كينيا", "KEN": "كينيا", "Kenya": "كينيا",
    "TZ": "تنزانيا", "TZA": "تنزانيا", "Tanzania": "تنزانيا", "CM": "الكاميرون", "CMR": "الكاميرون", "Cameroon": "الكاميرون",
    "CD": "جمهورية الكونغو الديمقراطية", "COD": "جمهورية الكونغو الديمقراطية", "DR Congo": "جمهورية الكونغو الديمقراطية",
    "CG": "الكونغو", "COG": "الكونغو", "Congo": "الكونغو", "CI": "ساحل العاج", "CIV": "ساحل العاج", "Ivory Coast": "ساحل العاج",
    "UG": "أوغندا", "UGA": "أوغندا", "Uganda": "أوغندا", "ZM": "زامبيا", "ZMB": "زامبيا", "Zambia": "زامبيا",
    "ZW": "زيمبابوي", "ZWE": "زيمبابوي", "Zimbabwe": "زيمبابوي", "AO": "أنغولا", "AGO": "أنغولا", "Angola": "أنغولا",
    "ET": "إثيوبيا", "ETH": "إثيوبيا", "Ethiopia": "إثيوبيا", "ML": "مالي", "MLI": "مالي", "Mali": "مالي",
    "RW": "رواندا", "RWA": "رواندا", "Rwanda": "رواندا", "MZ": "موزمبيق", "MOZ": "موزمبيق", "Mozambique": "موزمبيق",
    "BW": "بوتسوانا", "BWA": "بوتسوانا", "Botswana": "بوتسوانا", "NA": "ناميبيا", "NAM": "ناميبيا", "Namibia": "ناميبيا",
    "BF": "بوركينا فاسو", "BFA": "بوركينا فاسو", "Burkina Faso": "بوركينا فاسو", "GA": "الغابون", "GAB": "الغابون", "Gabon": "الغابون",
    "GN": "غينيا", "GIN": "غينيا", "Guinea": "غينيا", "SL": "سيراليون", "SLE": "سيراليون", "Sierra Leone": "سيراليون",
    "LR": "ليبيريا", "LBR": "ليبيريا", "Liberia": "ليبيريا", "TG": "توغو", "TGO": "توغو", "Togo": "توغو",
    "BJ": "بنين", "BEN": "بنين", "Benin": "بنين", "GM": "غامبيا", "GMB": "غامبيا", "Gambia": "غامبيا",
    "MR": "موريتانيا", "MRT": "موريتانيا", "Mauritania": "موريتانيا", "BI": "بوروندي", "BDI": "بوروندي", "Burundi": "بوروندي",
    "MW": "مالاوي", "MWI": "مالاوي", "Malawi": "مالاوي", "SS": "جنوب السودان", "SSD": "جنوب السودان", "South Sudan": "جنوب السودان",
    "ER": "إريتريا", "ERI": "إريتريا", "Eritrea": "إريتريا", "SO": "الصومال", "SOM": "الصومال", "Somalia": "الصومال",
    "MG": "مدغشقر", "MDG": "مدغشقر", "Madagascar": "مدغشقر", "Africa": "أفريقيا", "CAF": "إفريقيا",
    "Europe": "أوروبا", "Asia": "آسيا",
    "International": "دولي", "World": "العالم",
}
COMPETITION_AR = {
    "Egyptian Premier League": "الدوري المصري الممتاز", "Egyptian Pro League": "الدوري المصري للمحترفين",
    "Saudi Pro League": "دوري روشن السعودي", "Saudi Professional League": "الدوري السعودي للمحترفين",
    "UAE Pro League": "دوري المحترفين الإماراتي", "Qatar Stars League": "دوري نجوم قطر",
    "Moroccan Botola": "الدوري المغربي", "Botola Pro": "الدوري المغربي للمحترفين",
    "Algerian Ligue 1": "الدوري الجزائري للمحترفين", "Tunisian Ligue Professionnelle 1": "الرابطة التونسية المحترفة الأولى",
    "CAF Champions League": "دوري أبطال إفريقيا", "CAF Confederation Cup": "كأس الكونفدرالية الإفريقية",
    "CAF Women's Champions League": "دوري أبطال إفريقيا للسيدات", "Africa Cup of Nations": "كأس الأمم الإفريقية",
    "Africa Cup of Nations Qualification": "تصفيات كأس الأمم الإفريقية 2027", "African Nations Championship": "بطولة أمم إفريقيا للمحليين",
    "African Football League": "الدوري الإفريقي لكرة القدم",
    "Arab Club Champions Cup": "كأس الأندية العربية الأبطال", "FIFA World Cup": "كأس العالم",
    "International Friendlies": "مباريات المنتخبات الودية", "Friendlies": "مباريات ودية",
    "UEFA Nations League A": "دوري الأمم الأوروبية - المستوى الأول", "UEFA Nations League - League A": "دوري الأمم الأوروبية - المستوى الأول",
    "UEFA Nations League C": "دوري الأمم الأوروبية - المستوى الثالث", "UEFA Nations League - League C": "دوري الأمم الأوروبية - المستوى الثالث",
}
CLUB_AR = {
    "Al Ahly": "الأهلي", "Al-Ahly": "الأهلي", "Al Ahly SC": "الأهلي", "Zamalek": "الزمالك",
    "Pyramids FC": "بيراميدز", "Al Hilal": "الهلال", "Al-Hilal": "الهلال", "Al Nassr": "النصر",
    "Al-Nassr": "النصر", "Al Ittihad": "الاتحاد", "Al-Ittihad": "الاتحاد", "Al Ain": "العين",
    "Wydad AC": "الوداد", "Raja Casablanca": "الرجاء", "Esperance Tunis": "الترجي", "Espérance Tunis": "الترجي",
    "Club Africain": "النادي الإفريقي", "USM Alger": "اتحاد الجزائر", "CR Belouizdad": "شباب بلوزداد",
    "Ismaily": "الإسماعيلي", "Al Masry": "المصري", "Future FC": "مودرن سبورت", "Modern Sport": "مودرن سبورت",
}
STATUS_AR = {
    "SCHEDULED": "قادمة", "LIVE": "مباشر", "FT": "انتهت", "AET": "انتهت بعد التمديد",
    "PENS": "انتهت بركلات الترجيح", "POSTPONED": "مؤجلة", "CANCELLED": "ملغاة", "SUSPENDED": "متوقفة",
}
ARABIC_COUNTRY_NAMES = {"مصر", "السعودية", "الإمارات", "قطر", "الكويت", "البحرين", "عُمان", "العراق", "الأردن", "لبنان", "سوريا", "اليمن", "المغرب", "الجزائر", "تونس", "ليبيا", "السودان", "فلسطين", "موريتانيا"}
AFRICAN_COUNTRY_NAMES = {"الجزائر", "مصر", "أنغولا", "بنين", "بوتسوانا", "بوركينا فاسو", "بوروندي", "الكاميرون", "الرأس الأخضر", "جمهورية إفريقيا الوسطى", "تشاد", "جزر القمر", "الكونغو", "جمهورية الكونغو الديمقراطية", "ساحل العاج", "جيبوتي", "غينيا الاستوائية", "إريتريا", "إسواتيني", "إثيوبيا", "الغابون", "غامبيا", "غانا", "غينيا", "غينيا بيساو", "كينيا", "ليسوتو", "ليبيريا", "ليبيا", "مدغشقر", "مالاوي", "مالي", "موريتانيا", "موريشيوس", "المغرب", "موزمبيق", "ناميبيا", "النيجر", "نيجيريا", "رواندا", "ساو تومي وبرينسيب", "السنغال", "سيشل", "سيراليون", "الصومال", "جنوب إفريقيا", "جنوب السودان", "السودان", "تنزانيا", "توغو", "تونس", "أوغندا", "زامبيا", "زيمبابوي", "أفريقيا", "إفريقيا"}
AFRICAN_COUNTRY_EN = {"algeria", "angola", "benin", "botswana", "burkina faso", "burundi", "cameroon", "cape verde", "central african republic", "chad", "comoros", "congo", "democratic republic of the congo", "dr congo", "ivory coast", "cote d'ivoire", "djibouti", "egypt", "equatorial guinea", "eritrea", "eswatini", "ethiopia", "gabon", "gambia", "ghana", "guinea", "guinea-bissau", "kenya", "lesotho", "liberia", "libya", "madagascar", "malawi", "mali", "mauritania", "mauritius", "morocco", "mozambique", "namibia", "niger", "nigeria", "rwanda", "sao tome and principe", "senegal", "seychelles", "sierra leone", "somalia", "south africa", "south sudan", "sudan", "tanzania", "togo", "tunisia", "uganda", "zambia", "zimbabwe", "africa", "caf"}


def api_key():
    return (os.getenv("SPORTAPI_AI_KEY") or os.getenv("SPORTAPI_API_KEY") or os.getenv("SPORTAPI_KEY") or "").strip()


def configured():
    return bool(api_key())


def arabic_country(country, geo=""):
    return COUNTRY_AR.get(str(country or "").strip(), COUNTRY_AR.get(str(geo or "").split("-")[0], str(country or geo or "دولي")))


def arabic_competition(name):
    name = str(name or "").strip()
    if name in COMPETITION_AR:
        return COMPETITION_AR[name]
    normalized = re.sub(r"\s+", " ", name).casefold()
    for key, value in COMPETITION_AR.items():
        if key.casefold() == normalized:
            return value
    return name


_TEAM_LOCALIZER = None


def set_team_localizer(localizer):
    global _TEAM_LOCALIZER
    _TEAM_LOCALIZER = localizer if callable(localizer) else None


def arabic_club(name):
    name = str(name or "").strip()
    if name in CLUB_AR:
        return CLUB_AR[name]
    if _TEAM_LOCALIZER:
        try:
            localized = str(_TEAM_LOCALIZER(name) or "").strip()
            if localized:
                return localized
        except Exception:
            pass
    return name


def _freshness(path):
    if path == "leagues":
        return 6 * 60 * 60
    if path.startswith("fixtures/date/"):
        try:
            match_date = date.fromisoformat(path.rsplit("/", 1)[-1])
            return 60 if match_date == yemen_now().date() else 15 * 60
        except ValueError:
            return 5 * 60
    if "/topscorers" in path or path.startswith("standings/"):
        return 30 * 60
    if path.startswith("leagues/"):
        return 60 * 60
    return 5 * 60


def _get_json(path, force=False):
    key = api_key()
    if not key:
        return None, 503, {"configured": False, "error": "SPORTAPI_AI_KEY is not configured"}
    cache_key = f"GET:{path}"
    now = time.monotonic()
    with _lock:
        old = _cache.get(cache_key)
        age = now - old["at"] if old else None
        force_cooldown = 45 if path.startswith("fixtures/date/") else 30
        if old and ((not force and age < _freshness(path)) or (force and age < force_cooldown)):
            meta = dict(old.get("meta") or {})
            meta.update({"configured": True, "cached": True, "stale": False})
            return old["payload"], 200, meta
        headers = {"X-Api-Key": key, "Accept": "application/json", "User-Agent": "MarzouqiFlix/1.0"}
        if old and old.get("etag"):
            headers["If-None-Match"] = old["etag"]
        try:
            req = Request(f"{BASE_URL}/{path.lstrip('/')}", headers=headers)
            with urlopen(req, timeout=18) as response:
                raw = response.read(5_000_001)
                if len(raw) > 5_000_000:
                    raise ValueError("SportAPI response exceeded the size limit")
                import json
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                response_headers = response.headers
                meta = {
                    "configured": True,
                    "cached": False,
                    "stale": False,
                    "etag": response_headers.get("ETag"),
                    "limit": response_headers.get("X-RateLimit-Limit"),
                    "remaining": response_headers.get("X-RateLimit-Remaining"),
                    "reset": response_headers.get("X-RateLimit-Reset"),
                    "month_remaining": response_headers.get("X-RateLimit-Month-Remaining"),
                }
            if not isinstance(payload, dict) or payload.get("success") is False:
                raise ValueError("SportAPI returned an unsuccessful response")
            _cache[cache_key] = {"at": time.monotonic(), "payload": payload, "etag": meta.get("etag"), "meta": meta}
            return payload, 200, meta
        except HTTPError as error:
            if error.code == 304 and old:
                old["at"] = time.monotonic()
                meta = dict(old.get("meta") or {})
                meta.update({"configured": True, "cached": True, "stale": False})
                return old["payload"], 200, meta
            if old:
                meta = dict(old.get("meta") or {})
                meta.update({"configured": True, "cached": True, "stale": True, "error_code": error.code})
                return old["payload"], 200, meta
            meta = {"configured": True, "cached": False, "stale": False, "error_code": error.code}
            if error.code == 429:
                meta["retry_after"] = error.headers.get("Retry-After")
            return {"success": False, "error": f"SportAPI HTTP {error.code}"}, error.code, meta
        except (URLError, TimeoutError, OSError, ValueError) as error:
            logger.warning("SportAPI request failed for %s (%s)", path, type(error).__name__)
            if old:
                meta = dict(old.get("meta") or {})
                meta.update({"configured": True, "cached": True, "stale": True, "error": type(error).__name__})
                return old["payload"], 200, meta
            return {"success": False, "error": type(error).__name__}, 502, {"configured": True, "cached": False, "stale": False, "error": type(error).__name__}


def get_leagues(force=False):
    payload, status, meta = _get_json("leagues", force=force)
    if not isinstance(payload, dict):
        return [], status, meta
    rows = []
    for group in payload.get("data", []) if isinstance(payload.get("data"), list) else []:
        if not isinstance(group, dict):
            continue
        country, geo = group.get("country", ""), group.get("geo", "")
        country_ar = arabic_country(country, geo)
        for raw in group.get("leagues", []) if isinstance(group.get("leagues"), list) else []:
            if not isinstance(raw, dict) or raw.get("id") is None:
                continue
            try:
                league_id = int(raw["id"])
            except (TypeError, ValueError):
                continue
            name = str(raw.get("name") or f"League {league_id}").strip()
            domestic = bool(int(raw.get("domestic") or 0))
            has_fixtures = bool(raw.get("has_fixtures"))
            has_standings = bool(raw.get("has_standings"))
            count = raw.get("fixtures_count")
            geo_key = str(raw.get("geo") or geo or "").split("-")[0].strip().upper()
            country_key = str(country or "").strip().casefold()
            is_african = country_ar in AFRICAN_COUNTRY_NAMES or geo_key in {"CAF", "AF", "AFR"} or country_key in AFRICAN_COUNTRY_EN
            rows.append({
                "id": league_id,
                "sportapi_id": league_id,
                "slug": f"sportapi-{league_id}",
                "name": name,
                "nameAr": arabic_competition(name),
                "country": country,
                "countryAr": country_ar,
                "geo": raw.get("geo") or geo,
                "kind": "club" if domestic else "international",
                "domestic": int(domestic),
                "has_fixtures": has_fixtures,
                "has_standings": has_standings,
                "hasCoverage": has_fixtures or has_standings,
                "available": has_fixtures or has_standings,
                "coverage": {"matches": count, "clubs": raw.get("teams_count"), "teams": raw.get("teams_count"), "standingsGroups": int(has_standings)},
                "provider": "sportapi.ai",
                "format": raw.get("format"),
                "is_arabic": country_ar in ARABIC_COUNTRY_NAMES,
                "is_african": is_african,
            })
    meta = dict(meta)
    meta["count"] = len(rows)
    meta["source"] = "sportapi.ai"
    return rows, status, meta


def get_fixtures(match_date, force=False):
    try:
        parsed = date.fromisoformat(str(match_date))
    except (TypeError, ValueError):
        return [], 400, {"error": "date must use YYYY-MM-DD"}
    path = f"fixtures/date/{parsed.isoformat()}"
    payload, status, meta = _get_json(path, force=force)
    raw_rows = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(raw_rows, list):
        raw_rows = []
    rows = [normalize_fixture(row) for row in raw_rows if isinstance(row, dict)]
    return rows, status, meta


def normalize_fixture(row):
    kickoff = str(row.get("kickoff_utc") or row.get("datetime") or row.get("date") or "")
    try:
        moment = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment_local = to_yemen(moment)
        date_local = moment_local.date().isoformat()
        time_local = moment_local.strftime("%H:%M")
    except (ValueError, OverflowError):
        date_local = str(row.get("date") or "")
        time_local = "—"
    league_id = row.get("league_id")
    try:
        league_id = int(league_id)
    except (TypeError, ValueError):
        league_id = None
    def team(side):
        team_id = row.get(f"{side}_id")
        try:
            team_id = int(team_id)
        except (TypeError, ValueError):
            team_id = None
        name = arabic_club(row.get(f"{side}_team") or row.get(f"{side}_short") or "فريق")
        logo = f"/api/football/sportapi/teams/{team_id}/logo" if team_id else ""
        return name, logo, team_id
    home, home_logo, home_id = team("home")
    away, away_logo, away_id = team("away")
    raw_status = str(row.get("status") or "Scheduled").strip().upper()
    return {
        "id": f"sportapi-{row.get('id', '')}",
        "eventId": row.get("id"),
        "date": kickoff,
        "utcDate": kickoff,
        "kickoff_utc": kickoff,
        "day": date_local,
        "kickoff": time_local,
        "localDate": date_local,
        "localTime": time_local,
        "time": time_local,
        "home": home,
        "away": away,
        "homeLogo": home_logo,
        "awayLogo": away_logo,
        "homeId": home_id,
        "awayId": away_id,
        "homeScore": row.get("home_score"),
        "awayScore": row.get("away_score"),
        "home_score": row.get("home_score"),
        "away_score": row.get("away_score"),
        "status": raw_status,
        "statusAr": STATUS_AR.get(raw_status, raw_status),
        "minute": row.get("minute"),
        "stage": row.get("stage") or "",
        "league": {
            "id": league_id,
            "sportapi_id": league_id,
            "slug": f"sportapi-{league_id}" if league_id is not None else "",
            "name": str(row.get("league_name") or ""),
            "nameAr": arabic_competition(row.get("league_name") or ""),
            "country": str(row.get("league_zone") or ""),
            "countryAr": arabic_country(row.get("league_zone") or "", row.get("league_geo") or ""),
        },
        "league_id": league_id,
        "league_name": str(row.get("league_name") or ""),
        "league_geo": str(row.get("league_geo") or ""),
        "league_zone": str(row.get("league_zone") or ""),
        "venue": str(row.get("venue") or ""),
        "winner": row.get("winner"),
        "data_source": "sportapi.ai",
    }


def get_standings(league_id, force=False):
    try:
        league_id = int(league_id)
    except (TypeError, ValueError):
        return None, 400, {"error": "invalid league id"}
    return _get_json(f"standings/{league_id}", force=force)


def get_topscorers(league_id, limit=100, force=False):
    try:
        league_id, limit = int(league_id), max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        return None, 400, {"error": "invalid league id or limit"}
    return _get_json(f"leagues/{league_id}/topscorers?limit={limit}", force=force)


def get_league_detail(league_id, force=False):
    try:
        league_id = int(league_id)
    except (TypeError, ValueError):
        return None, 400, {"error": "invalid league id"}
    return _get_json(f"leagues/{league_id}", force=force)


def league_rows_for_day(league_id, match_date, force=False):
    rows, status, meta = get_fixtures(match_date, force=force)
    if status not in (200, 304):
        return [], status, meta
    try:
        target_id = int(league_id)
    except (TypeError, ValueError):
        return [], 400, {"error": "invalid league id"}
    return [row for row in rows if row.get("league_id") == target_id], 200, meta


def normalize_standings(payload):
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data", [])
    if not isinstance(rows, list):
        return []
    output = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        team = item.get("team") if isinstance(item.get("team"), dict) else {}
        team_id = team.get("id")
        try:
            team_id = int(team_id)
        except (TypeError, ValueError):
            team_id = None
        output.append({
            "position": item.get("position"),
            "team": arabic_club(team.get("name") or "فريق"),
            "team_id": team_id,
            "team_logo": f"/api/football/sportapi/teams/{team_id}/logo" if team_id else "",
            "played": item.get("played"), "won": item.get("won"), "draw": item.get("draw"), "lost": item.get("lost"),
            "goals_for": item.get("goals_for"), "goals_against": item.get("goals_against"),
            "goal_difference": item.get("goal_difference"), "points": item.get("points"),
        })
    return output


def normalize_topscorers(payload):
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data", [])
    if not isinstance(rows, list):
        return []
    return [{
        "position": item.get("rank"),
        "player": str(item.get("player_name") or ""),
        "team": arabic_club(item.get("team_name") or ""),
        "team_id": item.get("team_id"),
        "team_logo": f"/api/football/sportapi/teams/{item.get('team_id')}/logo" if item.get("team_id") else "",
        "played": None,
        "goals": item.get("goals"),
        "assists": None,
        "penalties": item.get("penalties"),
    } for item in rows if isinstance(item, dict)]


def get_team_logo(team_id, force=False):
    try:
        team_id = int(team_id)
    except (TypeError, ValueError):
        return None, "", 400
    key = api_key()
    if not key:
        return None, "", 503
    now = time.monotonic()
    cache_key = str(team_id)
    with _lock:
        old = _binary_cache.get(cache_key)
        if old and not force and now - old["at"] < 24 * 60 * 60:
            return old["body"], old["content_type"], 200
        try:
            req = Request(f"{BASE_URL}/teams/{team_id}/logo", headers={"X-Api-Key": key, "Accept": "image/*", "User-Agent": "MarzouqiFlix/1.0"})
            with urlopen(req, timeout=15) as response:
                body = response.read(2_000_001)
                content_type = (response.headers.get("Content-Type") or "image/png").split(";", 1)[0].strip()
            if len(body) > 2_000_000 or not content_type.startswith("image/"):
                return None, "", 502
            _binary_cache[cache_key] = {"at": time.monotonic(), "body": body, "content_type": content_type}
            return body, content_type, 200
        except (HTTPError, URLError, TimeoutError, OSError):
            if old:
                return old["body"], old["content_type"], 200
            return None, "", 502
