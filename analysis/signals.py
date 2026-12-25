"""Trade signals: the daily read on credit, positioning, second-source rental prices, token demand,
the memory and foundry supply chain, and offtake deal flow.

Builds the dashboard's "Trade signals" block and reports/signals.md, a one-page summary the
daily market update reads. Every row names its source. A signal whose source is missing or
waiting for a key says so instead of guessing.
Usage: python -m analysis.signals [--data-dir data] [--out reports/signals.md]
"""

import argparse
import datetime as dt
import math
import statistics as st
from collections import defaultdict
from pathlib import Path

from analysis.markets import tsmc
from analysis.report import read_csv
from collectors.signals import SELF_NAMES, is_capex_outlook

SPREAD_NAMES = {"BAMLH0A0HYM2": "US high yield", "BAMLH0A2HYB": "Single-B", "BAMLH0A3HYC": "CCC and lower"}
NEOCLOUDS = ["NBIS", "CRWV", "IREN"]
MEMORY_NAMES = {"MU": "Micron", "000660.KS": "SK hynix", "005930.KS": "Samsung Electronics"}
SPREAD_WATCH_BP = 50     # a month's widening that counts as stress building
SECOND_SOURCE_GPUS = ["B300", "B200", "H200", "H100"]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _days_before(series, days):
    """Value on the last date at least `days` before the series' last date."""
    if not series:
        return None
    cutoff = (dt.date.fromisoformat(series[-1][0]) - dt.timedelta(days=days)).isoformat()
    earlier = [v for d, v in series if d <= cutoff]
    return earlier[-1] if earlier else None


def by_key(rows, key, value, date="date"):
    out = defaultdict(list)
    for r in sorted(rows, key=lambda r: r[date]):
        v = _f(r[value])
        if v is not None:
            out[r[key]].append((r[date], v))
    return out


# --- 1. Credit -------------------------------------------------------------------------------

STALE_DAYS = 5   # spreads publish every business day; older than this means collection has stopped


def credit(spread_rows, quotes, today=None):
    series = by_key(spread_rows, "series", "pct")
    spreads = []
    for sid, name in SPREAD_NAMES.items():
        s = series.get(sid, [])
        if not s:
            continue
        last = s[-1][1]
        w, m = _days_before(s, 7), _days_before(s, 30)
        spreads.append({"series": sid, "name": name, "date": s[-1][0], "pct": last,
                        "chg_1w_bp": None if w is None else round((last - w) * 100),
                        "chg_1m_bp": None if m is None else round((last - m) * 100),
                        "points": [[d, v] for d, v in s]})
    latest = {}
    for q in sorted(quotes, key=lambda q: q["date"]):
        latest[(q["issuer"], q["instrument"])] = q
    bonds = [{**q, "price": _f(q["price"]), "yield_pct": _f(q["yield_pct"]), "spread_bp": _f(q["spread_bp"])}
             for q in sorted(latest.values(), key=lambda q: q["instrument"])]
    # Judge on the riskiest bucket collected so far: CCC, then single-B, then the whole index.
    worst = next((x for sid in ("BAMLH0A3HYC", "BAMLH0A2HYB", "BAMLH0A0HYM2") for x in spreads if x["series"] == sid), None)
    status, stale_since = "pending", None
    if worst:
        status = "watch" if (worst["chg_1m_bp"] or 0) >= SPREAD_WATCH_BP else "ok"
        age = ((today or dt.date.today()) - dt.date.fromisoformat(worst["date"])).days
        if age > STALE_DAYS:
            # A frozen series would keep showing its last reading as if current.
            status, stale_since = "stale", worst["date"]
    return {"status": status, "stale_since": stale_since, "spreads": spreads, "bonds": bonds,
            "quote_history": [{**q, "price": _f(q["price"]), "yield_pct": _f(q["yield_pct"])} for q in quotes]}


# --- 2. Positioning: short interest, volatility, relative performance -------------------------

def realised_vol(closes, window=20):
    """Annualised standard deviation of daily log returns over the last `window` sessions."""
    if len(closes) < window + 1:
        return None
    c = [v for _, v in closes[-(window + 1):]]
    rets = [math.log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]
    return round(st.stdev(rets) * math.sqrt(252), 4) if len(rets) > 2 else None


