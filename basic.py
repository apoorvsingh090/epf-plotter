import os
import logging

from flask import Flask, flash, jsonify, render_template, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.utils import secure_filename

from forms import dropdown

# Heavy deps (pandas / yfinance / PyPortfolioOpt+sklearn via pypf) are loaded
# LAZILY, only when a POST actually computes. The gunicorn worker therefore
# boots in ~1-2s instead of paying a 20-40s import on Render's free tier,
# which is what made the first (cold) GET / time out: the spin-up process
# plus these imports blew past the proxy timeout before Flask answered.
# Tests may monkeypatch module attributes (basic.make_dataframe, basic.epf);
# the getters below honour a patched/cached global before importing.


def _load(attr, module, member):
    """Return module-global `attr`, importing it from `module.member` once."""
    val = globals().get(attr)
    if val is None:
        val = getattr(__import__(module), member)
        globals()[attr] = val
    return val


def _get_pd():
    val = globals().get("pd")
    if val is None:
        import pandas as val

        globals()["pd"] = val
    return val


def _get_parse_tickers():
    return _load("_parse_tickers", "make_dataframe", "_parse_tickers")


def _get_make_dataframe():
    return _load("make_dataframe", "make_dataframe", "make_dataframe")


def _get_max_tickers():
    return _load("MAX_TICKERS", "make_dataframe", "MAX_TICKERS")


def _get_epf():
    return _load("epf", "pypf", "epf")


def __getattr__(name):
    # PEP 562: external attribute access (basic.make_dataframe, basic.epf,
    # basic.pd) also resolves lazily so test/tooling imports stay accurate.
    if name == "pd":
        return _get_pd()
    if name == "_parse_tickers":
        return _get_parse_tickers()
    if name == "make_dataframe":
        return _get_make_dataframe()
    if name == "MAX_TICKERS":
        return _get_max_tickers()
    if name == "epf":
        return _get_epf()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)
_secret = os.environ.get("SECRET_KEY")
if not _secret:
    raise RuntimeError(
        "SECRET_KEY env var is required (it signs form CSRF tokens). "
        'Set it locally, e.g. $env:SECRET_KEY = "anything-random-locally"; '
        "Render generates one via render.yaml. Refusing to start with a "
        "public fallback key."
    )
app.config["SECRET_KEY"] = _secret
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB uploads
app.config["SESSION_COOKIE_SECURE"] = True

STATIC_DIR = os.path.join(app.root_path, "static")

limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


@app.route("/healthz")
@app.route("/health")
def healthz():
    """Liveness probe for Render (healthCheckPath) and the keep-alive ping.

    Deliberately imports/does nothing heavy: it must answer in milliseconds
    even on a cold worker, before the lazy pandas/pypfopt imports happen.
    """
    return jsonify(status="ok")


def _unique_stem(stem, taken):
    """Make an asset column name unique against already-used names."""
    candidate = stem or "UPLOAD"
    if candidate not in taken:
        return candidate
    i = 2
    while f"{candidate}-{i}" in taken:
        i += 1
    return f"{candidate}-{i}"


