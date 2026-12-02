#!/usr/bin/env python3
"""Find weather windows for a drone mission.

Scores each forecast hour at a site:
  GO       within personal limits
  CAUTION  past a personal limit, or data missing
  NO       past a manufacturer limit or a Part 107 rule

Sources: Open-Meteo hourly forecast (wind at 10/80/120 m, gusts, rain,
temperature, visibility, pressure, wind direction), aviationweather.gov TAF for a nearby airport
(cloud ceiling, visibility), NOAA SWPC planetary Kp forecast, and sun
elevation from astral. Also notes whether the site needs ATC authorization
(FAA airspace classes and UAS facility maps). Flight altitude comes from the target GSD
(calc_drone_gsd.py) or is set directly in the project file.

Inputs: a project JSON file; see projects/example.json.

Usage:
  python weather_windows.py ../projects/example.json
  python weather_windows.py ../projects/example.json --days 2 --csv out.csv

FLIGHT SAFETY DISCLAIMER
This tool is a planning aid only. It is not an official weather briefing
and does not replace the remote pilot's own preflight assessment.
Forecasts can be wrong, and conditions at the site can differ from the
forecast grid and the nearest airport. The remote pilot in command is
responsible for confirming weather, airspace, NOTAMs and all Part 107
requirements from official sources (https://aviationweather.gov) before
every flight. Provided as is, without warranty; see LICENSE.md.
"""
import argparse
import csv
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import requests
from astral import Observer
from astral.sun import elevation

from calc_drone_gsd import SPECS, AGLfromGSD
from perceived_altitude import density_altitude

DISCLAIMER = __doc__[__doc__.index('FLIGHT SAFETY DISCLAIMER'):]

OPEN_METEO = 'https://api.open-meteo.com/v1/forecast'
TAF_URL = 'https://aviationweather.gov/api/data/taf'
KP_URL = 'https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json'
FAA_GIS = 'https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services'
CLASS_AIRSPACE = f'{FAA_GIS}/Class_Airspace/FeatureServer/0/query'
FACILITY_MAP = f'{FAA_GIS}/FAA_UAS_FacilityMap_Data/FeatureServer/0/query'
HOURLY = ['temperature_2m', 'precipitation_probability', 'precipitation', 'visibility',
          'wind_speed_10m', 'wind_speed_80m', 'wind_speed_120m', 'wind_gusts_10m',
          'wind_direction_10m', 'wind_direction_80m', 'wind_direction_120m', 'surface_pressure']

# Part 107.51: 400 ft AGL max, 3 statute miles visibility, 500 ft below clouds
# https://www.ecfr.gov/current/title-14/chapter-I/subchapter-F/part-107/subpart-B/section-107.51
MAX_AGL_FT = 400
CLOUD_CLEARANCE_FT = 500
M_PER_SM = 1609.344
FT_PER_M = 3.28084

# -----------------------------------------------------------------------------
# data sources
# -----------------------------------------------------------------------------

