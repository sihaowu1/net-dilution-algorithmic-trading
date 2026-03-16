import pandas as pd
import numpy as np

def compute_ttm_sbc_and_repurchase(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values('date').reset_index(drop=True)

    df['share_repurchase_ttm'] = df['Share Repurchase'].rolling(window=4, min_periods=4).sum()
    df['cash_flow_sbc_ttm'] = df['Cash Flow SBC'].rolling(window=4, min_periods=4).sum()

    return df

def compute_market_cap(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df['market_cap'] = df['shares_outstanding'] * df['closing_price']
    return df

def compute_net_dilution(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    df['net_dilution'] = (df['cash_flow_sbc_ttm'] - df['share_repurchase_ttm']) / df['market_cap']

    return df

def zscore_normalize_net_dilution(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    # Filter out NaN values before calculating statistics to avoid warnings
    net_dilution_clean = df['net_dilution'].dropna()
    
    if len(net_dilution_clean) == 0:
        # If all values are NaN, set normalized to 0
        df['normalized_net_dilution'] = 0.0
    else:
        mean = net_dilution_clean.mean()
        std = net_dilution_clean.std()
        
        if pd.isna(std) or std == 0:
            df['normalized_net_dilution'] = 0.0
        else:
            df['normalized_net_dilution'] = (df['net_dilution'] - mean) / std
            # Fill NaN values with 0 after normalization
            df['normalized_net_dilution'] = df['normalized_net_dilution'].fillna(0.0)
    
    return df

def generate_signals(df: pd.DataFrame, min_periods: int = 8) -> pd.DataFrame:
    """
    Assign positions using an expanding-window OLS regression.

    At each quarter t we fit:
        forward_return = alpha + beta * net_dilution
    using only quarters 0..t-1 (no look-ahead).  The predicted return for
    quarter t then determines direction:
        predicted_return > 0  →  position = +1 (long)
        predicted_return < 0  →  position = -1 (short)
        insufficient history  →  position =  0 (flat)

    ``closing_price`` is already the *next* quarter's price (shifted -1 in
    make_dataset.ipynb), so pct_change() yields the realised forward return
    used as the regression target.
    """
    df = df.copy()
    df = df.sort_values('date').reset_index(drop=True)

    # Target: forward return implied by the pre-shifted closing_price column.
    df['forward_return'] = df['closing_price'].pct_change()

    df['predicted_return'] = np.nan
    df['position'] = 0

    for i in range(min_periods, len(df)):
        past = df.iloc[:i].dropna(subset=['net_dilution', 'forward_return'])
        if len(past) < min_periods:
            continue

        x_curr = df.loc[i, 'net_dilution']
        if pd.isna(x_curr):
            continue

        X = past['net_dilution'].values
        y = past['forward_return'].values

        # OLS with intercept via least squares
        A = np.column_stack([np.ones(len(X)), X])
        coeffs, *_ = np.linalg.lstsq(A, y, rcond=None)
        alpha, beta = coeffs

        pred = alpha + beta * x_curr
        df.loc[i, 'predicted_return'] = pred
        df.loc[i, 'position'] = 1 if pred > 0 else -1

    return df