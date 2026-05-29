"""
Cross-sectional net-dilution long/short strategy.

The per-ticker strategy in ``signals.py`` judges each stock against its *own*
history (per-ticker z-score + expanding OLS regression) and goes long/short on
an absolute basis.  This module implements the *same hypothesis* — low net
dilution signals financial health and future outperformance — but as a
**relative-value, cross-sectional** bet:

    At each quarterly rebalance, rank every ticker in the universe by net
    dilution, LONG the least-diluting names and SHORT the most-diluting names,
    forming a dollar-neutral long/short portfolio.

Selection rule (absolute z-score thresholds, per the README's deadzone):
    long  = names with z-scored net dilution <  LONG_THRESHOLD  (0.05)
    short = names with z-scored net dilution >  SHORT_THRESHOLD (0.25)
    flat  = names in the deadzone in between
where the z-score is the per-ticker normalization from
``signals.zscore_normalize_net_dilution``.  Each populated leg is equal-weighted
to a full unit of notional (long leg sums to +1, short leg to -1).  Crucially,
either leg can be **empty**: if no name is diluting little enough the strategy
holds no longs, and if none is diluting heavily enough it holds no shorts — so
exposure adapts (both legs, long-only, short-only, or flat) instead of always
being fully long *and* short.

Net dilution itself is computed exactly as the existing strategy does (reusing
``signals.compute_*``), so the cross-sectional and time-series variants are
directly comparable, including the deliberate look-ahead baked into the
pre-shifted ``closing_price`` column of the source CSVs.

Run directly to backtest the default universe, compare against the S&P 500, and
save a chart:

    cd trading && python cross_section.py
"""

import os

import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt

from signals import (
    compute_ttm_sbc_and_repurchase,
    compute_market_cap,
    compute_net_dilution,
    zscore_normalize_net_dilution,
)
from backtest import get_sp500_data

# Resolve paths relative to this file so the module runs from any CWD.
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_PRICES_DIR = os.path.join(_THIS_DIR, "..", "data", "prices")
_CHARTS_DIR = os.path.join(_THIS_DIR, "charts")

# Default universe (matches visualize_backtest.ipynb).
TICKERS = ["LYFT", "UBER", "SNOW", "CRM", "PINS", "SNAP", "MDB", "ROKU", "CFLT"]

TRADING_DAYS = 252

# Net-dilution z-score thresholds (README): long below LONG_THRESHOLD, short
# above SHORT_THRESHOLD, deadzone in between.
LONG_THRESHOLD = 0.05
SHORT_THRESHOLD = 0.25


# --------------------------------------------------------------------------- #
# 1. Per-ticker net dilution (reuses the existing signal computation)
# --------------------------------------------------------------------------- #
def load_net_dilution(ticker: str) -> pd.DataFrame:
    """
    Load a ticker's quarterly fundamentals and compute its net-dilution series
    using the same pipeline as the per-ticker strategy.

    Returns a DataFrame with ['date', 'net_dilution', 'normalized_net_dilution']
    (warm-up quarters without a full TTM window are dropped).  The z-score is the
    per-ticker normalization from ``signals.zscore_normalize_net_dilution`` and is
    what the threshold rule in ``build_rebalance_positions`` acts on.  Rows whose
    market cap is non-positive (e.g. missing shares_outstanding encoded as -1 in
    the source data) are treated as missing, since a negative market cap would
    otherwise flip the sign of net dilution and corrupt the signal.
    """
    path = os.path.join(_PRICES_DIR, f"{ticker}.csv")
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"])

    df = compute_ttm_sbc_and_repurchase(df)
    df = compute_market_cap(df)
    df = compute_net_dilution(df)

    # Guard against bogus net dilution from non-positive market caps.
    df.loc[df["market_cap"] <= 0, "net_dilution"] = np.nan

    # Per-ticker z-score (stats computed over the ticker's valid net dilution).
    df = zscore_normalize_net_dilution(df)

    out = (
        df[["date", "net_dilution", "normalized_net_dilution"]]
        .dropna(subset=["net_dilution"])
        .sort_values("date")
        .reset_index(drop=True)
    )
    return out


