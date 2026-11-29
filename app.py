"""
Mexico Macro Monitor — Streamlit dashboard.

Question: Is the peso's strength backed by fundamentals, and how much room
does Banxico have to keep cutting rates relative to the Fed?

Data are refreshed on a schedule by GitHub Actions (fetch_data.py), which
commits the CSVs in data/ and the log in logs/. This app only reads them,
so it loads fast and never depends on a live API call.
"""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_PATH = ROOT / "logs" / "refresh_log.csv"
MX_TZ = ZoneInfo("America/Mexico_City")

st.set_page_config(page_title="Mexico Macro Monitor", page_icon="🇲🇽", layout="wide")

GREEN, RED, BLUE, GREY, GOLD = "#0B6E4F", "#C8102E", "#1F4E79", "#7F7F7F", "#B08D2E"


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------
@st.cache_data(ttl=600)
def load_meta() -> dict:
    p = DATA_DIR / "metadata.json"
    return json.loads(p.read_text()) if p.exists() else {}


@st.cache_data(ttl=600)
def load_series(key: str) -> pd.DataFrame:
    p = DATA_DIR / f"{key}.csv"
    if not p.exists():
        return pd.DataFrame(columns=["date", "value"])
    df = pd.read_csv(p, parse_dates=["date"])
    return df.dropna().sort_values("date").reset_index(drop=True)


def fmt_time(iso: str | None) -> str:
    if not iso:
        return "—"
    t = datetime.fromisoformat(iso)
    return f"{t.strftime('%Y-%m-%d %H:%M UTC')} ({t.astimezone(MX_TZ).strftime('%H:%M')} Mexico City)"


def caption(meta: dict, keys: list[str], transform: str) -> None:
    """Units / frequency / source / latest observation under every chart."""
    lines = []
    for k in keys:
        s = meta.get("series", {}).get(k)
        if not s:
            continue
        flag = "" if s.get("status") == "ok" else " ⚠️ last refresh failed — showing previous data"
        lines.append(
            f"**{s['name']}** · Units: {s['units']} · Frequency: {s['frequency']} · "
            f"Source: [{s['source']}]({s['url']}) (series `{s['source_id']}`) · "
            f"**Latest observation: {s.get('latest_date', '—')}**{flag}"
        )
    lines.append(f"*Transformation:* {transform}")
    st.caption("  \n".join(lines))


def window(df: pd.DataFrame, start) -> pd.DataFrame:
    return df[df["date"] >= pd.Timestamp(start)]


def base_layout(fig, height=380, yaxis_title=""):
    fig.update_layout(
        height=height, margin=dict(l=10, r=10, t=30, b=10), hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        yaxis_title=yaxis_title, template="plotly_white",
    )
    return fig


# ---------------------------------------------------------------------------
# Header & refresh status
# ---------------------------------------------------------------------------
meta = load_meta()
st.title("🇲🇽 Mexico Macro Monitor")
st.markdown(
    "**Question:** *Is the peso's strength backed by fundamentals, and how much room does "
    "Banxico have to keep cutting rates relative to the Fed?*"
)

if not meta:
    st.warning("No data yet. Run the **Refresh Mexico data** workflow in GitHub Actions once to populate the dashboard.")
    st.stop()

c1, c2, c3 = st.columns(3)
c1.info(f"**Last successful refresh (all series)**  \n{fmt_time(meta.get('last_successful_refresh_utc'))}")
c2.info(f"**Last refresh attempt**  \n{fmt_time(meta.get('last_refresh_utc'))}")
c3.info(f"**Last run result**  \n{meta.get('refresh_summary', '—')}")
st.caption(
    "Refresh times record when the pipeline last pulled data from the sources (GitHub Actions, daily). "
    "They are separate from each chart's **latest observation date**, which is the last period the "
    "source has published. A refresh can succeed without new values if no new data were released."
)

# ---------------------------------------------------------------------------
# Sidebar controls
# ---------------------------------------------------------------------------
st.sidebar.header("Settings")
start = st.sidebar.date_input(
    "Chart start date", value=pd.Timestamp("2018-01-01"),
    min_value=pd.Timestamp(meta.get("sample_start", "2010-01-01")), max_value=pd.Timestamp.today(),
)
st.sidebar.caption("Full sample stored: since January 2010. The 2018 default keeps the pre-COVID baseline, "
                   "the 2020 shock, the 2022–23 tightening cycle and the current easing cycle in view.")

# Load data
fx = load_series("fx_fix")
inpc = load_series("inpc_index")
infl_pub = load_series("inflation_official")
bx = load_series("banxico_rate")
fed_u, fed_l = load_series("fed_upper"), load_series("fed_lower")
igae = load_series("igae")
rem = load_series("remittances")
res = load_series("reserves")

# --- Transformations --------------------------------------------------------
# Headline inflation: y/y % change of the INPC index; falls back to the published rate.
if len(inpc) > 12:
    infl = inpc.set_index("date")["value"].pct_change(12, fill_method=None).mul(100).dropna().reset_index()