def get_forecast(site, days):
    """Hourly Open-Meteo forecast, in local time at the site."""
    params = {'latitude': site['lat'], 'longitude': site['lon'], 'hourly': ','.join(HOURLY),
              'wind_speed_unit': 'ms', 'timezone': 'auto', 'forecast_days': days}
    r = requests.get(OPEN_METEO, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    tz = ZoneInfo(data['timezone'])
    hourly = data['hourly']
    hours = []
    for i, t in enumerate(hourly['time']):
        hour = {k: hourly[k][i] for k in HOURLY}
        hour['time'] = datetime.fromisoformat(t).replace(tzinfo=tz)
        hours.append(hour)
    return hours

def parse_vis(visib):
    """TAF visibility in statute miles: a number, or a string like '6+'."""
    try:
        return float(str(visib).rstrip('+'))
    except ValueError:
        return None

def get_taf(airports):
    """TAF periods as (start, end, ceiling_ft, visibility_sm); times are epoch UTC.
    Airports without a TAF return nothing."""
    ids = airports if isinstance(airports, str) else ','.join(airports)
    r = requests.get(TAF_URL, params={'ids': ids, 'format': 'json'}, timeout=30)
    r.raise_for_status()
    periods = []
    for taf in r.json():
        for f in taf.get('fcsts', []):
            bases = [c['base'] for c in f.get('clouds') or []
                     if c.get('cover') in ('BKN', 'OVC') and c.get('base') is not None]
            if f.get('vertVis') is not None:
                bases.append(f['vertVis'])
            ceiling = min(bases) if bases else math.inf
            periods.append((f['timeFrom'], f['timeTo'], ceiling, parse_vis(f.get('visib'))))
    return periods

def taf_at(periods, t):
    """Worst ceiling and visibility of all TAF periods (incl. TEMPO/PROB) covering time t."""
    epoch = t.timestamp()
    covering = [p for p in periods if p[0] <= epoch < p[1]]
    if not covering:
        return None, None
    vis = [p[3] for p in covering if p[3] is not None]
    return min(p[2] for p in covering), (min(vis) if vis else None)

def get_kp():
    """Kp forecast as (start time UTC, kp), one value per 3 hours."""
    r = requests.get(KP_URL, timeout=30)
    r.raise_for_status()
    return [(datetime.fromisoformat(k['time_tag']).replace(tzinfo=timezone.utc), k['kp'])
            for k in r.json()]

def kp_at(kp, t):
    if not kp or not kp[0][0] <= t < kp[-1][0] + (kp[1][0] - kp[0][0]):
        return None
    return [v for start, v in kp if start <= t][-1]

def faa_at(url, site, fields):
    """Attributes of the FAA map features at the site."""
    params = {'geometry': f"{site['lon']},{site['lat']}", 'geometryType': 'esriGeometryPoint',
              'inSR': 4326, 'spatialRel': 'esriSpatialRelIntersects', 'outFields': fields,
              'returnGeometry': 'false', 'f': 'json'}
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    if 'error' in data:
        raise ValueError(data['error'])
    return [f['attributes'] for f in data['features']]

def airspace_note(site, agl_ft):
    """Whether flying at agl_ft needs ATC authorization (controlled airspace, Part 107.41)."""
    ground_ft = site.get('elevation_m', 0) * FT_PER_M
    controlled = []
    for a in faa_at(CLASS_AIRSPACE, site, 'NAME,CLASS,LOWER_VAL,LOWER_UOM,LOWER_CODE'):
        if a['CLASS'] not in ('B', 'C', 'D', 'E') or a['LOWER_UOM'] != 'FT':
            continue
        floor_agl = a['LOWER_VAL'] if a['LOWER_CODE'] == 'SFC' else a['LOWER_VAL'] - ground_ft
        if floor_agl <= agl_ft:
            controlled.append(a['NAME'].title())
    if not controlled:
        return 'Class G at flight altitude: no ATC authorization needed'
    grid = faa_at(FACILITY_MAP, site, 'CEILING,APT1_ICAO')
    where = ', '.join(controlled)
    if not grid:
        return f'ATC authorization required ({where}); no facility map grid: apply through DroneZone'
    ceiling = grid[0]['CEILING']
    if ceiling >= agl_ft:
        return f'LAANC approval required ({where}); facility map ceiling {ceiling} ft'
    return (f'ATC authorization required ({where}); facility map ceiling {ceiling} ft is below '
            f'{agl_ft:.0f} ft, so no LAANC auto-approval: apply through DroneZone')

def fetch(name, fn, *args):
    """Run a data request; on failure, warn and carry on without that source."""
    try:
        return fn(*args)
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f'Warning: no {name} data ({e})', file=sys.stderr)
        return None

# -----------------------------------------------------------------------------
# scoring
# -----------------------------------------------------------------------------