def vol_series(closes, window=20):
    out = []
    for i in range(window, len(closes)):
        v = realised_vol(closes[: i + 1], window)
        if v is not None:
            out.append([closes[i][0], v])
    return out


def ret(closes, days):
    base = _days_before(closes, days)
    return None if not base or not closes else closes[-1][1] / base - 1


def positioning(prices, short_interest, short_volume, days=180):
    closes = by_key(prices, "symbol", "close")
    nvda = closes.get("NVDA", [])
    nv = dict(nvda)
    rows, rel_series, vols = [], [], []
    start = (dt.date.fromisoformat(nvda[-1][0]) - dt.timedelta(days=days)).isoformat() if nvda else None
    si = defaultdict(list)
    for r in sorted(short_interest, key=lambda r: r["settlement_date"]):
        si[r["symbol"]].append(r)
    sv = defaultdict(list)
    for r in sorted(short_volume, key=lambda r: r["date"]):
        sv[r["symbol"]].append(r)
    for s in NEOCLOUDS + ["NVDA"]:
        c = closes.get(s, [])
        last_si = si[s][-1] if si[s] else None
        recent = sv[s][-5:]
        tot = sum(float(r["total_volume"]) for r in recent)
        row = {"symbol": s, "close": c[-1][1] if c else None, "date": c[-1][0] if c else None,
               "vol_20d": realised_vol(c),
               "vol_20d_1m_ago": realised_vol([p for p in c if p[0] <= (_shift(c[-1][0], -30) if c else "")]),
               "short_volume_share_5d": round(sum(float(r["short_volume"]) for r in recent) / tot, 4) if tot else None,
               "short_interest": None}
        if last_si:
            row["short_interest"] = {"settlement_date": last_si["settlement_date"],
                                     "shares": int(float(last_si["short_position"])),
                                     "change_pct": _f(last_si["change_pct"]),
                                     "days_to_cover": _f(last_si["days_to_cover"])}
        if s != "NVDA":
            for label, d in (("1w", 7), ("1m", 30), ("3m", 91)):
                a, b = ret(c, d), ret(nvda, d)
                row[f"vs_nvda_{label}"] = None if a is None or b is None else round(a - b, 4)
            if start:
                pts = [(d, v / nv[d]) for d, v in c if d >= start and d in nv]
                if pts:
                    base = pts[0][1]
                    rel_series.append({"name": f"{s} ÷ NVDA", "points": [[d, round(v / base * 100, 2)] for d, v in pts]})
        if c:
            vols.append({"name": s, "points": [p for p in vol_series(c) if not start or p[0] >= start]})
        rows.append(row)
    flags = [r for r in rows if r["symbol"] != "NVDA" and (r.get("vs_nvda_1m") or 0) < -0.15]
    return {"status": "watch" if flags else ("ok" if rows and nvda else "pending"),
            "rows": rows, "relative": rel_series, "vol": vols}


def _shift(d, days):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=days)).isoformat()


# --- 3. Second-source rental prices -----------------------------------------------------------

def nebius_daily(hourly):
    """Latest full day's median Nebius spot per GPU."""
    by = defaultdict(lambda: defaultdict(list))
    for r in hourly:
        by[r["gpu_model"]][r["timestamp"][:10]].append(float(r["usd_per_gpu_hour"]))
    out = {}
    for g, days in by.items():
        d = sorted(days)[-1]
        out[g] = {"date": d, "usd": round(st.median(days[d]), 4)}
    return out


