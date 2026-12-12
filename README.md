# Compute dashboard

Tracks global AI compute demand and pricing: GPU rental prices, cloud list and spot prices,
supplier revenue, hyperscaler capex and power. Free, redistributable sources only.

Plan: https://claude.ai/artifact/TEGfvuSfz1y1vB25FYuVD4

## Collectors

| Collector | Source | Auth | Output |
| --- | --- | --- | --- |
| `collectors/azure.py` | [Azure Retail Prices API](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices) | none | `data/tidy/cloud_prices.csv` |
| `collectors/nebius.py` | [Nebius spot price API](https://docs.nebius.com/signup-billing/spot-prices) | none | `data/tidy/cloud_prices.csv`, `data/tidy/nebius_spot_hourly.csv` (hourly, rolling 30-day backfill), `data/tidy/nebius_spot_15min.csv` (15-minute, last 7 days, appended so it grows) |

Coming next: AWS on-demand and spot, Google Cloud, Vast.ai, OpenRouter, SEC EDGAR, TSMC.
Keys for the keyed sources: see [docs/API_KEYS.md](docs/API_KEYS.md).

Each collector keeps the untouched API response in `data/raw/<source>/<date>.json.gz`, so a parser
fix can be replayed over history, and writes normalised rows to `data/tidy/`.

### `cloud_prices.csv`

| Column | Meaning |
| --- | --- |
| `date` | Snapshot date (UTC) |
| `source` | `azure`, `nebius`, later `aws`, `gcp` |
| `region` | Cloud region |
| `sku` | Instance or VM size |
| `gpu_model` | H100, H200, A100, MI300X, B200, GB200, GB300 |
| `gpus` | GPUs per instance |
| `tier` | `on_demand`, `spot`, `low_priority`, `reserved_1y`, `reserved_3y`, `reserved_5y` |
| `usd_per_vm_hour` | Linux list price; reservations spread evenly over the term |
| `usd_per_gpu_hour` | `usd_per_vm_hour / gpus` |

## Dashboard

`site/index.html` is a static page that draws everything from `site/data.json`, which
`analysis/build_site.py` rebuilds after each daily run. The workflow then publishes `site/` to
GitHub Pages: https://pyzron02.github.io/compute-dashboard/ (enable once under
Settings → Pages → Source: GitHub Actions). Chart.js 4.4.1 is vendored in `site/vendor/` (MIT).

Hand-maintained inputs, each row with its source URL:
`data/manual/list_prices.csv` (Nebius on-demand), `data/manual/gpu_specs.csv` (dense BF16
throughput from Epoch AI), `data/manual/events.csv` (chart annotations).

The page also shows how often each GPU's spot price sits at its on-demand cap (within 3%),
and the hour-of-day and weekday shape of spot prices with the daily and weekly trend divided out.

Under each chart is a reading built by `analysis/interpret.py` on every rebuild. It has a fixed
"how to read this chart" note, a "now" sentence computed from the latest data, what that means for
the neocloud thesis, and a tone (supports, against, mixed, or no reading yet). The rules use the
same thresholds as the thesis watch: spot at 60% or more of on-demand is tight, under 50% for seven
days fires the B300 trigger, and new deals at or above $25M per MW count as pricing power. The
readings are rule-based summaries, not advice; check them against the linked sources.

## Weekly digest

`analysis/digest.py` writes `reports/weekly/<date>.md`: the week's biggest moves, Azure list
changes, patterns, logged events (as context, not causes), data health and sources. The workflow
runs it on Mondays at 06:45 UTC and posts it as a GitHub issue labelled `digest`
(run by hand with the `digest` box ticked in Actions).

Preview locally: `python -m analysis.build_site && python -m http.server -d site`.

## Running

```
python -m unittest -v          # no dependencies beyond the standard library
python -m collectors.azure     # writes today's snapshot under data/
```

GitHub Actions runs every collector daily at 06:15 UTC and commits the new data
(`.github/workflows/collect.yml`). Trigger a run by hand from the Actions tab.