def _csv_to_series(file_storage, taken):
    """Read an uploaded CSV (Date + Close) into a single-column DataFrame.

    Column is named after the sanitised filename stem so each upload
    becomes one asset. File is read in-memory; nothing is saved to disk.
    The asset name is de-duplicated against names already in play.
    """
    pd = _get_pd()
    filename = secure_filename(file_storage.filename or "")
    if not filename:
        raise ValueError("Empty upload filename.")
    stem, _ = os.path.splitext(filename)
    asset = _unique_stem(stem.upper(), taken)
    taken.add(asset)

    try:
        data = pd.read_csv(file_storage.stream, parse_dates=["Date"])
    except Exception:
        # Retry case-insensitive: some CSVs use 'date'/'close'
        file_storage.stream.seek(0)
        data = pd.read_csv(file_storage.stream)
        cols = {c.lower(): c for c in data.columns}
        if "date" not in cols:
            raise ValueError(f"{filename}: need a 'Date' column.")
        date_col = cols["date"]
        data = data.rename(columns={date_col: "Date"})
        data["Date"] = pd.to_datetime(data["Date"])

    cols_lower = {c.lower(): c for c in data.columns}
    if "close" in cols_lower:
        close_col = cols_lower["close"]
    elif "adj close" in cols_lower:
        close_col = cols_lower["adj close"]
    else:
        # Fall back to first numeric column
        numeric = data.select_dtypes(include="number").columns
        if len(numeric) == 0:
            raise ValueError(f"{filename}: need a 'Close' column.")
        close_col = numeric[0]

    # Coerce closes to numeric: quoted CSV numbers ("1,234.5") otherwise
    # stay strings and fail deep inside the optimizer with a useless error.
    closes = pd.to_numeric(
        data[close_col].astype(str).str.replace(",", "", regex=False),
        errors="coerce",
    )
    out = pd.DataFrame({"Date": pd.to_datetime(data["Date"]), asset: closes})
    # A duplicated date would inject a spurious 0%-return row into the
    # optimisation, so keep the last occurrence (most recently filed value).
    out = out.dropna().drop_duplicates(subset="Date", keep="last").sort_values("Date")
    if out.empty:
        raise ValueError(f"{filename}: no valid rows.")
    return out, asset


@app.route("/", methods=["GET", "POST"])
@limiter.limit("20 per minute")
def hello():
    form = dropdown(request.form)
    if request.method == "POST":
        pd = _get_pd()
        tickers = _get_parse_tickers()(form.ticker.data)
        uploads = [f for f in request.files.getlist("upload") if f and f.filename]

        if not tickers and not uploads:
            flash("Enter yfinance tickers and/or upload CSVs.")
            return render_template("about.html", title="EPF", form=form)

        # Cap total assets BEFORE parsing/downloading anything: otherwise
        # 100 tiny uploads are fully read+merged before rejection below.
        max_tickers = _get_max_tickers()
        if len(tickers) + len(uploads) > max_tickers:
            flash(
                f"Too many assets ({len(tickers) + len(uploads)}). "
                f"Use {max_tickers} or fewer tickers/CSVs."
            )
            return render_template("about.html", title="EPF", form=form), 400

        try:
            df = None
            if tickers:
                df = _get_make_dataframe()(tickers)

            taken = set(tickers)
            for f in uploads:
                series_df, _asset = _csv_to_series(f, taken)
                df = (
                    series_df
                    if df is None
                    else df.reset_index().merge(series_df, on="Date", how="outer")
                )
                if isinstance(df, pd.DataFrame) and "Date" in df.columns:
                    df["Date"] = pd.to_datetime(df["Date"])
                    df = df.sort_values("Date").set_index("Date")

            df.index = pd.to_datetime(df.index)
            try:
                df.index = df.index.tz_localize(None)
            except Exception:
                pass
            df = df.sort_index().dropna(how="any")
            if df.empty or len(df) < 2:
                raise ValueError("Not enough overlapping dates across tickers/CSVs.")
            if df.shape[1] > max_tickers:
                raise ValueError(
                    f"Too many assets ({df.shape[1]}). Use {max_tickers} or fewer tickers/CSVs."
                )

            weights, cla_perf, pie_name, frontier_name = _get_epf()(df, static_dir=STATIC_DIR)
            return render_template(
                "results.html", data=weights,
                cla_perf=cla_perf, pie_name=pie_name, frontier_name=frontier_name,
            )
        except ValueError as e:
            # User-facing validation errors (unknown ticker, bad CSV shape,
            # too many assets) carry precise messages — show them (capped)
            # instead of one generic failure for every mistake.
            app.logger.info("EPF validation failed: %s", e)
            flash(f"Could not compute: {str(e)[:300]}")
            return render_template("about.html", title="EPF", form=form), 400
        except Exception:
            app.logger.exception("EPF request failed")
            flash("That didn't compute. Check the CSVs/tickers and try again.")
            return render_template("about.html", title="EPF", form=form), 400

    return render_template("about.html", title="EPF", form=form)


@app.route("/reference")
def reference():
    return render_template("dropdown.html")


if __name__ == "__main__":
    # Production (gunicorn, see Procfile/render.yaml) imports `app` without
    # running this block. The debugger stays off unless explicitly enabled.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