def second_source(market_rows, hourly, list_prices):
    neb = nebius_daily(hourly)
    od = {r["gpu_model"]: float(r["usd_per_gpu_hour"]) for r in list_prices
          if r["source"] == "nebius" and r["tier"] == "on_demand"}
    latest = {}
    for r in sorted(market_rows, key=lambda r: r["date"]):
        latest[(r["source"], r["gpu_model"], r["tier"])] = r
    rows = []
    for g in SECOND_SOURCE_GPUS:
        row = {"gpu": g, "nebius_spot": neb.get(g, {}).get("usd"), "nebius_date": neb.get(g, {}).get("date"),
               "nebius_on_demand": od.get(g)}
        for src in ("vastai", "runpod"):
            for tier in ("on_demand", "spot"):
                r = latest.get((src, g, tier))
                row[f"{src}_{tier}"] = None if not r else {"usd": float(r["usd_per_gpu_hour"]), "low": _f(r["low"]),
                                                          "offers": int(float(r["offers"] or 0)), "date": r["date"]}
        rows.append(row)
    history = defaultdict(list)
    for r in sorted(market_rows, key=lambda r: r["date"]):
        if r["tier"] == "on_demand" and r["gpu_model"] in SECOND_SOURCE_GPUS:
            history[f"{r['source']} {r['gpu_model']}"].append([r["date"], float(r["usd_per_gpu_hour"])])
    have = {r["source"] for r in market_rows}
    waiting = [k for s, k in (("vastai", "VAST_API_KEY"), ("runpod", "RUNPOD_API_KEY")) if s not in have]
    return {"status": "pending" if not have else "ok", "rows": rows, "waiting_for": waiting,
            "history": [{"name": k, "points": v} for k, v in sorted(history.items())]}


# --- 4. Demand: OpenRouter tokens, hyperscaler capex commentary -------------------------------

def tokens(rows):
    by_day = defaultdict(float)
    models = defaultdict(lambda: defaultdict(float))
    as_of = ""
    for r in rows:
        by_day[r["date"]] += float(r["tokens"])
        models[r["date"]][r["model"]] += float(r["tokens"])
        as_of = max(as_of, r.get("as_of") or "")
    days = sorted(by_day)
    if not days:
        return {"status": "pending", "daily": [], "top": [], "as_of": None}
    daily = [[d, round(by_day[d] / 1e9, 2)] for d in days]   # billions of tokens
    last7 = [v for _, v in daily[-7:]]
    prev7 = [v for _, v in daily[-14:-7]]
    chg = (sum(last7) / sum(prev7) - 1) if len(prev7) == 7 and sum(prev7) else None
    last = days[-1]
    top = sorted(((m, v) for m, v in models[last].items() if m != "other"), key=lambda kv: -kv[1])[:5]
    return {"status": "watch" if chg is not None and chg < -0.1 else "ok", "daily": daily, "as_of": as_of,
            "avg_7d_billion": round(sum(last7) / len(last7), 1), "chg_wow": None if chg is None else round(chg, 4),
            "top": [{"model": m, "share": round(v / by_day[last], 4)} for m, v in top], "date": last}


def capex_commentary(rows, sec):
    latest = {}
    # Re-check stored sentences so a tighter filter also cleans what earlier runs saved.
    for r in sorted((r for r in rows if is_capex_outlook(r["sentence"])), key=lambda r: r["filed"]):
        latest.setdefault(r["ticker"], {})
        if latest[r["ticker"]].get("filed") != r["filed"]:
            latest[r["ticker"]] = {"filed": r["filed"], "form": r["form"], "period": r["period"], "url": r["url"], "sentences": []}
        latest[r["ticker"]]["sentences"].append(r["sentence"])
    q = defaultdict(dict)
    for r in sec:
        if r["metric"] == "capex":
            q[r["ticker"]][r["period_end"]] = float(r["usd"]) / 1e9
    out = []
    for t in ("MSFT", "GOOGL", "AMZN", "META", "ORCL"):
        periods = sorted(q.get(t, {}))
        last = periods[-1] if periods else None
        yago = next((p for p in periods if last and 350 <= (dt.date.fromisoformat(last) - dt.date.fromisoformat(p)).days <= 380), None)
        out.append({"ticker": t, "latest_quarter": last, "capex_b": round(q[t][last], 2) if last else None,
                    "yoy": round(q[t][last] / q[t][yago] - 1, 4) if yago and q[t][yago] else None,
                    **latest.get(t, {"sentences": []})})
    return out


# --- 5. Supply chain: TSMC, memory --------------------------------------------------------------