def wind_at(hour, agl_m):
    """Wind at flight altitude: linear between the 10, 80 and 120 m forecasts."""
    heights = [10, 80, 120]
    speeds = [hour[f'wind_speed_{h}m'] for h in heights]
    if None in speeds:
        return None
    return float(np.interp(agl_m, heights, speeds))

def direction_at(hour, agl_m):
    """Wind direction (degrees from) at the forecast height nearest flight altitude."""
    h = min([10, 80, 120], key=lambda h: abs(h - agl_m))
    return hour[f'wind_direction_{h}m']

def compass(deg):
    return None if deg is None else ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][round(deg / 45) % 8]

def failures(values, limits):
    """Limits are named max_<value> or min_<value>; returns the ones not met."""
    failed, missing = [], []
    for name, limit in limits.items():
        if name.startswith('_'):
            continue
        kind, var = name.split('_', 1)
        v = values.get(var)
        if v is None:
            missing.append(var)
        elif (kind == 'max' and v > limit) or (kind == 'min' and v < limit):
            failed.append(f'{var} {v:.1f} ({kind} {limit:g})')
    return failed, missing

def score(values, legal, manufacturer, personal):
    no = failures(values, legal)[0] + failures(values, manufacturer)[0]
    caution, missing = failures(values, personal)
    caution = [c for c in caution if c.split()[0] not in {n.split()[0] for n in no}]
    missing = sorted(set(missing + failures(values, legal)[1] + failures(values, manufacturer)[1]))
    reasons = no + caution + [f'no {m} data' for m in missing]
    status = 'NO' if no else 'CAUTION' if caution or missing else 'GO'
    return status, '; '.join(reasons)

def windows(rows):
    """Runs of consecutive GO hours as (first hour, last hour)."""
    runs, start = [], None
    for prev, row in zip([None] + rows, rows + [None]):
        if row and row['status'] == 'GO' and not (prev and prev['status'] == 'GO'):
            start = row['time']
        if prev and prev['status'] == 'GO' and not (row and row['status'] == 'GO'):
            runs.append((start, prev['time']))
    return runs

# -----------------------------------------------------------------------------
# main
# -----------------------------------------------------------------------------