# --------------------------------------------------------------------------- #
# 2. Daily prices (same yfinance idiom as backtest.upscale_to_daily)
# --------------------------------------------------------------------------- #
def get_daily_prices(ticker: str, start, end) -> pd.Series | None:
    """Download a ticker's daily closing prices as a tz-naive Series named ``ticker``."""
    data = yf.download(
        ticker,
        start=pd.to_datetime(start),
        end=pd.to_datetime(end) + pd.Timedelta(days=1),
        progress=False,
        auto_adjust=False,
    )
    if data is None or data.empty:
        return None

    close = data["Close"]
    if isinstance(close, pd.DataFrame):  # multi-indexed columns
        close = close.iloc[:, 0]

    close = close.rename(ticker)
    close.index = pd.to_datetime(close.index).tz_localize(None)
    return close


# --------------------------------------------------------------------------- #
# 3. Threshold-based cross-sectional selection -> target weights
# --------------------------------------------------------------------------- #
def build_rebalance_positions(
    nd_by_ticker: dict[str, pd.DataFrame],
    freq: str = "QE",
    min_names: int = 3,
    long_threshold: float = LONG_THRESHOLD,
    short_threshold: float = SHORT_THRESHOLD,
) -> pd.DataFrame:
    """
    Build a (rebalance date x ticker) frame of target weights from absolute
    z-score thresholds.

    On a regular quarterly rebalance calendar, each ticker's *most recent*
    z-scored net dilution as of the rebalance date (backward as-of via
    forward-fill) is compared against the thresholds:

        z < long_threshold   -> long   (equal-weighted, leg sums to +1)
        z > short_threshold  -> short  (equal-weighted, leg sums to -1)
        otherwise              -> flat

    Either leg may be empty, so exposure adapts to the regime (both legs,
    long-only, short-only, or flat) rather than always being fully invested on
    both sides.  Rebalances with fewer than ``min_names`` eligible tickers stay
    flat (the universe hasn't grown enough yet).
    """
    # Wide z-score panel indexed by signal date, one column per ticker.
    wide = pd.concat(
        {
            t: s.set_index("date")["normalized_net_dilution"]
            for t, s in nd_by_ticker.items()
        },
        axis=1,
        sort=False,
    ).sort_index()

    rebal_dates = pd.date_range(start=wide.index.min(), end=wide.index.max(), freq=freq)

    # As-of each rebalance: forward-fill the latest value with signal date <= rebal date.
    # Forward-fill over the union guarantees we never see a value dated after the rebalance.
    z_asof = (
        wide.reindex(wide.index.union(rebal_dates)).ffill().reindex(rebal_dates)
    )

    weights = pd.DataFrame(0.0, index=rebal_dates, columns=wide.columns)

    for dt, row in z_asof.iterrows():
        valid = row.dropna()
        if len(valid) < min_names:
            continue

        longs = valid.index[valid < long_threshold]    # low dilution -> long
        shorts = valid.index[valid > short_threshold]   # high dilution -> short

        # long_threshold < short_threshold, so the legs are always disjoint.
        if len(longs):
            weights.loc[dt, longs] = 1.0 / len(longs)
        if len(shorts):
            weights.loc[dt, shorts] = -1.0 / len(shorts)

    return weights