def supply(tsmc_rows, tsmc_seed, sec, prices, hbm):
    t = tsmc(tsmc_rows, tsmc_seed)
    by = {r["month"]: r for r in t}
    last = t[-1] if t else None
    tsmc_out = None
    if last:
        y, m = map(int, last["month"].split("-"))
        prev = by.get(f"{y - 1 if m == 1 else y}-{12 if m == 1 else m - 1:02d}")
        yago = by.get(f"{y - 1}-{m:02d}")
        tsmc_out = {"month": last["month"], "ntd_billion": last["ntd_billion"], "avg3": last["avg3"], "url": last["url"],
                    "mom": round(last["ntd_billion"] / prev["ntd_billion"] - 1, 4) if prev else None,
                    "yoy": round(last["ntd_billion"] / yago["ntd_billion"] - 1, 4) if yago else None}
    mu = defaultdict(dict)
    for r in sec:
        if r["ticker"] == "MU" and r["metric"] in ("revenue", "gross_profit"):
            mu[r["period_end"]][r["metric"]] = float(r["usd"]) / 1e9
    micron = [{"period_end": p, "revenue_b": round(v["revenue"], 2),
               "gross_margin": round(v["gross_profit"] / v["revenue"], 4) if v.get("gross_profit") and v["revenue"] else None}
              for p, v in sorted(mu.items()) if v.get("revenue")]
    closes = by_key(prices, "symbol", "close")
    stocks = [{"symbol": s, "name": n, "close": closes[s][-1][1], "date": closes[s][-1][0],
               "chg_1m": None if ret(closes[s], 30) is None else round(ret(closes[s], 30), 4)}
              for s, n in MEMORY_NAMES.items() if closes.get(s)]
    return {"status": "ok" if tsmc_out else "pending", "tsmc": tsmc_out, "micron": micron[-8:],
            "memory_stocks": stocks, "hbm": sorted(hbm, key=lambda r: r["date"], reverse=True)}


# --- 6. Offtake deal flow ------------------------------------------------------------------------

def deal_flow(filings, deals, sites, days=120, today=None):
    today = today or dt.date.today()
    since = (today - dt.timedelta(days=days)).isoformat()
    own = lambda f: "; ".join(n for n in f["counterparties"].split("; ") if n and n != SELF_NAMES.get(f["ticker"]))
    feed = [{"date": f["filed"], "company": f["ticker"], "kind": f["kind"], "counterparties": own(f),
             "detail": f["snippet"], "source": f"SEC {f['form']}" + (f" item {f['items']}" if f["items"] else ""), "url": f["url"]}
            for f in filings if f["filed"] >= since]
    feed += [{"date": d["date"], "company": d["neocloud"], "kind": "new agreement", "counterparties": d["counterparty"],
              "detail": f"${d['usd_m_per_mw_year']}M per MW-year. {d['note']}", "source": "Hand-logged", "url": d["url"]}
             for d in deals if d["date"] >= since]
    feed += [{"date": s["date"], "company": s["company"], "kind": s["status"], "counterparties": "",
              "detail": f"{s['site']}: {s['detail']}", "source": "Hand-logged", "url": s["url"]}
             for s in sites if s["date"] >= since and s["status"] in ("cancelled", "delayed", "at risk")]
    feed.sort(key=lambda r: r["date"], reverse=True)
    recent = [r for r in feed if r["date"] >= (today - dt.timedelta(days=30)).isoformat()]
    bad = [r for r in recent if r["kind"] in ("terminated", "cancelled")]
    good = [r for r in recent if r["kind"] == "new agreement"]
    return {"status": "watch" if len(bad) > len(good) else ("ok" if feed else "pending"),
            "feed": feed, "new_30d": len(good), "lost_30d": len(bad)}


# --- Assemble --------------------------------------------------------------------------------------