if __name__ == '__main__':
    print(DISCLAIMER, file=sys.stderr)

    parser = argparse.ArgumentParser(description='Find weather windows for a drone mission')
    parser.add_argument('project', help='Project JSON file (see projects/example.json)')
    parser.add_argument('--days', type=int, default=3, help='Forecast days (1-16)')
    parser.add_argument('--all-hours', action='store_true', help='Include hours with the sun below the horizon')
    parser.add_argument('--csv', help='Also write the hourly table to this CSV file')
    args = parser.parse_args()

    with open(args.project) as f:
        project = json.load(f)
    site, mission = project['site'], project['mission']
    drone = project['drones'][mission['drone']]

    # flight altitude
    if 'agl_m' in mission:
        agl_m = mission['agl_m']
    else:
        specs = SPECS[mission['drone']][mission['image_type']]
        agl_m = min(AGLfromGSD(mission['target_gsd_cm'] / 100, specs))
    agl_ft = agl_m * FT_PER_M
    if agl_ft > MAX_AGL_FT:
        sys.exit(f'Flight altitude {agl_ft:.0f} ft AGL is over the Part 107 limit of {MAX_AGL_FT} ft')
    legal = {'min_visibility_m': 3 * M_PER_SM, 'min_ceiling_ft': agl_ft + CLOUD_CLEARANCE_FT}

    airports = site.get('airport') or 'none'
    airports = airports if isinstance(airports, str) else ', '.join(airports)
    print(f"Site: {site['name']}   Drone: {mission['drone']}   "
          f'Altitude: {agl_m:.0f} m ({agl_ft:.0f} ft) AGL   Airport: {airports}')

    note = fetch('FAA airspace', airspace_note, site, agl_ft)
    if note:
        print(f'Airspace: {note}. Check TFRs and NOTAMs separately.')

    try:
        hours = get_forecast(site, args.days)
    except requests.RequestException as e:
        sys.exit(f'No forecast from Open-Meteo, try again later ({e})')
    taf = fetch('TAF', get_taf, site['airport']) if site.get('airport') else None
    kp = fetch('Kp', get_kp)
    observer = Observer(latitude=site['lat'], longitude=site['lon'], elevation=site.get('elevation_m', 0))

    rows = []
    for hour in hours:
        t = hour['time']
        if t < datetime.now(timezone.utc) - timedelta(hours=1):
            continue
        sun = elevation(observer, t)
        if sun < 0 and not args.all_hours:
            continue
        ceiling, taf_vis = taf_at(taf, t) if taf else (None, None)
        vis = [v for v in (hour['visibility'], taf_vis and taf_vis * M_PER_SM) if v is not None]
        values = {
            'wind_ms': wind_at(hour, agl_m),
            'wind_dir_deg': direction_at(hour, agl_m),
            'gust_ms': hour['wind_gusts_10m'],
            'temp_c': hour['temperature_2m'],
            'precip_mm': hour['precipitation'],
            'precip_prob_pct': hour['precipitation_probability'],
            'visibility_m': min(vis) if vis else None,
            'ceiling_ft': ceiling,
            'sun_elevation_deg': sun,
            'kp': kp_at(kp, t),
            'pressure_hpa': hour['surface_pressure'],
            'density_alt_ft': (density_altitude(hour['surface_pressure'], hour['temperature_2m']) * FT_PER_M
                               if None not in (hour['surface_pressure'], hour['temperature_2m']) else None),
        }
        status, reasons = score(values, legal, drone['manufacturer'], drone['personal'])
        rows.append({'time': t, 'status': status, **values, 'reasons': reasons})

    # -----------------------------------------------------------------------------
    # output
    # -----------------------------------------------------------------------------
    def fmt(v, spec):
        return '-' if v is None else 'clear' if v == math.inf else format(v, spec)

    print(f"\n{'time':<16} {'status':<8} {'wind':>5} {'dir':>3} {'gust':>5} {'rain%':>5} "
          f"{'ceil ft':>7} {'vis km':>6} {'sun':>4} {'kp':>4} {'hPa':>5} {'DA ft':>6}  reasons")
    for r in rows:
        vis_km = r['visibility_m'] / 1000 if r['visibility_m'] is not None else None
        print(f"{r['time']:%a %m-%d %H:%M}  {r['status']:<8} {fmt(r['wind_ms'], '5.1f')} "
              f"{compass(r['wind_dir_deg']) or '-':>3} {fmt(r['gust_ms'], '5.1f')} {fmt(r['precip_prob_pct'], '5.0f')} "
              f"{fmt(r['ceiling_ft'], '7.0f')} {fmt(vis_km, '6.1f')} "
              f"{fmt(r['sun_elevation_deg'], '4.0f')} {fmt(r['kp'], '4.1f')} "
              f"{fmt(r['pressure_hpa'], '5.0f')} {fmt(r['density_alt_ft'], '6.0f')}  {r['reasons']}")
    print('\nWind and gusts in m/s; wind and direction (from) at flight altitude, gusts at 10 m.')
    print('hPa: surface pressure; DA: density altitude.')
    print(f'Forecast run {datetime.now().astimezone():%Y-%m-%d %H:%M %Z}. Sources: Open-Meteo, '
          'aviationweather.gov TAF, NOAA SWPC Kp, FAA airspace and UAS facility maps.')

    print('\nGO windows:')
    for start, end in windows(rows):
        print(f'  {start:%a %m-%d %H:%M}-{end + timedelta(hours=1):%H:%M}')
    if not windows(rows):
        print('  none')

    if args.csv:
        with open(args.csv, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
