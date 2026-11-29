"""One-Shot Offline Fetcher for NYC DOT Traffic Speeds (i4gi-tjb9) & NYPD Collisions (h9gi-nx95)."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request
import numpy as np

LAT_MIN, LAT_MAX = 40.70, 40.80
LON_MIN, LON_MAX = -74.02, -73.94
GRID_ROWS, GRID_COLS = 4, 4
NUM_SECTORS = GRID_ROWS * GRID_COLS

SPEED_ENDPOINT = "https://data.cityofnewyork.us/resource/i4gi-tjb9.json"
CRASH_ENDPOINT = "https://data.cityofnewyork.us/resource/h9gi-nx95.json"
DEFAULT_OUTPUT_PATH = "Aether/data/manhattan_traffic_profile.json"


def _latlon_to_sector(lat: float, lon: float) -> Optional[int]:
    if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
        return None
    sr = min(GRID_ROWS - 1, max(0, int((lat - LAT_MIN) / (LAT_MAX - LAT_MIN) * GRID_ROWS)))
    sc = min(GRID_COLS - 1, max(0, int((lon - LON_MIN) / (LON_MAX - LON_MIN) * GRID_COLS)))
    return sr * GRID_COLS + sc


def _socrata_get(base_url: str, params: Dict[str, str], timeout: float = 25.0) -> Any:
    qs = urllib.parse.urlencode(params)
    url = f"{base_url}?{qs}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AetherGrid-AI/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_iso_dt(s: str) -> datetime:
    s_clean = s.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s_clean)
    except ValueError:
        return datetime.strptime(s_clean[:19], "%Y-%m-%dT%H:%M:%S")


def _parse_link_midpoint(link_points: str) -> Optional[Tuple[float, float]]:
    if not link_points:
        return None
    pts: List[Tuple[float, float]] = []
    for token in link_points.strip().split():
        parts = token.split(",")
        if len(parts) != 2:
            continue
        try:
            la = float(parts[0])
            lo = float(parts[1])
            if -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0:
                pts.append((la, lo))
        except ValueError:
            continue
    if not pts:
        return None
    return pts[len(pts) // 2]


def build_fallback_manhattan_profile() -> Dict[str, Any]:
    """
    Constructs a realistic fallback Manhattan traffic & collision profile from
    published NYC DOT diurnal curves and shifting Midtown -> Lower/Outer demand patterns.
    """
    # Published-style NYC DOT Manhattan weekday diurnal speed-loss curve (24 hours)
    hourly_base_rho = np.array([
        0.10, 0.08, 0.07, 0.07, 0.09, 0.16,
        0.30, 0.48, 0.58, 0.54, 0.46, 0.45,
        0.47, 0.48, 0.50, 0.54, 0.60, 0.62,
        0.56, 0.45, 0.34, 0.26, 0.20, 0.14,
    ], dtype=np.float64)

    bg_congestion = np.zeros((24, NUM_SECTORS), dtype=np.float64)
    hourly_sector_probs = np.zeros((24, NUM_SECTORS), dtype=np.float64)

    for h in range(24):
        is_morning = 6 <= h <= 13
        is_evening = 16 <= h <= 22
        for s in range(NUM_SECTORS):
            sr, sc = s // GRID_COLS, s % GRID_COLS
            # Central Midtown (rows 1..2, cols 1..2) is more congested overall
            is_midtown = (1 <= sr <= 2) and (1 <= sc <= 2)
            spatial_factor = 1.20 if is_midtown else 0.85
            if is_evening and sr <= 1:
                spatial_factor *= 1.15
            bg_congestion[h, s] = float(np.clip(hourly_base_rho[h] * spatial_factor, 0.02, 0.90))

            # Spatial demand shifts from Midtown (06-13h) to Lower/Outer (16-22h)
            if is_morning:
                w = 3.0 if is_midtown else 1.0
            elif is_evening:
                w = 2.6 if (sr == 0 or sc in (0, 3)) else 1.2
            else:
                w = 1.6 if is_midtown else 1.0
            hourly_sector_probs[h, s] = w
        hourly_sector_probs[h] /= float(np.sum(hourly_sector_probs[h]))

    # Diurnal arrival multiplier (mean == 1.0)
    raw_mult = np.array([
        0.55, 0.45, 0.40, 0.38, 0.42, 0.60,
        0.95, 1.35, 1.55, 1.45, 1.25, 1.20,
        1.25, 1.25, 1.30, 1.40, 1.55, 1.60,
        1.40, 1.15, 0.95, 0.80, 0.70, 0.60,
    ], dtype=np.float64)
    raw_mult /= float(np.mean(raw_mult))

    templates = []
    for h in range(24):
        s = int(np.argmax(hourly_sector_probs[h]))
        sr, sc = s // GRID_COLS, s % GRID_COLS
        lat = LAT_MIN + (sr + 0.5) / GRID_ROWS * (LAT_MAX - LAT_MIN)
        lon = LON_MIN + (sc + 0.5) / GRID_COLS * (LON_MAX - LON_MIN)
        templates.append({
            "hour": h,
            "sector": s,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "street_name": "Midtown Arterial" if (1 <= sr <= 2) else "Lower/Outer Corridor",
            "injured": 2,
            "killed": 0,
        })

    return {
        "schema": "aeg-traffic-1",
        "source": "fallback_manhattan_prior",
        "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "speed_rows_used": 0,
        "crash_rows_used": 0,
        "speed_window": ["fallback", "fallback"],
        "crash_window": ["fallback", "fallback"],
        "bbox": {"lat_min": LAT_MIN, "lat_max": LAT_MAX, "lon_min": LON_MIN, "lon_max": LON_MAX},
        "sector_grid": [GRID_ROWS, GRID_COLS],
        "bg_congestion": np.round(bg_congestion, 4).tolist(),
        "hourly_arrival_multiplier": np.round(raw_mult, 4).tolist(),
        "hourly_sector_probs": np.round(hourly_sector_probs, 5).tolist(),
        "severe_collision_templates": templates,
    }


def fetch_and_build_manhattan_profile(output_path: str = DEFAULT_OUTPUT_PATH) -> Dict[str, Any]:
    """
    Fetches 7 days of NYC DOT Traffic Speeds (i4gi-tjb9) and 28 days of NYPD Collisions
    (h9gi-nx95) anchored to each dataset's latest timestamp, and saves to output_path.
    Falls back cleanly to fallback_manhattan_prior if network is unavailable.
    """
    try:
        # 1. Dataset 1: NYC DOT Real-Time Traffic Speeds
        max_spd_res = _socrata_get(
            SPEED_ENDPOINT,
            {"$select": "max(data_as_of)", "$where": "borough='Manhattan'"},
        )
        max_spd_str = max_spd_res[0]["max_data_as_of"]
        max_spd_dt = _parse_iso_dt(max_spd_str)
        min_spd_dt = max_spd_dt - timedelta(days=7)
        min_spd_str = min_spd_dt.strftime("%Y-%m-%dT%H:%M:%S")

        speed_rows: List[Dict[str, Any]] = []
        for page in range(3):
            rows = _socrata_get(
                SPEED_ENDPOINT,
                {
                    "$select": "data_as_of,speed,link_id,link_points,link_name",
                    "$where": f"borough='Manhattan' AND data_as_of >= '{min_spd_str}'",
                    "$limit": "50000",
                    "$offset": str(page * 50000),
                },
            )
            if not rows:
                break
            speed_rows.extend(rows)
            if len(rows) < 50000:
                break

        link_speeds: Dict[str, List[float]] = defaultdict(list)
        parsed_speed_obs: List[Tuple[str, int, int, float]] = []
        for r in speed_rows:
            try:
                v = float(r.get("speed", -1.0))
            except (TypeError, ValueError):
                continue
            if v <= 0.0 or v > 85.0:
                continue
            mid = _parse_link_midpoint(r.get("link_points", ""))
            if mid is None:
                continue
            sec = _latlon_to_sector(mid[0], mid[1])
            if sec is None:
                continue
            lid = str(r.get("link_id", "unknown"))
            dt_obs = _parse_iso_dt(r["data_as_of"])
            link_speeds[lid].append(v)
            parsed_speed_obs.append((lid, dt_obs.hour, sec, v))

        if len(parsed_speed_obs) < 100:
            raise RuntimeError(f"Insufficient Manhattan speed observations in bbox: {len(parsed_speed_obs)}")

        link_v90 = {
            lid: max(25.0, float(np.percentile(vals, 90)))
            for lid, vals in link_speeds.items()
        }

        cell_rhos: Dict[Tuple[int, int], List[float]] = defaultdict(list)
        hour_rhos: Dict[int, List[float]] = defaultdict(list)
        for lid, hr, sec, v in parsed_speed_obs:
            v90 = link_v90[lid]
            rho = float(np.clip((v90 - v) / v90, 0.0, 0.90))
            cell_rhos[(hr, sec)].append(rho)
            hour_rhos[hr].append(rho)

        global_mean_rho = float(np.mean([rho for lst in hour_rhos.values() for rho in lst]))
        bg_congestion = np.zeros((24, NUM_SECTORS), dtype=np.float64)
        for h in range(24):
            h_mean = float(np.mean(hour_rhos[h])) if hour_rhos[h] else global_mean_rho
            for s in range(NUM_SECTORS):
                if cell_rhos[(h, s)]:
                    bg_congestion[h, s] = float(np.mean(cell_rhos[(h, s)]))
                else:
                    # Blend hour mean with 4-neighbor sector average
                    sr, sc = s // GRID_COLS, s % GRID_COLS
                    neigh_vals = []
                    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        nr, nc = sr + dr, sc + dc
                        if 0 <= nr < GRID_ROWS and 0 <= nc < GRID_COLS:
                            ns = nr * GRID_COLS + nc
                            if cell_rhos[(h, ns)]:
                                neigh_vals.append(float(np.mean(cell_rhos[(h, ns)])))
                    bg_congestion[h, s] = 0.5 * h_mean + 0.5 * float(np.mean(neigh_vals)) if neigh_vals else h_mean

        # 2. Dataset 2: NYPD Motor Vehicle Collisions
        max_cr_res = _socrata_get(
            CRASH_ENDPOINT,
            {"$select": "max(crash_date)", "$where": "borough='MANHATTAN'"},
        )
        max_cr_str = max_cr_res[0]["max_crash_date"]
        max_cr_dt = _parse_iso_dt(max_cr_str)
        min_cr_dt = max_cr_dt - timedelta(days=28)
        min_cr_str = min_cr_dt.strftime("%Y-%m-%dT%H:%M:%S")

        crash_rows = _socrata_get(
            CRASH_ENDPOINT,
            {
                "$select": "crash_date,crash_time,latitude,longitude,on_street_name,number_of_persons_injured,number_of_persons_killed",
                "$where": f"borough='MANHATTAN' AND crash_date >= '{min_cr_str}' AND latitude IS NOT NULL",
                "$limit": "5000",
            },
        )

        hourly_counts = np.zeros(24, dtype=np.float64)
        hourly_sector_counts = np.full((24, NUM_SECTORS), 0.25, dtype=np.float64)  # Laplace +0.25
        severe_templates: List[Dict[str, Any]] = []
        crash_used = 0

        for r in crash_rows:
            try:
                lat = float(r.get("latitude", 0.0))
                lon = float(r.get("longitude", 0.0))
            except (TypeError, ValueError):
                continue
            sec = _latlon_to_sector(lat, lon)
            if sec is None:
                continue
            ct = str(r.get("crash_time", "12:00"))
            try:
                hr = int(ct.split(":")[0]) % 24
            except (ValueError, IndexError):
                hr = 12

            hourly_counts[hr] += 1.0
            hourly_sector_counts[hr, sec] += 1.0
            crash_used += 1

            try:
                inj = int(float(r.get("number_of_persons_injured") or 0))
            except ValueError:
                inj = 0
            try:
                killed = int(float(r.get("number_of_persons_killed") or 0))
            except ValueError:
                killed = 0
            if inj >= 2 or killed >= 1:
                severe_templates.append({
                    "hour": hr,
                    "sector": sec,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "street_name": str(r.get("on_street_name") or "Manhattan Corridor").strip(),
                    "injured": inj,
                    "killed": killed,
                })

        if crash_used < 20:
            raise RuntimeError(f"Insufficient Manhattan crash observations in bbox: {crash_used}")

        # Smooth hourly multiplier with [0.2, 0.6, 0.2] circular kernel & normalize to mean 1.0
        smoothed_mult = np.zeros(24, dtype=np.float64)
        for h in range(24):
            smoothed_mult[h] = (
                0.2 * hourly_counts[(h - 1) % 24]
                + 0.6 * hourly_counts[h]
                + 0.2 * hourly_counts[(h + 1) % 24]
            )
        smoothed_mult /= max(1e-9, float(np.mean(smoothed_mult)))

        hourly_sector_probs = hourly_sector_counts / np.sum(hourly_sector_counts, axis=1, keepdims=True)
        severe_templates.sort(key=lambda t: (-(t["killed"] * 10 + t["injured"]), t["hour"], t["sector"]))

        profile = {
            "schema": "aeg-traffic-1",
            "source": "nyc_open_data_i4gi-tjb9_h9gi-nx95",
            "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "speed_rows_used": len(parsed_speed_obs),
            "crash_rows_used": crash_used,
            "speed_window": [min_spd_str, max_spd_str],
            "crash_window": [min_cr_str, max_cr_str],
            "bbox": {"lat_min": LAT_MIN, "lat_max": LAT_MAX, "lon_min": LON_MIN, "lon_max": LON_MAX},
            "sector_grid": [GRID_ROWS, GRID_COLS],
            "bg_congestion": np.round(bg_congestion, 4).tolist(),
            "hourly_arrival_multiplier": np.round(smoothed_mult, 4).tolist(),
            "hourly_sector_probs": np.round(hourly_sector_probs, 5).tolist(),
            "severe_collision_templates": severe_templates[:100],
        }
    except Exception as exc:
        print(f"[!] Live NYC Open Data fetch failed ({exc}); generating labeled offline fallback prior.")
        profile = build_fallback_manhattan_profile()

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(profile, f, indent=2)
    return profile


if __name__ == "__main__":
    prof = fetch_and_build_manhattan_profile()
    print(
        f"[+] Saved NYC traffic profile ({prof['source']}) to {DEFAULT_OUTPUT_PATH} | "
        f"speed_obs={prof['speed_rows_used']}, crash_obs={prof['crash_rows_used']}, "
        f"templates={len(prof['severe_collision_templates'])}"
    )
