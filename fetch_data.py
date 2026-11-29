"""
fetch_data.py — Mexico Macro Monitor data refresh.

Downloads every series from its primary source, saves one tidy CSV per
indicator in data/, writes data/metadata.json (refresh time, latest
observation per series, status) and appends a line per series to
logs/refresh_log.csv.

Run by the GitHub Actions workflow on a schedule; can also be run locally:
    BANXICO_TOKEN=... INEGI_TOKEN=... python fetch_data.py

If one source fails, the previously saved CSV for that series is kept and
the failure is recorded, so one outage never blanks the dashboard.
"""

from __future__ import annotations

import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
SAMPLE_START = "2010-01-01"  # 15+ years of context; avoids the 2008 Fed target-range break
TIMEOUT = 60
HEADERS = {"User-Agent": "mexico-macro-monitor/1.0 (student project)"}

# ---------------------------------------------------------------------------
# Series catalogue — single source of truth for IDs, units and sources.
# ---------------------------------------------------------------------------
SERIES = {
    "fx_fix": {
        "name": "Exchange rate FIX",
        "source": "Banco de México (SIE API)",
        "source_id": "SF43718",
        "provider": "banxico",
        "units": "MXN per 1 USD",
        "frequency": "Daily (business days)",
        "url": "https://www.banxico.org.mx/SieInternet/consultarDirectorioInternetAction.do?sector=6&accion=consultarCuadro&idCuadro=CF102&locale=es",
    },
    "inpc_index": {
        "name": "Consumer price index (INPC)",
        "source": "INEGI, via Banco de México (SIE API)",
        "source_id": "SP1",
        "provider": "banxico",
        "units": "Index, 2Q July 2018 = 100",
        "frequency": "Monthly",
        "url": "https://www.inegi.org.mx/temas/inpc/",
    },
    "inflation_official": {
        "name": "Annual headline inflation (published)",
        "source": "INEGI, via Banco de México (SIE API)",
        "source_id": "SP30578",
        "provider": "banxico",
        "units": "% year-over-year",
        "frequency": "Monthly",
        "url": "https://www.inegi.org.mx/temas/inpc/",
    },
    "banxico_rate": {
        "name": "Banxico target for the overnight interbank rate",
        "source": "Banco de México (SIE API)",
        "source_id": "SF61745",
        "provider": "banxico",
        "units": "% per year",
        "frequency": "Daily (changes at policy meetings)",
        "url": "https://www.banxico.org.mx/SieInternet/consultarDirectorioInternetAction.do?sector=18&accion=consultarCuadro&idCuadro=CF101&locale=es",
    },
    "remittances": {
        "name": "Remittance income, total",
        "source": "Banco de México (SIE API)",
        "source_id": "SE27803",
        "provider": "banxico",
        "units": "USD millions",
        "frequency": "Monthly",
        "url": "https://www.banxico.org.mx/SieInternet/consultarDirectorioInternetAction.do?sector=1&accion=consultarCuadro&idCuadro=CE81&locale=es",
    },
    "reserves": {
        "name": "International reserves",
        "source": "Banco de México (SIE API)",
        "source_id": "SF43707",
        "provider": "banxico",
        "units": "USD millions",
        "frequency": "Weekly (Friday)",
        "url": "https://www.banxico.org.mx/SieInternet/",
    },
    "igae": {
        "name": "IGAE — Global Economic Activity Indicator (seasonally adjusted)",
        "source": "INEGI (Banco de Información Económica API)",
        "source_id": "737219",
        "provider": "inegi",
        "units": "Index, 2018 = 100, seasonally adjusted",
        "frequency": "Monthly",
        "url": "https://www.inegi.org.mx/temas/igae/",
    },
    "fed_upper": {
        "name": "Federal funds target range — upper limit",
        "source": "Federal Reserve Bank of New York (Markets Data API, EFFR release)",
        "source_id": "targetRateTo (FRED DFEDTARU as backup)",
        "provider": "fed",
        "fred_id": "DFEDTARU",
        "nyfed_field": "targetRateTo",
        "units": "% per year",
        "frequency": "Daily (business days)",
        "url": "https://www.newyorkfed.org/markets/reference-rates/effr",
    },
    "fed_lower": {
        "name": "Federal funds target range — lower limit",
        "source": "Federal Reserve Bank of New York (Markets Data API, EFFR release)",
        "source_id": "targetRateFrom (FRED DFEDTARL as backup)",
        "provider": "fed",
        "fred_id": "DFEDTARL",
        "nyfed_field": "targetRateFrom",
        "units": "% per year",
        "frequency": "Daily (business days)",
        "url": "https://www.newyorkfed.org/markets/reference-rates/effr",
    },
}