## Thesis watch

`analysis/thesis.py` tracks the signals that would change the view on Nebius and the neocloud trade.
The B300 trigger (Nebius spot below 50% of on-demand for 7 days running) is computed daily. The
others are checked by hand and logged in `data/manual/thesis_triggers.csv`, one row per trigger with
`status` (`ok`, `watch`, `fired`, `pending`), the date checked, the evidence and a source link. The
dashboard shows them at the top, the weekly digest opens with them, and the daily run opens a
`thesis-alert` issue when any trigger is `fired` and no alert issue is already open.

## Facts, speculation and perception views

`collectors/markets.py` collects the market context; `analysis/markets.py` turns it into the
dashboard's Facts, Speculation and Perception sections. Free sources only:

| Chart | Source | How |
| --- | --- | --- |
| Hyperscaler capex; CoreWeave, Applied Digital and IREN funding stack | SEC EDGAR XBRL company facts | Automatic, daily |
| Nebius funding stack | Nebius results (6-K, no quarterly XBRL) | `data/manual/funding_manual.csv` |
| TSMC monthly revenue | TSMC monthly revenue 6-Ks on EDGAR, 2026 history from TSMC IR | Automatic + `data/manual/tsmc_revenue_seed.csv` |
| High-yield credit spread | FRED, ICE BofA US HY OAS | Automatic, daily |
| Short share of volume | FINRA Reg SHO daily files | Automatic, daily |
| News attention | GDELT DOC 2.0 API | Automatic, daily |
| Share prices (shown only as an index) | Yahoo Finance public chart endpoint | Automatic, daily |
| $/MW deals, capacity, site events, guidance scorecard and revisions, rumours, analyst targets, implied moves, narrative scores | Hand-entered with a source link per row | `data/manual/*.csv` |

Not built, because no free source allows it: GPU forward prices (exchange data is licensed),
Google Trends (no public API; terms bar scraping) and Stocktwits sentiment (terms bar republishing).

`python -m collectors.markets --dry-run` fetches and parses every source without writing; the
pull-request workflow runs it so a broken source shows up before merge.

## Trade signals

`collectors/signals.py` and `analysis/signals.py` add six daily reads on the neocloud trade. They show in
the dashboard's Trade signals section and in `reports/signals.md`, which the daily market update reads.

| Signal | What is collected | Source | Key |
| --- | --- | --- | --- |
| Credit stress | High-yield, single-B and CCC spreads; CoreWeave bond quotes | FRED; news quoting TRACE/Tradeweb (`data/manual/credit_quotes.csv`) | none |
| Positioning | Short interest (twice monthly), short share of volume, 20-day realised volatility, NBIS/CRWV/IREN against NVDA | FINRA; Yahoo closes | none |
| Second-source rental prices | Vast.ai and RunPod H100/H200/B200/B300 prices beside Nebius spot | Vast.ai, RunPod APIs | `VAST_API_KEY`, `RUNPOD_API_KEY` |
| Demand | OpenRouter daily tokens (CC BY 4.0); capex sentences from the latest hyperscaler 10-Q/10-K | OpenRouter; SEC EDGAR | `OPENROUTER_API_KEY`; none |
| Supply chain | TSMC monthly revenue (2025 seed added for year-on-year), Micron revenue and gross margin, Micron/SK hynix/Samsung shares, HBM forecasts | SEC EDGAR; Yahoo; `data/manual/hbm_prices.csv` | none |
| Offtake deal flow | 8-K items 1.01 (new) and 1.02 (terminated) for CRWV, IREN, APLD, WULF, CIFR, GLXY; Nebius 6-Ks; plus `deals.csv` and `site_events.csv` | SEC EDGAR | none |

Keyed sources skip quietly until their secret exists. No free source exists for CoreWeave CDS, automated
TRACE bond prices, options implied volatility (free chains bar republishing) or HBM contract prices; the
stand-ins above are used instead.
