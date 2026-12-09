<p align="center">
  <a href="https://github.com/apoorvsingh090/epf-plotter/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/apoorvsingh090/epf-plotter/ci.yml?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="License: MIT"></a>
  <a href="https://epf-plotter.onrender.com/"><img src="https://img.shields.io/badge/live-Render-46e3b7" alt="Live on Render"></a>
</p>

# EPF Plotter — the max-Sharpe portfolio, minus the spreadsheet

> **Stock picking is an art. The rest is math.**
> Enter tickers or upload CSVs; get the allocation a mean-variance optimizer
> would defend — weights, expected return, volatility, Sharpe, and the frontier.

> **Live demo: https://epf-plotter.onrender.com**
> *(Render free tier; a keep-alive ping to `/healthz` usually keeps it warm — after a long idle gap the first load can take ~a minute while it wakes up.)*

| Doing it by hand | EPF Plotter |
|---|---|
| Copy-pasting prices into a spreadsheet, formulas drifting | yfinance pulls 5y of split/dividend-adjusted closes for you |
| Guessing weights ("25% each feels balanced") | Max-Sharpe tangency portfolio (CLA), Ledoit-Wolf shrinkage covariance |
| One number, no risk context | Return **and** volatility **and** Sharpe, plus the frontier curve |
| CSVs need manual alignment | Uploads merge onto overlapping trading dates automatically |
| Single-asset edge cases break formulas | Handled explicitly (100% allocation, no fake frontier) |

## What you'll see when you open it

![EPF Plotter home](screenshots/epf-home.png)

- **Build Your Portfolio** — tickers and/or CSV uploads in one form, with a one-click sample portfolio (`AAPL, MSFT, RELIANCE.NS, TCS.NS`)
- **Headline metrics** — annualised return, volatility, Sharpe on the results page (risk-free rate 0, matching the CLA objective — documented, not hidden)
- **Allocation bars + pie** — and the **efficient frontier** plot, per-request (UUID-named files; concurrent users never see each other's charts)

*Deploy notes:* heavy imports (pandas / PyPortfolioOpt) are **lazy** — the worker boots in seconds and only pays the import cost on the first POST that computes, which is what stops the cold-start timeout on `/`. `GET /healthz` (alias `/health`) is a dependency-free liveness probe; Render uses it as `healthCheckPath`.

## What it does

1. You enter **yfinance tickers** (e.g. `AAPL, MSFT, RELIANCE.NS`) and/or **upload CSVs** with `Date` + `Close` columns — each upload becomes one asset. The two inputs can be mixed.
2. The app pulls 5 years of daily closes (split/dividend-adjusted, so corporate actions never print as fake return spikes), aligns them to overlapping dates, and runs mean-variance optimization.
3. The results page shows **% allocation per asset**, annualised return / volatility / Sharpe, plus two plots: allocation pie and efficient frontier. A single ticker yields 100% allocation (no frontier to trace).

## How it works

| Step | Detail |
|---|---|
| Prices | `yfinance.download(..., auto_adjust=True)`, 5y/daily, NaNs dropped to overlapping history |
| Expected returns | Mean historical return (`pypfopt.expected_returns`) |
| Risk model | Ledoit-Wolf covariance shrinkage (`pypfopt.risk_models`) |
| Optimizer | Max Sharpe via `EfficientFrontier`; frontier curve via `CLA` |
| Output | `cla.clean_weights()` allocations; the headline return/vol/Sharpe are the **average of the EF and CLA estimates** |

Stack: Flask + Flask-WTF forms, pandas, PyPortfolioOpt, matplotlib (Agg backend), gunicorn. Uploads are parsed in memory (16 MB cap) — nothing is saved except the two rendered plots.

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:SECRET_KEY = "anything-random-locally"   # REQUIRED: app refuses to start without it (signs form CSRF tokens)
python basic.py
```

Open http://127.0.0.1:5000. Production runs `gunicorn basic:app` (see `Procfile` / `render.yaml`).

## CSV format

```csv
Date,Close
2023-01-02,184.40
2023-01-03,186.12
...
```

`Date` is parsed flexibly (case-insensitive); the price column falls back from `Close` → `Adj Close` → first numeric column. The asset is named after the uploaded filename.

## Repo layout

```
basic.py           # Flask app: form → dataframe → optimize → results page
forms.py           # ticker text field + multi-file upload (WTForms)
make_dataframe.py  # yfinance tickers → Date-indexed Close-price DataFrame
pypf.py            # epf(): max-Sharpe weights + pie/frontier PNGs into static/
templates/         # about (input), results (allocations + plots), dropdown (ticker help)
static/            # per-request pie_*.png / frontier_*.png plots (UUID names, TTL-cleaned)
render.yaml / Procfile / requirements.txt / .python-version   # Render deploy config
```

## Limitations (honest ones)

- **Past returns don't predict future returns.** Max-Sharpe on historical means often concentrates hard (a synthetic test put 100% in one asset) — treat output as a starting point, not advice.
- Plots are written with per-request UUID filenames (never shared), and files older than ~2 days are cleaned up opportunistically — but they live in `static/`, so a Render restart/redeploy clears them.
- yfinance rate-limits aggressive use; obscure tickers (especially non-US without the right suffix like `.NS`) return no data and the app reports it as an error.
- This is an educational project, not financial advice.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the PR process;
[CHANGELOG.md](CHANGELOG.md) tracks changes. By participating you agree to
the [Code of Conduct](CODE_OF_CONDUCT.md). Use the issue templates for bugs
and feature requests.

## Security

Report tooling vulnerabilities privately via
[GitHub Security Advisories](https://github.com/apoorvsingh090/epf-plotter/security/advisories);
see [SECURITY.md](SECURITY.md).

## License

MIT — see [LICENSE](LICENSE).