else:
    infl = infl_pub.copy()
# IGAE: y/y % change of the seasonally adjusted index.
igae_yoy = igae.set_index("date")["value"].pct_change(12, fill_method=None).mul(100).dropna().reset_index()
# Remittances: 12-month rolling sum in USD billions.
rem_12m = rem.set_index("date")["value"].rolling(12).sum().div(1000).dropna().reset_index()
# Reserves: USD millions -> billions.
res_bn = res.assign(value=res["value"] / 1000)
# Fed: target range midpoint; align daily with Banxico target.
fed = pd.merge(fed_u, fed_l, on="date", suffixes=("_upper", "_lower"))
fed["mid"] = (fed["value_upper"] + fed["value_lower"]) / 2
rates = pd.merge_asof(bx.sort_values("date"), fed.sort_values("date"), on="date").dropna()
rates["spread"] = rates["value"] - rates["mid"]

# ---------------------------------------------------------------------------
# Snapshot KPIs
# ---------------------------------------------------------------------------
st.subheader("Snapshot")
k = st.columns(6)
def last(df, col="value"):
    return df[col].iloc[-1] if len(df) else float("nan")
def delta(df, periods, col="value"):
    return df[col].iloc[-1] - df[col].iloc[-1 - periods] if len(df) > periods else None

k[0].metric("FIX (MXN/USD)", f"{last(fx):.4f}", f"{delta(fx, 21):+.4f} vs ~1m ago" if delta(fx, 21) is not None else None, delta_color="inverse")
k[1].metric("Headline inflation", f"{last(infl):.2f}%", f"{delta(infl, 1):+.2f} pp m/m" if delta(infl, 1) is not None else None, delta_color="inverse")
k[2].metric("Banxico target rate", f"{last(bx):.2f}%")
k[3].metric("Fed funds (mid)", f"{last(rates, 'mid'):.3f}%" if len(rates) else "—")
k[4].metric("Banxico − Fed spread", f"{last(rates, 'spread'):.2f} pp" if len(rates) else "—")
k[5].metric("Real policy rate", f"{last(bx) - last(infl):.2f}%", help="Banxico target minus latest annual headline inflation")

# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------
tab1, tab2, tab3 = st.tabs(["📈 Markets & policy", "🏭 Activity & external", "✅ Data checks & refresh log"])

with tab1:
    # 1. Exchange rate
    st.markdown("#### 1. Peso–dollar exchange rate (FIX)")
    d = window(fx, start)
    fig = go.Figure(go.Scatter(x=d["date"], y=d["value"], name="FIX", line=dict(color=GREEN, width=1.6)))
    st.plotly_chart(base_layout(fig, yaxis_title="MXN per USD"), width="stretch")
    caption(meta, ["fx_fix"],
            "None (level). **Quotation convention: MXN per 1 USD — a higher number means a weaker peso**, "
            "a fall means the peso appreciated. FIX is set by Banxico each business day from wholesale market quotes.")

    # 2. Inflation
    st.markdown("#### 2. Headline inflation vs. Banxico's target")
    d = window(infl, start)
    fig = go.Figure()
    fig.add_hrect(y0=2, y1=4, fillcolor=GREEN, opacity=0.08, line_width=0, annotation_text="Target 3% ± 1 pp", annotation_position="top left")
    fig.add_hline(y=3, line_dash="dot", line_color=GREEN)
    fig.add_trace(go.Scatter(x=d["date"], y=d["value"], name="Headline inflation (y/y)", line=dict(color=RED, width=2)))
    st.plotly_chart(base_layout(fig, yaxis_title="% year-over-year"), width="stretch")
    caption(meta, ["inpc_index"],
            "Annual inflation = 100 × (INPC(t) / INPC(t−12) − 1), computed from the index. "
            "It is cross-checked against INEGI's published annual rate (series SP30578) in the Data checks tab.")

    # 3. Policy rates
    st.markdown("#### 3. Policy rates: Banxico vs. Federal Reserve")
    d = window(rates, start)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32], vertical_spacing=0.06)
    fig.add_trace(go.Scatter(x=d["date"], y=d["value_upper"], line=dict(width=0), showlegend=False, hoverinfo="skip"), 1, 1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["value_lower"], fill="tonexty", fillcolor="rgba(31,78,121,0.18)",
                             line=dict(width=0), name="Fed funds target range"), 1, 1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["mid"], name="Fed range midpoint", line=dict(color=BLUE, width=1.5, dash="dot")), 1, 1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["value"], name="Banxico target rate", line=dict(color=GREEN, width=2.2, shape="hv")), 1, 1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["spread"], name="Spread (Banxico − Fed mid)", fill="tozeroy",
                             line=dict(color=GOLD, width=1.5)), 2, 1)
    fig.update_yaxes(title_text="% per year", row=1, col=1)
    fig.update_yaxes(title_text="pp", row=2, col=1)
    st.plotly_chart(base_layout(fig, height=520), width="stretch")
    caption(meta, ["banxico_rate", "fed_upper", "fed_lower"],
            "Fed midpoint = (upper + lower limit) / 2. Spread = Banxico target − Fed midpoint, in percentage points, "
            "matched on each Banxico date to the latest Fed observation. A wide spread supports the peso through the carry trade.")