# --------------------------------------------------------------------------- #
# 4. Portfolio returns
# --------------------------------------------------------------------------- #
def compute_portfolio_returns(weights: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """
    Realise the target weights against daily prices.

    Target weights are held constant between rebalances (forward-filled to daily
    frequency) and lagged one day before earning returns, mirroring the
    look-ahead guard in ``backtest.calculate_strategy_returns``.  The portfolio
    daily return is the weighted sum of per-ticker daily returns.

    Returns a DataFrame with: date, portfolio_return, cumulative_portfolio_return,
    gross_exposure, n_long, n_short.
    """
    prices = prices.sort_index()
    rets = prices.pct_change()

    # Hold weights between rebalances, then snap onto the daily trading calendar.
    daily_idx = prices.index
    daily_w = (
        weights.reindex(daily_idx.union(weights.index)).ffill().reindex(daily_idx)
    ).fillna(0.0)

    # Lag one day: a signal observed on day t earns returns from day t+1.
    lagged_w = daily_w.shift(1).fillna(0.0)

    common = rets.columns.intersection(lagged_w.columns)
    contrib = (lagged_w[common] * rets[common]).fillna(0.0)
    port_ret = contrib.sum(axis=1)

    out = pd.DataFrame({"date": daily_idx})
    out["portfolio_return"] = port_ret.values
    out["cumulative_portfolio_return"] = (1 + out["portfolio_return"]).cumprod() - 1
    out["gross_exposure"] = lagged_w[common].abs().sum(axis=1).values
    out["n_long"] = (lagged_w[common] > 0).sum(axis=1).values
    out["n_short"] = (lagged_w[common] < 0).sum(axis=1).values
    return out


def compute_equal_weight_buyhold(prices: pd.DataFrame, dates) -> pd.Series:
    """
    Long-only, equal-weight buy-and-hold of the cross-section's tickers.

    Each day's return is the equal-weight mean of the daily returns across the
    names that have a price that day (names that haven't IPO'd are simply
    excluded), so it naturally handles staggered entry.  Returned as a
    cumulative-return Series indexed by ``dates`` and re-baselined to 0 at the
    first date, so it shares the strategy's x-axis and starting point.
    """
    ew_ret = prices.sort_index().pct_change().mean(axis=1)  # skips missing names
    ew_ret = ew_ret.reindex(pd.to_datetime(dates)).fillna(0.0)
    ew_ret.iloc[0] = 0.0  # baseline the first day to 0
    cum = (1 + ew_ret).cumprod() - 1
    cum.index = pd.to_datetime(dates)
    return cum


# --------------------------------------------------------------------------- #
# 5. Metrics
# --------------------------------------------------------------------------- #
def compute_metrics(portfolio_df: pd.DataFrame, sp500_df: pd.DataFrame) -> dict:
    """Summary performance stats for the portfolio vs the S&P 500 and equal-weight benchmarks."""
    r = portfolio_df["portfolio_return"].fillna(0.0)
    n_days = len(r)
    years = n_days / TRADING_DAYS if n_days else np.nan

    total = portfolio_df["cumulative_portfolio_return"].iloc[-1]
    cagr = (1 + total) ** (1 / years) - 1 if years and years > 0 and (1 + total) > 0 else np.nan

    vol = r.std() * np.sqrt(TRADING_DAYS)
    sharpe = (r.mean() * TRADING_DAYS) / vol if vol and vol > 0 else np.nan

    cum = (1 + r).cumprod()
    max_drawdown = (cum / cum.cummax() - 1).min()

    sp_total = sp500_df["sp500_cumulative_return"].iloc[-1] if len(sp500_df) else np.nan

    ew_total = (
        portfolio_df["cumulative_ew_return"].iloc[-1]
        if "cumulative_ew_return" in portfolio_df.columns
        else np.nan
    )

    return {
        "total_return": total,
        "cagr": cagr,
        "annualized_vol": vol,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown,
        "sp500_total_return": sp_total,
        "excess_vs_sp500": total - sp_total,
        "ew_total_return": ew_total,
        "excess_vs_ew": total - ew_total,
        "trading_days": n_days,
        "years": years,
    }


def _print_metrics(metrics: dict) -> None:
    print("\n=== Cross-Sectional Net-Dilution Long/Short ===")
    print(f"  Period (years)        : {metrics['years']:.2f} ({metrics['trading_days']} trading days)")
    print(f"  Total return          : {metrics['total_return'] * 100:+.2f}%")
    print(f"  CAGR                  : {metrics['cagr'] * 100:+.2f}%")
    print(f"  Annualized volatility : {metrics['annualized_vol'] * 100:.2f}%")
    print(f"  Sharpe (rf=0)         : {metrics['sharpe']:.2f}")
    print(f"  Max drawdown          : {metrics['max_drawdown'] * 100:.2f}%")
    print(f"  S&P 500 total return  : {metrics['sp500_total_return'] * 100:+.2f}%")
    print(f"  Excess vs S&P 500     : {metrics['excess_vs_sp500'] * 100:+.2f}%")
    print(f"  Equal-weight B&H      : {metrics['ew_total_return'] * 100:+.2f}%")
    print(f"  Excess vs Equal-weight: {metrics['excess_vs_ew'] * 100:+.2f}%")


def _print_exposure_regime(portfolio_df: pd.DataFrame) -> None:
    """Show how often the threshold rule holds both legs / one leg / nothing."""
    has_long = portfolio_df["n_long"] > 0
    has_short = portfolio_df["n_short"] > 0
    n = len(portfolio_df)
    both = (has_long & has_short).mean() * 100
    long_only = (has_long & ~has_short).mean() * 100
    short_only = (~has_long & has_short).mean() * 100
    flat = (~has_long & ~has_short).mean() * 100
    print("\n  Exposure regime (% of days):")
    print(f"    Long & short : {both:5.1f}%")
    print(f"    Long only    : {long_only:5.1f}%   (short leg off)")
    print(f"    Short only   : {short_only:5.1f}%   (long leg off)")
    print(f"    Flat         : {flat:5.1f}%")


# --------------------------------------------------------------------------- #
# 6. Plot
# --------------------------------------------------------------------------- #
def plot_cross_section(portfolio_df: pd.DataFrame, sp500_df: pd.DataFrame, metrics: dict):
    """
    Cumulative portfolio return vs an equal-weight buy-and-hold of the same
    universe and the S&P 500.  Styled after ``backtest.plot_performance_comparison``.
    Returns the Figure.
    """
    fig, ax1 = plt.subplots(figsize=(12, 8))

    pf = portfolio_df.copy()
    sp = sp500_df.copy()
    pf["date_dt"] = pd.to_datetime(pf["date"])
    sp["date_dt"] = pd.to_datetime(sp["date"])

    # ---- Cumulative returns ----
    ax1.plot(pf["date_dt"], pf["cumulative_portfolio_return"] * 100,
             linewidth=2.5, label="Cross-Sectional L/S")
    ax1.plot(pf["date_dt"], pf["cumulative_ew_return"] * 100,
             linewidth=2, label="Equal-Weight Buy & Hold", alpha=0.9)
    ax1.plot(sp["date_dt"], sp["sp500_cumulative_return"] * 100,
             linewidth=2, label="S&P 500", alpha=0.8)

    metrics_text = (
        "Performance\n"
        f"Total: {metrics['total_return'] * 100:+.2f}%\n"
        f"CAGR: {metrics['cagr'] * 100:+.2f}%\n"
        f"Sharpe: {metrics['sharpe']:.2f}\n"
        f"Max DD: {metrics['max_drawdown'] * 100:.2f}%\n"
        f"vs Equal-Weight: {metrics['excess_vs_ew'] * 100:+.2f}%\n"
        f"vs S&P 500: {metrics['excess_vs_sp500'] * 100:+.2f}%"
    )
    ax1.text(0.02, 0.98, metrics_text, transform=ax1.transAxes, fontsize=11,
             verticalalignment="top",
             bbox=dict(boxstyle="round,pad=0.4", facecolor="white", alpha=0.85, edgecolor="gray"))

    ax1.set_xlabel("Date", fontsize=12)
    ax1.set_ylabel("Cumulative Return (%)", fontsize=12)
    ax1.set_title("Cross-Sectional Net-Dilution L/S vs Equal-Weight & S&P 500",
                  fontsize=14, fontweight="bold")
    ax1.grid(True, alpha=0.3)
    ax1.legend(fontsize=11)
    ax1.axhline(y=0, color="black", linestyle="--", alpha=0.5)

    plt.tight_layout()
    return fig


# --------------------------------------------------------------------------- #
# 7. Orchestration
# --------------------------------------------------------------------------- #
def _trim_to_first_active(portfolio_df: pd.DataFrame) -> pd.DataFrame:
    """Drop the leading flat period before the portfolio holds any position, re-baselining."""
    active = portfolio_df.index[portfolio_df["gross_exposure"] > 0]
    if len(active) == 0:
        return portfolio_df
    df = portfolio_df.loc[active[0]:].reset_index(drop=True)
    df["cumulative_portfolio_return"] = (1 + df["portfolio_return"]).cumprod() - 1
    return df


def run_backtest(
    tickers: list[str] = TICKERS,
    freq: str = "QE",
    min_names: int = 3,
    save_chart: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """
    Run the full cross-sectional backtest end-to-end.

    Returns (portfolio_df, sp500_df, metrics).
    """
    # 1) Per-ticker net dilution.
    nd_by_ticker: dict[str, pd.DataFrame] = {}
    for t in tickers:
        try:
            nd = load_net_dilution(t)
        except FileNotFoundError:
            print(f"  [skip] {t}: price CSV not found")
            continue
        if nd.empty:
            print(f"  [skip] {t}: no valid net-dilution observations")
            continue
        nd_by_ticker[t] = nd

    if len(nd_by_ticker) < min_names:
        raise ValueError(
            f"Need at least {min_names} tickers with data; got {len(nd_by_ticker)}."
        )

    # 2) Daily prices spanning the fundamentals plus one extra quarter so the
    #    final rebalance's positions are actually realised.  A ticker without
    #    tradable prices is dropped from the universe *before* weighting, so it
    #    can never receive a target weight it cannot realise (which would unbalance
    #    the leg it was assigned to).
    start = min(s["date"].min() for s in nd_by_ticker.values())
    end = max(s["date"].max() for s in nd_by_ticker.values()) + pd.Timedelta(days=95)

    price_series = []
    for t in list(nd_by_ticker):
        s = get_daily_prices(t, start, end)
        if s is not None and not s.empty:
            price_series.append(s)
        else:
            print(f"  [drop] {t}: no daily prices returned; excluded from universe")
            del nd_by_ticker[t]
    prices = pd.concat(price_series, axis=1, sort=False).sort_index()

    if len(nd_by_ticker) < min_names:
        raise ValueError(
            f"Need at least {min_names} tradable tickers; only {len(nd_by_ticker)} "
            f"have both fundamentals and prices."
        )

    # 3) Cross-sectional target weights over the tradable universe only.
    weights = build_rebalance_positions(nd_by_ticker, freq=freq, min_names=min_names)

    # 4) Portfolio returns, trimmed to the first day we actually hold a position.
    portfolio_df = compute_portfolio_returns(weights, prices)
    portfolio_df = _trim_to_first_active(portfolio_df)

    # Equal-weight, long-only buy-and-hold of the same universe, over the same window.
    portfolio_df["cumulative_ew_return"] = compute_equal_weight_buyhold(
        prices, portfolio_df["date"]
    ).values

    # 5) Benchmark + metrics over the active window.
    bt_start = portfolio_df["date"].min()
    bt_end = portfolio_df["date"].max()
    sp500_df = get_sp500_data(bt_start, bt_end)
    # Re-baseline the S&P 500 to 0 at the portfolio start for a fair comparison.
    sp_base = 1 + sp500_df["sp500_cumulative_return"].iloc[0]
    sp500_df["sp500_cumulative_return"] = (1 + sp500_df["sp500_cumulative_return"]) / sp_base - 1

    metrics = compute_metrics(portfolio_df, sp500_df)
    _print_metrics(metrics)
    _print_exposure_regime(portfolio_df)

    # 6) Chart.
    if save_chart:
        os.makedirs(_CHARTS_DIR, exist_ok=True)
        fig = plot_cross_section(portfolio_df, sp500_df, metrics)
        out_path = os.path.join(_CHARTS_DIR, "cross_section.png")
        fig.savefig(out_path, dpi=300, bbox_inches="tight")
        plt.close(fig)
        print(f"\n  Chart saved to {out_path}")

    return portfolio_df, sp500_df, metrics


if __name__ == "__main__":
    try:
        plt.switch_backend("Agg")  # headless-safe for saving charts
    except Exception:
        pass
    run_backtest()
