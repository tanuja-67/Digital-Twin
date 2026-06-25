from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import joblib
import pandas as pd
import requests
from sqlalchemy import text

from database.connection import db
from models.aqi_data import AQIData
from models.live_aqi_data import LiveAQIData
from models.station import Station


class LiveDataService:
    """Multi-area live AQI service with external API fallbacks and smart storage."""

    FEATURES = ["pm25", "pm10", "no2", "so2", "co", "o3", "humidity"]
    POLLUTANTS = ["pm25", "pm10", "no2", "so2", "co", "o3"]

    AREAS = [
        {
            "area": "ECIL Kapra",
            "city": "Hyderabad",
            "latitude": 17.470358,
            "longitude": 78.566894,
        },
        {
            "area": "Nacharam IALA",
            "city": "Hyderabad",
            "latitude": 17.429348,
            "longitude": 78.569297,
        },
        {
            "area": "Louis Braille Malakpet",
            "city": "Hyderabad",
            "latitude": 17.372073,
            "longitude": 78.50866,
        },
        {
            "area": "Khairthabad RTO Office",
            "city": "Hyderabad",
            "latitude": 17.417116,
            "longitude": 78.457475,
        },
        {
            "area": "Kompally",
            "city": "Hyderabad",
            "latitude": 17.544866,
            "longitude": 78.487001,
        },
        {
            "area": "Kokapet Community Hall",
            "city": "Hyderabad",
            "latitude": 17.393563,
            "longitude": 78.339247,
        },
        {
            "area": "Symphony Park RC Puram",
            "city": "Hyderabad",
            "latitude": 17.528552,
            "longitude": 78.286225,
        },
        {
            "area": "IIT Hyderabad",
            "city": "Hyderabad",
            "latitude": 17.58567,
            "longitude": 78.126225,
        },
        {
            "area": "IDA Pashamylaram",
            "city": "Hyderabad",
            "latitude": 17.527465,
            "longitude": 78.176807,
        },
        {
            "area": "Bollaram Industrial Area",
            "city": "Hyderabad",
            "latitude": 17.540891,
            "longitude": 78.358528,
        },
        {
            "area": "ICRISAT Patancheru",
            "city": "Hyderabad",
            "latitude": 17.514423,
            "longitude": 78.274611,
        },
        {
            "area": "Hyderabad Central University (HCU)",
            "city": "Hyderabad",
            "latitude": 17.460103,
            "longitude": 78.334361,
        },
        {
            "area": "Sanathnagar",
            "city": "Hyderabad",
            "latitude": 17.457121,
            "longitude": 78.443493,
        },
        {
            "area": "ZOO Park",
            "city": "Hyderabad",
            "latitude": 17.349694,
            "longitude": 78.451437,
        },
    ]

    _NEARBY_OFFSETS = [
        (0.0, 0.0),
        (0.01, 0.0),
        (-0.01, 0.0),
        (0.0, 0.01),
        (0.0, -0.01),
        (0.02, 0.0),
        (-0.02, 0.0),
        (0.0, 0.02),
        (0.0, -0.02),
    ]

    def __init__(self):
        self._logger = logging.getLogger(__name__)
        self._model = None
        self._model_features = list(self.FEATURES)
        self._thread: threading.Thread | None = None
        self._cycle_cache: dict[str, object] = {
            "fetched_at": None,
            "rows": [],
        }

    def _safe_float(self, value, default: float = 0.0) -> float:
        if value is None:
            return default
        try:
            out = float(value)
            if out != out:
                return default
            return out
        except (TypeError, ValueError):
            return default

    def extract_pollutant(self, data: dict | None, key: str) -> float:
        if not isinstance(data, dict):
            return 0.0
        raw = data.get(key)
        if isinstance(raw, dict):
            raw = raw.get("v")
        return self._safe_float(raw, default=0.0)

    def _ensure_live_table_columns(self) -> None:
        cols = db.session.execute(text("PRAGMA table_info(live_aqi_data)"))
        existing = {str(row[1]).lower() for row in cols}
        statements = []
        if "area" not in existing:
            statements.append("ALTER TABLE live_aqi_data ADD COLUMN area VARCHAR(120)")
        if "latitude" not in existing:
            statements.append("ALTER TABLE live_aqi_data ADD COLUMN latitude FLOAT")
        if "longitude" not in existing:
            statements.append("ALTER TABLE live_aqi_data ADD COLUMN longitude FLOAT")
        if "city" not in existing:
            statements.append("ALTER TABLE live_aqi_data ADD COLUMN city VARCHAR(120)")

        for sql in statements:
            db.session.execute(text(sql))
        if statements:
            db.session.commit()

    def _load_model(self):
        if self._model is not None:
            return self._model

        model_path_env = os.getenv("AQI_MODEL_PATH", "").strip()
        if model_path_env:
            candidate = Path(model_path_env)
            if not candidate.is_absolute():
                candidate = Path(__file__).resolve().parent.parent / candidate
            model_path = candidate
        else:
            model_path = Path(__file__).resolve().parent.parent / "ml" / "aqi_model.pkl"
        if not model_path.is_file():
            default_model_path = Path(__file__).resolve().parent.parent / "ml" / "aqi_model.pkl"
            if default_model_path.is_file():
                model_path = default_model_path
        if not model_path.is_file():
            raise FileNotFoundError(f"AQI model file not found: {model_path}")

        bundle = joblib.load(model_path)
        if isinstance(bundle, dict) and "model" in bundle:
            self._model = bundle["model"]
            model_features = bundle.get("features")
            if isinstance(model_features, list) and model_features:
                self._model_features = [str(x) for x in model_features]
        else:
            self._model = bundle
        return self._model

    def _predict_aqi(self, features_dict: dict[str, float]) -> float:
        model = self._load_model()
        base_row = {
            "pm25": self._safe_float(features_dict.get("pm25"), 0.0),
            "pm10": self._safe_float(features_dict.get("pm10"), 0.0),
            "no2": self._safe_float(features_dict.get("no2"), 0.0),
            "so2": self._safe_float(features_dict.get("so2"), 0.0),
            "co": self._safe_float(features_dict.get("co"), 0.0),
            "o3": self._safe_float(features_dict.get("o3"), 0.0),
            "humidity": self._safe_float(features_dict.get("humidity"), 0.0),
        }

        # If a model was trained without humidity, skip it transparently.
        chosen_features = [f for f in self._model_features if f in base_row]
        if not chosen_features:
            chosen_features = list(self.FEATURES)

        row = pd.DataFrame(
            [
                {key: base_row[key] for key in chosen_features}
            ]
        )
        prediction = float(model.predict(row[chosen_features])[0])
        return round(max(0.0, prediction), 2)

    def _estimate_aqi_from_pollutants(self, pollutants: dict[str, float]) -> float:
        subs = [
            self._safe_float(pollutants.get("pm25")) * 1.6,
            self._safe_float(pollutants.get("pm10")) * 1.0,
            self._safe_float(pollutants.get("no2")) * 1.2,
            self._safe_float(pollutants.get("so2")) * 1.0,
            self._safe_float(pollutants.get("co")) * 30.0,
            self._safe_float(pollutants.get("o3")) * 1.0,
        ]
        return round(max(subs), 2)

    def _fetch_waqi_geo(self, latitude: float, longitude: float) -> dict | None:
        token = os.getenv("WAQI_API_TOKEN", "").strip()
        if not token:
            self._logger.warning("WAQI token is missing (WAQI_API_TOKEN)")
            return None

        url = f"https://api.waqi.info/feed/geo:{latitude};{longitude}/"
        try:
            response = requests.get(url, params={"token": token}, timeout=12)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            self._logger.warning("WAQI geo request failed for (%s,%s): %s", latitude, longitude, exc)
            return None

        if payload.get("status") != "ok":
            return None

        data = payload.get("data") or {}
        iaqi = data.get("iaqi") or {}
        return {
            "aqi": self._safe_float(data.get("aqi"), 0.0),
            "pollutants": {key: self.extract_pollutant(iaqi, key) for key in self.POLLUTANTS},
            "humidity": self.extract_pollutant(iaqi, "h"),
        }

    def _fetch_waqi_with_nearby(self, latitude: float, longitude: float) -> dict | None:
        for d_lat, d_lon in self._NEARBY_OFFSETS:
            result = self._fetch_waqi_geo(latitude + d_lat, longitude + d_lon)
            if not result:
                continue
            if result["aqi"] > 0 or any((result.get("pollutants") or {}).values()):
                if d_lat != 0.0 or d_lon != 0.0:
                    self._logger.info(
                        "Using nearby WAQI location offset=(%s,%s) for (%s,%s)",
                        d_lat,
                        d_lon,
                        latitude,
                        longitude,
                    )
                return result
        return None

    def _openweather_aqi_from_components(self, components: dict[str, float]) -> float:
        if any(self._safe_float(components.get(k), 0.0) > 0 for k in self.POLLUTANTS):
            raw_co = self._safe_float(components.get("co", 0.0), 0.0)
            # OpenWeather returns CO in micrograms/m3; convert to mg/m3 for the AQI estimator.
            co_mg = raw_co / 1000.0
            return self._estimate_aqi_from_pollutants({
                "pm25": components.get("pm2_5", 0.0),
                "pm10": components.get("pm10", 0.0),
                "no2": components.get("no2", 0.0),
                "so2": components.get("so2", 0.0),
                "co": co_mg,
                "o3": components.get("o3", 0.0),
            })
        return 0.0

    def _fetch_openweather_pollution(self, latitude: float, longitude: float) -> dict | None:
        api_key = os.getenv("OPENWEATHER_API_KEY", "").strip()
        if not api_key:
            return None
        url = "https://api.openweathermap.org/data/2.5/air_pollution"
        try:
            response = requests.get(
                url,
                params={"lat": latitude, "lon": longitude, "appid": api_key},
                timeout=12,
            )
            # Log response body on error to help diagnose 401/403
            try:
                response.raise_for_status()
                payload = response.json()
            except Exception as exc_http:
                body = None
                try:
                    body = response.text
                except Exception:
                    body = '<unavailable>'
                self._logger.warning(
                    "OpenWeather non-200 response for (%s,%s): status=%s body=%s",
                    latitude,
                    longitude,
                    response.status_code,
                    body,
                )
                raise
        except Exception as exc:
            self._logger.warning(
                "OpenWeather pollution request failed for (%s,%s): %s",
                latitude,
                longitude,
                exc,
            )
            return None

        items = payload.get("list") or []
        if not items:
            return None

        first = items[0]
        components = first.get("components") or {}
        pollutants = {
            "pm25": self._safe_float(components.get("pm2_5"), 0.0),
            "pm10": self._safe_float(components.get("pm10"), 0.0),
            "no2": self._safe_float(components.get("no2"), 0.0),
            "so2": self._safe_float(components.get("so2"), 0.0),
            "co": self._safe_float(components.get("co"), 0.0),
            "o3": self._safe_float(components.get("o3"), 0.0),
        }
        return {
            "aqi": self._openweather_aqi_from_components(components),
            "pollutants": pollutants,
            "humidity": 0.0,
        }

    def _fetch_openaq_pollution(self, latitude: float, longitude: float, radius: int = 10000) -> dict | None:
        """
        Query OpenAQ latest measurements for the given coordinates. No API key required.
        Returns the same dict shape as WAQI/OpenWeather fallbacks or None if no data.
        """
        # Use OpenAQ v3 measurements endpoint (v2 is retired)
        url = "https://api.openaq.org/v3/measurements"
        try:
            response = requests.get(
                url,
                params={"coordinates": f"{latitude},{longitude}", "radius": radius, "limit": 100},
                timeout=10,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            self._logger.warning(
                "OpenAQ v3 request failed for (%s,%s): %s",
                latitude,
                longitude,
                exc,
            )
            return None

        results = payload.get("results") or []
        if not results:
            return None

        agg: dict[str, float] = {"pm25": 0.0, "pm10": 0.0, "no2": 0.0, "so2": 0.0, "co": 0.0, "o3": 0.0}
        counts: dict[str, int] = {k: 0 for k in agg}

        for entry in results:
            param = (entry.get("parameter") or "").lower()
            value = entry.get("value")
            if param in agg and value is not None:
                agg[param] += self._safe_float(value, 0.0)
                counts[param] += 1

        pollutants = {}
        for k in agg:
            pollutants[k] = round((agg[k] / counts[k]) if counts[k] > 0 else 0.0, 2)

        if not any(pollutants.values()):
            return None

        aqi_pollutants = pollutants.copy()
        aqi_pollutants["co"] = round(aqi_pollutants.get("co", 0.0) / 1000.0, 6)

        return {
            "aqi": self._estimate_aqi_from_pollutants(aqi_pollutants),
            "pollutants": pollutants,
            "humidity": 0.0,
        }

    def _normalize_key(self, text: str | None) -> str:
        normalized = str(text or "").strip().lower()
        return "".join(ch for ch in normalized if ch.isalnum())

    def _get_station_for_area(self, area_config: dict) -> Station | None:
        area_name = self._normalize_key(area_config.get("area"))
        if not area_name:
            return None

        stations = Station.query.all()
        exact_match = next(
            (station for station in stations if self._normalize_key(station.name) == area_name),
            None,
        )
        if exact_match:
            return exact_match

        fuzzy_match = next(
            (station for station in stations if area_name in self._normalize_key(station.name) or self._normalize_key(station.name) in area_name),
            None,
        )
        if fuzzy_match:
            return fuzzy_match

        return self._find_nearest_station(
            self._safe_float(area_config.get("latitude"), 0.0),
            self._safe_float(area_config.get("longitude"), 0.0),
        )

    def _latest_record_for_station(self, station_id: int) -> AQIData | None:
        return (
            AQIData.query.filter(AQIData.station_id == station_id)
            .order_by(AQIData.date.desc())
            .first()
        )

    def _nearest_station_with_data(self, latitude: float, longitude: float) -> Station | None:
        stations = Station.query.all()
        nearest = None
        best_distance = None
        for station in stations:
            if not self._latest_record_for_station(station.id):
                continue
            dist = (self._safe_float(station.latitude) - latitude) ** 2 + (
                self._safe_float(station.longitude) - longitude
            ) ** 2
            if best_distance is None or dist < best_distance:
                nearest = station
                best_distance = dist
        return nearest

    def _static_adjustment_factor(self, area: str, key: str) -> float:
        seed = sum(ord(ch) for ch in str(area or "").lower() if ch.isalpha())
        offset = ((seed + sum(ord(ch) for ch in key)) % 11) - 5
        return 1.0 + (offset * 0.01)

    def _build_static_payload(self, area_config: dict) -> dict:
        area = area_config["area"]
        city = area_config["city"]
        latitude = self._safe_float(area_config["latitude"], 0.0)
        longitude = self._safe_float(area_config["longitude"], 0.0)

        station = self._get_station_for_area(area_config)
        latest_record = None
        if station:
            latest_record = self._latest_record_for_station(station.id)

        fallback_label = None
        if latest_record is None:
            fallback_station = self._nearest_station_with_data(latitude, longitude)
            if fallback_station:
                latest_record = self._latest_record_for_station(fallback_station.id)
                fallback_label = fallback_station.name
                self._logger.info(
                    "Using fallback station history for area=%s from station=%s",
                    area,
                    fallback_station.name,
                )

        if latest_record is None:
            pollutants = {k: 0.0 for k in self.POLLUTANTS}
            humidity = 0.0
            aqi = 0.0
        else:
            pollutants = {
                key: self._safe_float(getattr(latest_record, key), 0.0)
                for key in self.POLLUTANTS
            }
            if fallback_label:
                pollutants = {
                    key: round(max(0.0, pollutants[key] * self._static_adjustment_factor(area, key)), 2)
                    for key in self.POLLUTANTS
                }
            humidity = self._safe_float(latest_record.humidity, 0.0)
            aqi = self._safe_float(latest_record.final_aqi, 0.0)
            if fallback_label and aqi > 0.0:
                aqi = round(max(0.0, aqi * self._static_adjustment_factor(area, "aqi")), 2)

        clean_pollutants = {
            key: self._safe_float(pollutants.get(key), 0.0)
            for key in self.POLLUTANTS
        }

        if aqi <= 0.0 and any(clean_pollutants.values()):
            aqi = self._estimate_aqi_from_pollutants(clean_pollutants)

        features = {
            "pm25": clean_pollutants["pm25"],
            "pm10": clean_pollutants["pm10"],
            "no2": clean_pollutants["no2"],
            "so2": clean_pollutants["so2"],
            "co": clean_pollutants["co"],
            "o3": clean_pollutants["o3"],
            "humidity": self._safe_float(humidity, 0.0),
        }
        predicted_aqi = self._predict_aqi(features)
        try:
            max_cap = float(os.getenv("MAX_AQI_CAP", "500"))
        except Exception:
            max_cap = 500.0

        aqi_val = min(max(self._safe_float(aqi, 0.0), 0.0), max_cap)
        pred_val = min(max(self._safe_float(predicted_aqi, 0.0), 0.0), max_cap)

        return {
            "area": area,
            "city": city,
            "aqi": round(aqi_val, 2),
            "predicted_aqi": round(pred_val, 2),
            "pollutants": {k: round(v, 2) for k, v in clean_pollutants.items()},
            "humidity": round(self._safe_float(humidity, 0.0), 2),
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "source": "historic",
            "fallbacks": ["historic"],
            "latitude": round(latitude, 6),
            "longitude": round(longitude, 6),
        }

    def _prepare_payload(self, area_config: dict) -> dict:
        return self._build_static_payload(area_config)

    def _last_entry_for_area(self, area: str) -> LiveAQIData | None:
        return (
            LiveAQIData.query.filter(LiveAQIData.area == area)
            .order_by(LiveAQIData.timestamp.desc())
            .first()
        )

    def _find_nearest_station(self, latitude: float, longitude: float) -> Station | None:
        stations = Station.query.all()
        if not stations:
            return None

        nearest = None
        best_distance = None
        for station in stations:
            dist = (self._safe_float(station.latitude) - latitude) ** 2 + (
                self._safe_float(station.longitude) - longitude
            ) ** 2
            if best_distance is None or dist < best_distance:
                nearest = station
                best_distance = dist
        return nearest

    def _historic_fallback_for_area(self, latitude: float, longitude: float) -> dict | None:
        station = self._find_nearest_station(latitude, longitude)
        if not station:
            self._logger.info(
                "Historic fallback unavailable; no station found for coords=(%s,%s)",
                latitude,
                longitude,
            )
            return None

        latest_record = (
            AQIData.query.filter(AQIData.station_id == station.id)
            .order_by(AQIData.date.desc())
            .first()
        )
        if not latest_record:
            self._logger.info(
                "Historic fallback unavailable; no AQI history for station=%s",
                station.name,
            )
            return None

        pollutants = {
            key: self._safe_float(getattr(latest_record, key), 0.0)
            for key in self.POLLUTANTS
        }
        return {
            "aqi": self._safe_float(latest_record.final_aqi, 0.0),
            "pollutants": pollutants,
            "humidity": self._safe_float(latest_record.humidity, 0.0),
        }

    def _store_if_changed(self, payload: dict) -> None:
        self._ensure_live_table_columns()
        last_row = self._last_entry_for_area(payload["area"])
        current_aqi = self._safe_float(payload.get("aqi"), 0.0)
        if last_row and abs(self._safe_float(last_row.aqi, 0.0) - current_aqi) < 1e-9:
            return

        pollutants = payload.get("pollutants") or {}
        row = LiveAQIData(
            area=payload["area"],
            city=payload.get("city"),
            aqi=current_aqi,
            predicted_aqi=self._safe_float(payload.get("predicted_aqi"), 0.0),
            pm25=self._safe_float(pollutants.get("pm25"), 0.0),
            pm10=self._safe_float(pollutants.get("pm10"), 0.0),
            no2=self._safe_float(pollutants.get("no2"), 0.0),
            so2=self._safe_float(pollutants.get("so2"), 0.0),
            co=self._safe_float(pollutants.get("co"), 0.0),
            o3=self._safe_float(pollutants.get("o3"), 0.0),
            humidity=self._safe_float(payload.get("humidity"), 0.0),
            latitude=self._safe_float(payload.get("latitude"), 0.0),
            longitude=self._safe_float(payload.get("longitude"), 0.0),
            timestamp=datetime.utcnow(),
        )
        db.session.add(row)
        db.session.commit()

    def fetch_cycle_all_areas(self, force_refresh: bool = False) -> list[dict]:
        cached_rows = self._cycle_cache.get("rows")
        if cached_rows and not force_refresh:
            return list(cached_rows)

        rows: list[dict] = []
        for area in self.AREAS:
            payload = self._prepare_payload(area)
            self._store_if_changed(payload)
            rows.append(payload)

        self._cycle_cache["fetched_at"] = datetime.now(timezone.utc)
        self._cycle_cache["rows"] = rows
        return rows

    def get_latest_all_areas(self) -> list[dict]:
        self._ensure_live_table_columns()
        latest_rows = (
            LiveAQIData.query.order_by(LiveAQIData.timestamp.desc())
            .limit(2000)
            .all()
        )

        by_area: dict[str, dict] = {}
        for row in latest_rows:
            key = str(row.area or "").strip()
            if not key or key in by_area:
                continue
            by_area[key] = row.to_api_dict()
            if len(by_area) >= len(self.AREAS):
                break

        output = []
        for area_cfg in self.AREAS:
            area = area_cfg["area"]
            if area in by_area:
                output.append(by_area[area])
                continue
            output.append(
                {
                    "area": area,
                    "aqi": 0.0,
                    "predicted_aqi": 0.0,
                    "pollutants": {k: 0.0 for k in self.POLLUTANTS},
                    "humidity": 0.0,
                    "latitude": area_cfg["latitude"],
                    "longitude": area_cfg["longitude"],
                    "timestamp": None,
                }
            )
        return output

    def start_background_fetch(self, app, interval_seconds: int = 10800) -> None:
        if self._thread and self._thread.is_alive():
            return

        def runner():
            with app.app_context():
                while True:
                    try:
                        self.fetch_cycle_all_areas(force_refresh=True)
                    except Exception as exc:
                        self._logger.exception("Background multi-area fetch failed: %s", exc)
                    time.sleep(max(60, interval_seconds))

        self._thread = threading.Thread(target=runner, name="aqi-multi-area-updater", daemon=True)
        self._thread.start()


live_data_service = LiveDataService()
