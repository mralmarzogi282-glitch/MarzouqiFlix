"""TMDb metadata lookup and poster download for local media indexing.

Only TMDb images are downloaded. Source video/audio/book files are never opened
or copied by this module.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import requests
import logging

API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p"
MAX_POSTER_BYTES = 12 * 1024 * 1024
logger = logging.getLogger(__name__)


class TMDBError(RuntimeError):
    """Safe TMDb failure message; never contains credentials or request URLs."""


class TMDBClient:
    def __init__(
        self,
        api_key: str | None = None,
        bearer_token: str | None = None,
        posters_dir: str = "posters",
        session: requests.Session | None = None,
    ):
        # Reject paths, Arabic text and control characters before values reach
        # urllib3/http.client, otherwise a bad saved setting can abort a scan.
        self.api_key = self._safe_credential(api_key)
        self.bearer_token = self._safe_credential(bearer_token)
        self.posters_dir = posters_dir
        self.session = session or requests.Session()
        self._cache: dict[tuple[str, str, int | None], dict[str, Any] | None] = {}

    @staticmethod
    def _safe_credential(value: str | None) -> str:
        value = str(value or '').strip()
        if not value or any(ord(char) > 127 for char in value) or any(char in value for char in '\r\n\\/'):
            return ''
        return value

    @property
    def enabled(self) -> bool:
        return bool(self.api_key or self.bearer_token)

    def _request_json(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.enabled:
            raise TMDBError("TMDb غير مهيأ بمفتاح API.")
        query = dict(params or {})
        headers = {"Accept": "application/json"}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        elif self.api_key:
            query["api_key"] = self.api_key
        try:
            response = self.session.get(f"{API_BASE}/{endpoint.lstrip('/')}", params=query, headers=headers, timeout=15)
        except (requests.RequestException, UnicodeError) as exc:
            raise TMDBError(f"تعذر الاتصال بخدمة TMDb ({type(exc).__name__}).") from None
        if response.status_code == 401:
            raise TMDBError("رفض TMDb مفتاح API؛ تحقق من إعداد المفتاح.")
        if response.status_code == 429:
            raise TMDBError("وصلت طلبات TMDb إلى حد المعدل؛ أعد المحاولة لاحقاً.")
        if not response.ok:
            raise TMDBError(f"أعاد TMDb رمز HTTP {response.status_code}.")
        try:
            data = response.json()
        except (ValueError, json.JSONDecodeError):
            raise TMDBError("أعاد TMDb استجابة غير صالحة.") from None
        if not isinstance(data, dict):
            raise TMDBError("صيغة استجابة TMDb غير متوقعة.")
        return data

    def _search_one(self, media_type: str, title: str, year: int | None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": title, "include_adult": "false", "language": "ar-SA"}
        if year:
            params["year" if media_type == "movie" else "first_air_date_year"] = year
        data = self._request_json(f"search/{media_type}", params)
        results = data.get("results") or []
        return [entry for entry in results if isinstance(entry, dict)]

    @staticmethod
    def _result_title(result: dict[str, Any], media_type: str) -> str:
        if media_type == "tv":
            return str(result.get("name") or result.get("original_name") or "").strip()
        return str(result.get("title") or result.get("original_title") or "").strip()

    @staticmethod
    def _contains_arabic(value: Any) -> bool:
        return bool(re.search(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]", str(value or "")))

    @staticmethod
    def _contains_latin(value: Any) -> bool:
        return bool(re.search(r"[A-Za-z]", str(value or "")))

    @staticmethod
    def _extract_year(value: Any) -> int | None:
        match = re.match(r"^(\d{4})", str(value or ""))
        try:
            return int(match.group(1)) if match else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _extract_age_rating(details: dict[str, Any], media_type: str) -> str | None:
        """Pick a stable audience certification from TMDb's regional ratings."""
        candidates = []
        if media_type == "movie":
            results = (details.get("release_dates") or {}).get("results") or []
            for country in ("US", "GB", "CA", "AU"):
                block = next((x for x in results if isinstance(x, dict) and x.get("iso_3166_1") == country), None)
                if block:
                    candidates.extend(x.get("certification") for x in (block.get("release_dates") or []) if isinstance(x, dict))
        else:
            results = (details.get("content_ratings") or {}).get("results") or []
            for country in ("US", "GB", "CA", "AU"):
                block = next((x for x in results if isinstance(x, dict) and x.get("iso_3166_1") == country), None)
                if block and block.get("rating"):
                    candidates.append(block.get("rating"))
        return next((str(value).strip() for value in candidates if str(value or "").strip()), None)

    @staticmethod
    def _extract_movie_collection(details: dict[str, Any], media_type: str) -> dict[str, Any]:
        """Normalize belongs_to_collection for movies only; TV has no movie collection fields."""
        collection = details.get("belongs_to_collection") if media_type == "movie" else None
        if not isinstance(collection, dict):
            collection = {}
        collection_id = collection.get("id")
        try:
            collection_id = int(collection_id) if collection_id is not None else None
        except (TypeError, ValueError):
            collection_id = None
        return {
            "tmdb_collection_id": collection_id,
            "tmdb_collection_name": str(collection.get("name") or "").strip() or None,
            "tmdb_collection_poster": str(collection.get("poster_path") or "").strip() or None,
        }

    def _download_image(self, image_path: str | None, tmdb_id: int | str, kind: str, width: str, refresh: bool = False) -> str | None:
        if not image_path or not isinstance(image_path, str) or not image_path.startswith("/"):
            return None
        parsed = urlparse(image_path)
        basename = os.path.basename(parsed.path)
        if not basename or basename in {".", ".."}:
            return None
        basename = re.sub(r"[^A-Za-z0-9._-]", "_", basename)[:120]
        folder = os.path.join(self.posters_dir, str(tmdb_id))
        filename = f"{kind}_{basename}"
        os.makedirs(folder, exist_ok=True)
        destination = os.path.join(folder, filename)
        if not refresh and os.path.isfile(destination) and os.path.getsize(destination) > 0:
            return f"{tmdb_id}/{filename}"

        url = f"{IMAGE_BASE}/{width}{image_path}"
        temp_path = None
        try:
            response = self.session.get(url, stream=True, timeout=20, headers={"Accept": "image/*"})
            if not response.ok:
                return None
            content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].lower()
            if content_type and not content_type.startswith("image/"):
                return None
            fd, temp_path = tempfile.mkstemp(prefix=f".tmdb-{kind}-", suffix=".part", dir=folder)
            total = 0
            with os.fdopen(fd, "wb") as output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_POSTER_BYTES:
                        raise TMDBError("حجم صورة TMDb أكبر من الحد المسموح.")
                    output.write(chunk)
            if total == 0:
                return None
            os.replace(temp_path, destination)
            temp_path = None
            return f"{tmdb_id}/{filename}"
        except TMDBError:
            raise
        except requests.RequestException as exc:
            raise TMDBError(f"تعذر تنزيل بوستر TMDb ({type(exc).__name__}).") from None
        except OSError as exc:
            raise TMDBError(f"تعذر حفظ بوستر TMDb ({type(exc).__name__}).") from None
        finally:
            close_response = getattr(locals().get("response"), "close", None)
            if close_response:
                try:
                    close_response()
                except Exception:
                    pass
            if temp_path and os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def _download_poster(self, poster_path: str | None, tmdb_id: int | str, refresh: bool = False) -> str | None:
        return self._download_image(poster_path, tmdb_id, "poster", "w500", refresh)

    def _download_backdrop(self, backdrop_path: str | None, tmdb_id: int | str, refresh: bool = False) -> str | None:
        return self._download_image(backdrop_path, tmdb_id, "backdrop", "w1280", refresh)

    def lookup(self, title: str, year: int | None, prefer_tv: bool = False,
               refresh: bool = False) -> dict[str, Any] | None:
        """Find an item and return normalized metadata plus a local poster filename."""
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if not self.enabled or not title:
            return None
        cache_key = (title.casefold(), "tv" if prefer_tv else "movie", year)
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return dict(cached) if cached else None

        order = ("tv", "movie") if prefer_tv else ("movie", "tv")
        chosen_type = None
        result = None
        for media_type in order:
            results = self._search_one(media_type, title, year)
            if results:
                chosen_type, result = media_type, results[0]
                break
        if not result or not chosen_type:
            self._cache[cache_key] = None
            return None

        tmdb_id = result.get("id")
        if not tmdb_id:
            self._cache[cache_key] = None
            return None
        detail_path = f"{chosen_type}/{int(tmdb_id)}"
        details: dict[str, Any] = {}
        try:
            rating_endpoint = "release_dates" if chosen_type == "movie" else "content_ratings"
            details = self._request_json(detail_path, {"language": "ar-SA", "append_to_response": rating_endpoint})
        except TMDBError as exc:
            logger.warning("TMDb details request failed for %s: %s", detail_path, exc)
            details = {}
        title_field = "name" if chosen_type == "tv" else "title"
        original_title_field = "original_name" if chosen_type == "tv" else "original_title"
        localized_title = str(details.get(title_field) or result.get(title_field) or "").strip()
        overview = details.get("overview") or result.get("overview") or ""
        english_details: dict[str, Any] = {}
        if not overview or not self._contains_arabic(localized_title):
            try:
                english_details = self._request_json(detail_path, {"language": "en-US"})
                overview = overview or english_details.get("overview") or ""
                if not details:
                    details = english_details
            except TMDBError as exc:
                logger.warning("TMDb English title/details request failed for %s: %s", detail_path, exc)

        credits: dict[str, Any] = {}
        try:
            credits = self._request_json(f"{detail_path}/credits")
        except TMDBError as exc:
            logger.warning("TMDb credits request failed for %s: %s", detail_path, exc)
            pass
        cast = []
        for actor in (credits.get("cast") or [])[:20]:
            if not isinstance(actor, dict):
                continue
            profile = actor.get("profile_path")
            cast.append({
                "id": actor.get("id"),
                "name": actor.get("name") or actor.get("original_name") or "",
                "character": actor.get("character") or "",
                "photo": f"{IMAGE_BASE}/w300{profile}" if profile else None,
            })
        crew = []
        for member in credits.get("crew") or []:
            if not isinstance(member, dict) or member.get("job") not in {"Director", "Writer", "Screenplay", "Story"}:
                continue
            crew.append({
                "id": member.get("id"),
                "name": member.get("name") or member.get("original_name") or "",
                "job": member.get("job") or "",
                "department": member.get("department") or "",
            })

        if chosen_type == "tv":
            english_title = english_details.get("name")
            original_title = details.get("original_name") or result.get("original_name")
            date_value = details.get("first_air_date") or result.get("first_air_date")
            runtimes = details.get("episode_run_time") or []
            duration = f"{int(runtimes[0])} دقيقة/حلقة" if runtimes and str(runtimes[0]).isdigit() else None
            country_names = [c.get("name") for c in (details.get("production_countries") or []) if isinstance(c, dict)]
            production_countries = country_names or details.get("origin_country") or []
        else:
            english_title = english_details.get("title")
            original_title = details.get("original_title") or result.get("original_title")
            date_value = details.get("release_date") or result.get("release_date")
            runtime = details.get("runtime")
            duration = f"{int(runtime)} دقيقة" if isinstance(runtime, (int, float)) and runtime > 0 else None
            production_countries = [c.get("name") for c in (details.get("production_countries") or []) if isinstance(c, dict)]

        if self._contains_arabic(localized_title):
            name = localized_title
        elif self._contains_latin(english_title):
            name = str(english_title).strip()
        else:
            name = localized_title or str(details.get(original_title_field) or result.get(original_title_field) or title).strip()

        genres = [g.get("name") for g in (details.get("genres") or []) if isinstance(g, dict) and g.get("name")]
        poster_path = details.get("poster_path") or result.get("poster_path")
        metadata = {
            "tmdb_id": int(tmdb_id),
            "tmdb_media_type": chosen_type,
            "title": str(name or title).strip(),
            "original_title": str(original_title or "").strip() or None,
            "year": self._extract_year(date_value),
            "description": str(overview).strip() or None,
            "tmdb_rating": details.get("vote_average") if details.get("vote_average") is not None else result.get("vote_average"),
            "tmdb_vote_count": details.get("vote_count") if details.get("vote_count") is not None else result.get("vote_count"),
            "country": ", ".join(str(country) for country in production_countries if country) or None,
            "duration": duration,
            "age_rating": self._extract_age_rating(details, chosen_type),
            "cast_json": json.dumps(cast, ensure_ascii=False),
            "crew_json": json.dumps(crew, ensure_ascii=False),
            "genres_json": json.dumps(genres, ensure_ascii=False),
            "tmdb_updated_at": datetime.now().isoformat(timespec="seconds"),
            **self._extract_movie_collection(details, chosen_type),
        }
        try:
            local_poster = self._download_poster(poster_path, tmdb_id, refresh=refresh)
        except TMDBError:
            local_poster = None
        if local_poster:
            metadata["poster"] = local_poster
        try:
            local_backdrop = self._download_backdrop(details.get("backdrop_path") or result.get("backdrop_path"), tmdb_id, refresh=refresh)
        except TMDBError:
            local_backdrop = None
        if local_backdrop:
            metadata["backdrop"] = local_backdrop
        self._cache[cache_key] = dict(metadata)
        return metadata

    def get_by_id(self, tmdb_id: int | str, media_type: str, download_images: bool = False,
                  refresh_images: bool = False) -> dict[str, Any]:
        """Fetch normalized details for a verified TMDb ID without title-based matching."""
        try:
            tmdb_id = int(tmdb_id)
        except (TypeError, ValueError):
            raise TMDBError("معرّف TMDb غير صالح.") from None
        if tmdb_id <= 0 or media_type not in {"movie", "tv"}:
            raise TMDBError("معرّف TMDb أو نوع الوسائط غير صالح.")

        detail_path = f"{media_type}/{tmdb_id}"
        rating_endpoint = "release_dates" if media_type == "movie" else "content_ratings"
        details = self._request_json(
            detail_path,
            {"language": "ar-SA", "append_to_response": f"credits,{rating_endpoint}"},
        )
        if details.get("id") and int(details["id"]) != tmdb_id:
            raise TMDBError("أعاد TMDb سجلاً لا يطابق المعرّف المطلوب.")

        title_field = "name" if media_type == "tv" else "title"
        original_field = "original_name" if media_type == "tv" else "original_title"
        english_details: dict[str, Any] = {}
        localized_title = str(details.get(title_field) or details.get(original_field) or "").strip()
        overview = str(details.get("overview") or "").strip()
        if not self._contains_arabic(localized_title) or not overview:
            try:
                english_details = self._request_json(detail_path, {"language": "en-US"})
            except TMDBError:
                english_details = {}
        english_title = str(english_details.get(title_field) or "").strip()
        if self._contains_arabic(localized_title):
            display_title = localized_title
        else:
            display_title = english_title or localized_title
        overview = overview or str(english_details.get("overview") or "").strip()

        credits = details.get("credits") if isinstance(details.get("credits"), dict) else {}
        cast = []
        for actor in (credits.get("cast") or [])[:20]:
            if not isinstance(actor, dict):
                continue
            profile = actor.get("profile_path")
            cast.append({
                "id": actor.get("id"),
                "name": actor.get("name") or actor.get("original_name") or "",
                "character": actor.get("character") or "",
                "photo": f"{IMAGE_BASE}/w300{profile}" if profile else None,
            })
        crew = []
        for member in credits.get("crew") or []:
            if not isinstance(member, dict) or member.get("job") not in {"Director", "Writer", "Screenplay", "Story"}:
                continue
            crew.append({
                "id": member.get("id"),
                "name": member.get("name") or member.get("original_name") or "",
                "job": member.get("job") or "",
                "department": member.get("department") or "",
            })

        if media_type == "tv":
            date_value = details.get("first_air_date")
            runtimes = details.get("episode_run_time") or []
            duration = f"{int(runtimes[0])} دقيقة/حلقة" if runtimes and str(runtimes[0]).isdigit() else None
            production_countries = [c.get("name") for c in (details.get("production_countries") or []) if isinstance(c, dict)]
            production_countries = production_countries or details.get("origin_country") or []
        else:
            date_value = details.get("release_date")
            runtime = details.get("runtime")
            duration = f"{int(runtime)} دقيقة" if isinstance(runtime, (int, float)) and runtime > 0 else None
            production_countries = [c.get("name") for c in (details.get("production_countries") or []) if isinstance(c, dict)]

        genres = [g.get("name") for g in (details.get("genres") or []) if isinstance(g, dict) and g.get("name")]
        metadata: dict[str, Any] = {
            "tmdb_id": tmdb_id,
            "tmdb_media_type": media_type,
            "title": display_title or localized_title or f"TMDb {tmdb_id}",
            "original_title": str(details.get(original_field) or "").strip() or None,
            "year": self._extract_year(date_value),
            "description": overview or None,
            "tmdb_rating": details.get("vote_average"),
            "tmdb_vote_count": details.get("vote_count"),
            "country": ", ".join(str(value) for value in production_countries if value) or None,
            "duration": duration,
            "age_rating": self._extract_age_rating(details, media_type),
            "cast_json": json.dumps(cast, ensure_ascii=False),
            "crew_json": json.dumps(crew, ensure_ascii=False),
            "genres_json": json.dumps(genres, ensure_ascii=False),
            "tmdb_updated_at": datetime.now().isoformat(timespec="seconds"),
            **self._extract_movie_collection(details, media_type),
            "_poster_path": details.get("poster_path"),
            "_backdrop_path": details.get("backdrop_path"),
        }
        if download_images:
            try:
                poster = self._download_poster(metadata["_poster_path"], tmdb_id, refresh=refresh_images)
            except TMDBError as exc:
                logger.warning("TMDb poster download failed for %s: %s", tmdb_id, exc)
                poster = None
            try:
                backdrop = self._download_backdrop(metadata["_backdrop_path"], tmdb_id, refresh=refresh_images)
            except TMDBError as exc:
                logger.warning("TMDb backdrop download failed for %s: %s", tmdb_id, exc)
                backdrop = None
            if poster:
                metadata["poster"] = poster
            if backdrop:
                metadata["backdrop"] = backdrop
        return metadata