def build_signals(data_dir):
    t, m = data_dir / "tidy", data_dir / "manual"
    prices = read_csv(t / "stock_prices.csv")
    sec = read_csv(t / "sec_quarterly.csv")
    return {
        "credit": credit(read_csv(t / "credit_spread.csv"), read_csv(m / "credit_quotes.csv")),
        "positioning": positioning(prices, read_csv(t / "short_interest.csv"), read_csv(t / "short_volume.csv")),
        "second_source": second_source(read_csv(t / "marketplace_prices.csv"), read_csv(t / "nebius_spot_hourly.csv"),
                                       read_csv(m / "list_prices.csv")),
        "tokens": tokens(read_csv(t / "openrouter_tokens.csv")),
        "capex": capex_commentary(read_csv(t / "capex_commentary.csv"), sec),
        "supply": supply(read_csv(t / "tsmc_revenue.csv"), read_csv(m / "tsmc_revenue_seed.csv"), sec, prices,
                         read_csv(m / "hbm_prices.csv")),
        "deals": deal_flow(read_csv(t / "deal_filings.csv"), read_csv(m / "deals.csv"), read_csv(m / "site_events.csv")),
        "no_free_source": NO_FREE_SOURCE,
    }


NO_FREE_SOURCE = [
    {"signal": "CoreWeave CDS spreads", "instead": "CCC and single-B spreads from FRED daily, plus CoreWeave bond prices and yields "
     "hand-logged from news that quotes TRACE or Tradeweb (credit_quotes.csv). CDS quotes are sold by data vendors only."},
    {"signal": "CoreWeave bond prices, automated", "instead": "FINRA TRACE shows them on finra.org but its API and bulk files "
     "need a paid entitlement, so quotes are hand-logged with a source link."},
    {"signal": "Options implied volatility", "instead": "20-day realised volatility from daily closes. Free option chains "
     "(Cboe delayed quotes, Yahoo) do not allow republishing on a public page."},
    {"signal": "HBM contract prices", "instead": "Micron revenue and gross margin from SEC filings, memory makers' share prices, "
     "and TrendForce and broker forecasts hand-logged in hbm_prices.csv. TrendForce's price series is paid."},
    {"signal": "Private offtake contracts (e.g. Nscale, Lambda, Fluidstack)", "instead": "Only listed companies file 8-Ks; "
     "private deals are hand-logged in deals.csv when reported."},
]


SIGNAL_SOURCES = [
    {"name": "High-yield spreads: index, single-B, CCC and lower", "origin": "ICE BofA OAS via FRED (BAMLH0A0HYM2, BAMLH0A2HYB, BAMLH0A3HYC)",
     "url": "https://fred.stlouisfed.org/series/BAMLH0A3HYC", "collector": "collectors/markets.py", "cadence": "Daily", "file": "data/tidy/credit_spread.csv"},
    {"name": "CoreWeave bond prices and yields", "origin": "News reports quoting FINRA TRACE or Tradeweb, hand-logged with a link per row",
     "url": "https://github.com/pyzron02/compute-dashboard/blob/main/data/manual/credit_quotes.csv", "collector": "data/manual/credit_quotes.csv",
     "cadence": "Manual", "file": "data/manual/credit_quotes.csv"},
    {"name": "Short interest (twice monthly) for NBIS, CRWV, IREN, APLD, NVDA", "origin": "FINRA consolidated short interest API",
     "url": "https://www.finra.org/finra-data/browse-catalog/equity-short-interest", "collector": "collectors/signals.py",
     "cadence": "Daily check; FINRA publishes twice a month", "file": "data/tidy/short_interest.csv"},
    {"name": "Realised volatility and performance against NVDA", "origin": "Computed from Yahoo Finance daily closes",
     "url": "https://finance.yahoo.com/", "collector": "analysis/signals.py", "cadence": "Daily", "file": "data/tidy/stock_prices.csv"},
    {"name": "Vast.ai marketplace GPU prices (median of verified, rentable offers)", "origin": "Vast.ai search API (free key)",
     "url": "https://docs.vast.ai/api-reference/search/search-offers", "collector": "collectors/signals.py", "cadence": "Daily",
     "file": "data/tidy/marketplace_prices.csv"},
    {"name": "RunPod GPU list prices (secure, community, spot)", "origin": "RunPod GraphQL API (free key)",
     "url": "https://docs.runpod.io/sdks/graphql/manage-pods", "collector": "collectors/signals.py", "cadence": "Daily",
     "file": "data/tidy/marketplace_prices.csv"},
    {"name": "OpenRouter daily tokens, top 50 models", "origin": "Source: OpenRouter (openrouter.ai/rankings). Licensed under CC BY 4.0",
     "url": "https://openrouter.ai/rankings", "collector": "collectors/signals.py", "cadence": "Daily", "file": "data/tidy/openrouter_tokens.csv"},
    {"name": "Hyperscaler capex commentary", "origin": "Forward-looking sentences from each company's latest 10-Q or 10-K on SEC EDGAR",
     "url": "https://www.sec.gov/edgar/search/", "collector": "collectors/signals.py", "cadence": "Daily check; new text when a filing lands",
     "file": "data/tidy/capex_commentary.csv"},
    {"name": "Micron revenue and gross margin; memory makers' share prices", "origin": "SEC EDGAR XBRL; Yahoo Finance daily closes (MU, 000660.KS, 005930.KS)",
     "url": "https://www.sec.gov/search-filings/edgar-application-programming-interfaces", "collector": "collectors/markets.py",
     "cadence": "Daily", "file": "data/tidy/sec_quarterly.csv, data/tidy/stock_prices.csv"},
    {"name": "HBM price forecasts", "origin": "TrendForce and broker forecasts as reported, hand-logged with a link per row",
     "url": "https://github.com/pyzron02/compute-dashboard/blob/main/data/manual/hbm_prices.csv", "collector": "data/manual/hbm_prices.csv",
     "cadence": "Manual", "file": "data/manual/hbm_prices.csv"},
    {"name": "Offtake deal flow: new and terminated material agreements", "origin": "SEC EDGAR 8-K items 1.01 and 1.02 (CRWV, IREN, APLD, WULF, CIFR, GLXY) and Nebius 6-Ks",
     "url": "https://www.sec.gov/edgar/search/", "collector": "collectors/signals.py", "cadence": "Daily", "file": "data/tidy/deal_filings.csv"},
]


