[README.md](https://github.com/user-attachments/files/35583976/README.md)
# 🇲🇽 Mexico Macro Monitor

A Streamlit dashboard that tracks Mexico's economy and refreshes itself every day.

**Question:** *Is the peso's strength backed by fundamentals, and how much room does Banxico have to keep cutting rates relative to the Fed?*

## Indicators

| # | Indicator | Source (series ID) | Units | Frequency | Transformation shown |
|---|---|---|---|---|---|
| 1 | Exchange rate FIX | Banco de México SIE (`SF43718`) | MXN per 1 USD (higher = weaker peso) | Daily | Level |
| 2 | Headline inflation | INEGI INPC via Banxico SIE (`SP1`; check vs `SP30578`) | % y/y | Monthly | 100 × (INPC(t)/INPC(t−12) − 1) |
| 3 | Banxico policy rate | Banco de México SIE (`SF61745`) | % per year | Daily | Level |
| 4 | Fed funds target range | Federal Reserve Board via FRED (`DFEDTARU`, `DFEDTARL`) | % per year | Daily | Midpoint; spread vs Banxico |
| 5 | Economic activity (IGAE) | INEGI BIE API (`737219`, seasonally adjusted) | Index 2018 = 100 | Monthly | Level and % y/y |
| 6 | Remittance income | Banco de México SIE (`SE27803`) | USD millions | Monthly | 12-month rolling sum (USD bn) |
| 7 | International reserves | Banco de México SIE (`SF43707`) | USD millions | Weekly | ÷ 1,000 → USD bn |

Sample stored from January 2010; charts default to 2018 onward (adjustable in the sidebar).

## How the automatic refresh works

```
GitHub Actions (daily, 19:23 UTC)  →  fetch_data.py  →  data/*.csv + data/metadata.json + logs/refresh_log.csv
        → commit to repo  →  Streamlit Community Cloud redeploys  →  app.py reads the files
```

* **Last successful refresh** (pipeline run time) is shown separately from each chart's **latest observation date** (last period published by the source).
* If a source is down, the previous data are kept and the failure is flagged on the chart and in the log.
* Every run appends one row per series to `logs/refresh_log.csv`, which serves as the refresh evidence.

## Files

| File | Purpose |
|---|---|
| `app.py` | Streamlit dashboard (reads data/ and logs/) |
| `fetch_data.py` | Downloads all series from Banxico, INEGI and FRED |
| `.github/workflows/refresh.yml` | Daily schedule + "Run workflow" button |
| `requirements.txt` | Python 3.12 dependencies |

## Setup

1. Get free API tokens: Banxico SIE (https://www.banxico.org.mx/SieAPIRest/service/v1/token) and INEGI (https://www.inegi.org.mx/servicios/api_indicadores.html, "Token" link).
2. In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**: `BANXICO_TOKEN` and `INEGI_TOKEN`.
3. **Actions → Refresh Mexico data → Run workflow** to fetch data for the first time.
4. Deploy `app.py` on share.streamlit.io (Python 3.12). No secrets are needed in Streamlit.

Run locally: `pip install -r requirements.txt`, `BANXICO_TOKEN=... INEGI_TOKEN=... python fetch_data.py`, then `streamlit run app.py`.

*Built with Claude (Anthropic) as the AI coding agent, Nov 2026.*