# ---------------------------------------------------------------------------
# Source-specific fetchers. Each returns a DataFrame with columns date, value.
# ---------------------------------------------------------------------------
def _to_float(x) -> float | None:
    """Parse values like '5,362.19'; return None for 'N/E' or blanks."""
    try:
        return float(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_banxico(series_id: str, token: str) -> pd.DataFrame:
    end = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    url = (
        "https://www.banxico.org.mx/SieAPIRest/service/v1/series/"
        f"{series_id}/datos/{SAMPLE_START}/{end}"
    )
    r = requests.get(url, headers={**HEADERS, "Bmx-Token": token, "Accept": "application/json"}, timeout=TIMEOUT)
    r.raise_for_status()
    series = r.json()["bmx"]["series"][0]
    rows = [
        {"date": pd.to_datetime(d["fecha"], format="%d/%m/%Y"), "value": _to_float(d["dato"])}
        for d in series.get("datos", [])
    ]
    df = pd.DataFrame(rows, columns=["date", "value"]).dropna()
    if df.empty:
        raise ValueError(f"Banxico returned no observations for {series_id}")
    return df.sort_values("date").reset_index(drop=True)


def fetch_inegi(indicator_id: str, token: str) -> pd.DataFrame:
    """INEGI BIE API. Geography/source codes vary by indicator, so try the
    documented combinations for 'national' in order until one answers."""
    base = "https://www.inegi.org.mx/app/api/indicadores/desarrolladores/jsonxml/INDICATOR"
    attempts = [("0700", "BIE"), ("00", "BIE-BISE"), ("00", "BIE"), ("00000", "BIE")]
    last_error = None
    for geo, src in attempts:
        url = f"{base}/{indicator_id}/es/{geo}/false/{src}/2.0/{token}?type=json"
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            obs = r.json()["Series"][0]["OBSERVATIONS"]
            rows = []
            for o in obs:
                period = str(o["TIME_PERIOD"])  # monthly periods look like '2026/09'
                rows.append({"date": pd.to_datetime(period.replace("/", "-") + "-01"), "value": _to_float(o["OBS_VALUE"])})
            df = pd.DataFrame(rows, columns=["date", "value"]).dropna()
            if not df.empty:
                df = df[df["date"] >= pd.Timestamp(SAMPLE_START)]
                return df.sort_values("date").reset_index(drop=True)
        except Exception as e:  # try the next combination
            last_error = e
    raise RuntimeError(f"INEGI indicator {indicator_id} failed: {last_error}")


_NYFED_CACHE: dict = {}


def fetch_nyfed(field: str) -> pd.DataFrame:
    """Fed funds target range from the New York Fed's EFFR release.
    Each record carries targetRateFrom (lower) and targetRateTo (upper)."""
    if "df" not in _NYFED_CACHE:
        end = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        url = (
            "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
            f"?startDate={SAMPLE_START}&endDate={end}"
        )
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        recs = r.json()["refRates"]
        _NYFED_CACHE["df"] = pd.DataFrame({
            "date": pd.to_datetime([x["effectiveDate"] for x in recs]),
            "targetRateFrom": [_to_float(x.get("targetRateFrom")) for x in recs],
            "targetRateTo": [_to_float(x.get("targetRateTo")) for x in recs],
        })
    raw = _NYFED_CACHE["df"]
    df = raw[["date", field]].rename(columns={field: "value"}).dropna()
    if df.empty:
        raise ValueError(f"NY Fed returned no {field} observations")
    return df.sort_values("date").reset_index(drop=True)


def fetch_fred(series_id: str) -> pd.DataFrame:
    """FRED public CSV download (no API key needed). Backup source; retried
    because FRED sometimes throttles cloud servers."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={SAMPLE_START}"
    last = None
    for _ in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=90)
            r.raise_for_status()
            break
        except Exception as e:
            last = e
    else:
        raise RuntimeError(f"FRED {series_id} failed: {last}")
    raw = pd.read_csv(io.StringIO(r.text))
    date_col = "observation_date" if "observation_date" in raw.columns else raw.columns[0]
    df = pd.DataFrame({
        "date": pd.to_datetime(raw[date_col]),
        "value": pd.to_numeric(raw[series_id], errors="coerce"),
    }).dropna()
    if df.empty:
        raise ValueError(f"FRED returned no observations for {series_id}")
    return df.sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Main refresh routine
# ---------------------------------------------------------------------------
def refresh(banxico_token: str | None = None, inegi_token: str | None = None) -> dict:
    banxico_token = banxico_token or os.environ.get("BANXICO_TOKEN", "")
    inegi_token = inegi_token or os.environ.get("INEGI_TOKEN", "")
    DATA_DIR.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)

    run_time = datetime.now(timezone.utc)
    meta_path = DATA_DIR / "metadata.json"
    old_meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta = {"series": {}, "sample_start": SAMPLE_START}
    log_rows = []

    for key, spec in SERIES.items():
        status, message = "ok", ""
        try:
            if spec["provider"] == "banxico":
                if not banxico_token:
                    raise RuntimeError("BANXICO_TOKEN is not set")
                df = fetch_banxico(spec["source_id"], banxico_token)
            elif spec["provider"] == "inegi":
                if not inegi_token:
                    raise RuntimeError("INEGI_TOKEN is not set")
                df = fetch_inegi(spec["source_id"], inegi_token)
            else:  # Fed target range: NY Fed first, FRED as backup
                try:
                    df = fetch_nyfed(spec["nyfed_field"])
                except Exception as e_ny:
                    df = fetch_fred(spec["fred_id"])
                    spec = {**spec, "source": "Board of Governors of the Federal Reserve System, via FRED (backup; NY Fed failed)",
                            "url": f"https://fred.stlouisfed.org/series/{spec['fred_id']}"}
                    message = f"NY Fed failed ({type(e_ny).__name__}); used FRED backup"
            df.to_csv(DATA_DIR / f"{key}.csv", index=False, date_format="%Y-%m-%d")
            latest = df.iloc[-1]
            entry = {
                **spec,
                "status": "ok",
                "latest_date": latest["date"].strftime("%Y-%m-%d"),
                "latest_value": float(latest["value"]),
                "observations": int(len(df)),
                "last_success_utc": run_time.isoformat(timespec="seconds"),
            }
        except Exception as e:
            status, message = "failed", f"{type(e).__name__}: {e}"[:300]
            prev = old_meta.get("series", {}).get(key, {})
            entry = {**spec, **{k: prev[k] for k in ("latest_date", "latest_value", "observations", "last_success_utc") if k in prev}}
            entry.update(status="failed", error=message)
        meta["series"][key] = entry
        log_rows.append({
            "run_utc": run_time.isoformat(timespec="seconds"),
            "series": key,
            "source_id": spec["source_id"],
            "status": status,
            "latest_date": entry.get("latest_date", ""),
            "latest_value": entry.get("latest_value", ""),
            "observations": entry.get("observations", ""),
            "message": message,
        })
        print(f"[{status.upper():6}] {key:20} {spec['source_id']:10} latest={entry.get('latest_date', '-')} value={entry.get('latest_value', '-')} {message}")

    n_ok = sum(r["status"] == "ok" for r in log_rows)
    meta["last_refresh_utc"] = run_time.isoformat(timespec="seconds")
    meta["refresh_summary"] = f"{n_ok}/{len(log_rows)} series updated"
    # "Last successful refresh" = last run in which every series succeeded.
    if n_ok == len(log_rows):
        meta["last_successful_refresh_utc"] = meta["last_refresh_utc"]
    else:
        meta["last_successful_refresh_utc"] = old_meta.get("last_successful_refresh_utc")
    meta_path.write_text(json.dumps(meta, indent=2, default=str))

    log_path = LOG_DIR / "refresh_log.csv"
    pd.DataFrame(log_rows).to_csv(log_path, mode="a", header=not log_path.exists(), index=False)
    print(f"Refresh finished at {meta['last_refresh_utc']} — {meta['refresh_summary']}")
    return meta


if __name__ == "__main__":
    result = refresh()
    # Fail the GitHub Action only if nothing at all could be fetched.
    ok = sum(s["status"] == "ok" for s in result["series"].values())
    sys.exit(0 if ok > 0 else 1)