with tab2:
    # 4. IGAE
    st.markdown("#### 4. Economic activity (IGAE)")
    view = st.radio("Show", ["Index level", "Annual % change"], horizontal=True, key="igae_view")
    d = window(igae if view == "Index level" else igae_yoy, start)
    fig = go.Figure(go.Scatter(x=d["date"], y=d["value"], name="IGAE", line=dict(color=BLUE, width=2)))
    if view == "Annual % change":
        fig.add_hline(y=0, line_color=GREY)
    st.plotly_chart(base_layout(fig, yaxis_title="Index 2018=100" if view == "Index level" else "% year-over-year"), width="stretch")
    caption(meta, ["igae"],
            "Level: INEGI's seasonally adjusted index (2018 = 100), no rebasing. Annual % change = 100 × (IGAE(t) / IGAE(t−12) − 1), "
            "computed on the seasonally adjusted series. The IGAE is a monthly proxy for GDP.")

    # 5. Remittances
    st.markdown("#### 5. Remittance income")
    d1, d2 = window(rem, start), window(rem_12m, start)
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Bar(x=d1["date"], y=d1["value"], name="Monthly (USD millions)", marker_color="rgba(11,110,79,0.45)"), secondary_y=False)
    fig.add_trace(go.Scatter(x=d2["date"], y=d2["value"], name="12-month rolling sum (USD billions)", line=dict(color=GREEN, width=2.4)), secondary_y=True)
    fig.update_yaxes(title_text="USD millions (monthly)", secondary_y=False)
    fig.update_yaxes(title_text="USD billions (12-month sum)", secondary_y=True)
    st.plotly_chart(base_layout(fig), width="stretch")
    caption(meta, ["remittances"],
            "Bars: monthly flows as published (not seasonally adjusted). Line: 12-month rolling sum ÷ 1,000, "
            "which removes seasonality and shows the annual trend. Separate axes.")

    # 6. Reserves
    st.markdown("#### 6. International reserves")
    d = window(res_bn, start)
    fig = go.Figure(go.Scatter(x=d["date"], y=d["value"], name="Reserves", line=dict(color=GOLD, width=2), fill="tozeroy", fillcolor="rgba(176,141,46,0.10)"))
    fig.update_yaxes(rangemode="normal")
    st.plotly_chart(base_layout(fig, yaxis_title="USD billions"), width="stretch")
    caption(meta, ["reserves"], "Converted from USD millions to USD billions (÷ 1,000). Weekly balance as of each Friday.")

with tab3:
    st.markdown("#### Series status and latest observations")
    rows = []
    for key, s in meta.get("series", {}).items():
        rows.append({
            "Series": s["name"], "Source": s["source"], "ID": s["source_id"], "Units": s["units"],
            "Frequency": s["frequency"], "Latest observation": s.get("latest_date"),
            "Latest value": s.get("latest_value"), "Status": s.get("status"),
            "Last successful pull (UTC)": s.get("last_success_utc"),
        })
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    st.markdown("#### Internal consistency check: computed vs. published inflation")
    if len(infl) and len(infl_pub):
        chk = pd.merge(infl, infl_pub, on="date", suffixes=("_computed", "_published")).tail(6)
        chk["difference (pp)"] = (chk["value_computed"] - chk["value_published"]).round(3)
        chk["date"] = chk["date"].dt.strftime("%Y-%m")
        st.dataframe(chk.rename(columns={"value_computed": "Computed from INPC (%)", "value_published": "INEGI published (%)"}),
                     width="stretch", hide_index=True)
        st.caption("Differences of about ±0.01 pp are rounding; INEGI publishes the index to a limited number of decimals.")

    st.markdown("#### Refresh log (most recent runs)")
    if LOG_PATH.exists():
        log = pd.read_csv(LOG_PATH)
        st.dataframe(log.tail(60).iloc[::-1], width="stretch", hide_index=True)
        st.download_button("Download full refresh log (CSV)", LOG_PATH.read_bytes(), "refresh_log.csv", "text/csv")
    else:
        st.info("No refresh log yet.")

    st.markdown("#### Download data")
    combo = []
    for key in meta.get("series", {}):
        df = load_series(key)
        if len(df):
            combo.append(df.assign(series=key))
    if combo:
        all_df = pd.concat(combo)[["series", "date", "value"]]
        st.download_button("Download all series (CSV, long format)", all_df.to_csv(index=False).encode(), "mexico_macro_data.csv", "text/csv")

st.divider()
st.caption("Built for Kellogg International Finance. Data: Banco de México (SIE), INEGI (BIE), Federal Reserve Board via FRED. "
           "Pipeline: GitHub Actions runs fetch_data.py daily and commits the results; Streamlit Community Cloud redeploys on each commit.")