# --- Markdown for the daily update --------------------------------------------------------------

def _pct(x, signed=True):
    return "–" if x is None else (f"{x:+.0%}" if signed else f"{x:.0%}")


def _bp(x):
    return "–" if x is None else f"{x:+d}bp"


def _usd(x):
    return "–" if x is None else f"${x:,.2f}"


def markdown(s):
    out = ["# Trade signals", "",
           f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC from `data/`. Status: ok, watch (moving the wrong way) "
           "or pending (no data yet). Sources at the end.", ""]
    c = s["credit"]
    out += [f"## 1. Credit stress: {c['status']}", ""]
    if c.get("stale_since"):
        out += [f"Spread data stopped at {c['stale_since']}; the readings below are not current. FRED needs the free "
                "FRED_API_KEY secret (docs/API_KEYS.md).", ""]
    out += [ "| Spread | Latest | 1 week | 1 month | As of |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {x['name']} | {x['pct']:.2f}% | {_bp(x['chg_1w_bp'])} | {_bp(x['chg_1m_bp'])} | {x['date']} |" for x in c["spreads"]]
    if c["bonds"]:
        out += ["", "CoreWeave bonds, last logged quote:", "", "| Note | Date | Price | Yield | Source |", "| --- | --- | --- | --- | --- |"]
        out += [f"| {b['instrument']} | {b['date']} | {b['price'] or '–'} | {'–' if b['yield_pct'] is None else str(b['yield_pct']) + '%'} | "
                f"[{b['basis']}]({b['url']}) |" for b in c["bonds"]]
    p = s["positioning"]
    out += ["", f"## 2. Positioning: {p['status']}", "",
            "| Stock | Close | vs NVDA 1w | vs NVDA 1m | vs NVDA 3m | 20d realised vol | Short share of volume (5d) | Short interest (days to cover, change) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in p["rows"]:
        si = r["short_interest"]
        si_txt = f"{si['shares'] / 1e6:.1f}M on {si['settlement_date']} ({si['days_to_cover']:.1f}d, {si['change_pct']:+.1f}%)" if si else "–"
        out.append(f"| {r['symbol']} | {_usd(r['close'])} | {_pct(r.get('vs_nvda_1w'))} | {_pct(r.get('vs_nvda_1m'))} | "
                   f"{_pct(r.get('vs_nvda_3m'))} | {_pct(r['vol_20d'], False)} | {_pct(r['short_volume_share_5d'], False)} | {si_txt} |")
    ss = s["second_source"]
    out += ["", f"## 3. Second-source rental prices: {ss['status']}", ""]
    if ss["waiting_for"]:
        out += [f"Waiting for the free key(s) {', '.join(ss['waiting_for'])} (docs/API_KEYS.md).", ""]
    out += ["| GPU | Nebius spot | Nebius on-demand | Vast.ai on-demand | Vast.ai interruptible | RunPod secure | RunPod spot |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    g = lambda v: "–" if not v else _usd(v["usd"])
    out += [f"| {r['gpu']} | {_usd(r['nebius_spot'])} | {_usd(r['nebius_on_demand'])} | {g(r['vastai_on_demand'])} | {g(r['vastai_spot'])} | "
            f"{g(r['runpod_on_demand'])} | {g(r['runpod_spot'])} |" for r in ss["rows"]]
    tk = s["tokens"]
    out += ["", f"## 4. Demand: {tk['status']}", ""]
    if tk["daily"]:
        out += [f"OpenRouter tokens: {tk['avg_7d_billion']}B a day over the last 7 days, {_pct(tk['chg_wow'])} on the week before "
                f"(to {tk['date']}). Top models: " + ", ".join(f"{x['model']} {_pct(x['share'], False)}" for x in tk["top"]) +
                f". Source: OpenRouter (openrouter.ai/rankings), as of {tk['as_of']}. CC BY 4.0.", ""]
    else:
        out += ["OpenRouter tokens: waiting for the free key OPENROUTER_API_KEY.", ""]
    out += ["Hyperscaler capex, latest quarter and what the latest filing says:", ""]
    for r in s["capex"]:
        head = f"- **{r['ticker']}** {r['latest_quarter'] or '–'}: ${r['capex_b'] or '–'}B ({_pct(r['yoy'])} y/y)."
        if r["sentences"]:
            head += f" [{r['form']} filed {r['filed']}]({r['url']}): \"{r['sentences'][0]}\""
        out.append(head)
    sp = s["supply"]
    out += ["", f"## 5. Supply chain: {sp['status']}", ""]
    if sp["tsmc"]:
        t = sp["tsmc"]
        out.append(f"- TSMC revenue {t['month']}: NT${t['ntd_billion']}B ({_pct(t['mom'])} m/m, {_pct(t['yoy'])} y/y), "
                   f"3-month average NT${t['avg3']}B. [Filing]({t['url']})")
    if sp["micron"]:
        mrow = sp["micron"][-1]
        out.append(f"- Micron quarter to {mrow['period_end']}: revenue ${mrow['revenue_b']}B, gross margin {_pct(mrow['gross_margin'], False)}.")
    for x in sp["memory_stocks"]:
        out.append(f"- {x['name']} ({x['symbol']}) {x['close']:,.2f}, {_pct(x['chg_1m'])} over a month.")
    for h in sp["hbm"][:3]:
        out.append(f"- HBM ({h['source']}, {h['date']}): {h['item']} {h['value']} {h['unit']} for {h['period']}. [Link]({h['url']})")
    d = s["deals"]
    out += ["", f"## 6. Offtake deal flow: {d['status']}", "",
            f"Last 30 days: {d['new_30d']} new agreement(s), {d['lost_30d']} terminated or cancelled.", "",
            "| Date | Company | What | Counterparties | Source |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {r['date']} | {r['company']} | {r['kind']} | {r['counterparties'] or '–'} | [{r['source']}]({r['url']}) |" for r in d["feed"][:12]]
    out += ["", "## No free source", ""]
    out += [f"- **{n['signal']}**: {n['instead']}" for n in s["no_free_source"]]
    out += ["", "## Sources", "", "| Series | Origin | Stored in |", "| --- | --- | --- |"]
    out += [f"| {x['name']} | [{x['origin']}]({x['url']}) | `{x['file']}` |" for x in SIGNAL_SOURCES]
    return "\n".join(out) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--out", default="reports/signals.md")
    args = p.parse_args(argv)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(markdown(build_signals(Path(args.data_dir))))
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
