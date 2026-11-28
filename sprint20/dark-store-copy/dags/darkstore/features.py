import numpy as np
import pandas as pd

from darkstore.const import KEYS, MART_KEYS, TARGET


def create_temporal_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["month"] = df["date"].dt.month.astype("int8")
    df["quarter"] = df["date"].dt.quarter.astype("int8")
    df["year"] = df["date"].dt.year.astype("int16")
    df["week_of_year"] = df["date"].dt.isocalendar().week.astype("int16")

    return df


def create_avg_sales_feature(df: pd.DataFrame) -> pd.DataFrame:
    """Среднее продаж по (store, dept) за все прошлые недели с известными продажами."""
    df = df.sort_values(MART_KEYS).reset_index(drop=True)
    y = df[TARGET]
    known = y.notna().astype("int64")
    y0 = y.fillna(0.0)
    keys = [df[k] for k in KEYS]
    sum_prev = y0.groupby(keys, sort=False).cumsum() - y0
    n_prev = known.groupby(keys, sort=False).cumsum() - known
    df["avg_sales_store_dept_before"] = sum_prev / n_prev.replace(0, np.nan)

    return df


def create_lag_features(df: pd.DataFrame, lags=(1, 2, 4)) -> pd.DataFrame:
    """Значение ровно k недель назад по календарю. Если недели нет, NaN."""
    base = df[MART_KEYS + [TARGET]]
    for k in lags:
        shifted = base.assign(date=base["date"] + pd.Timedelta(weeks=k)).rename(columns={TARGET: f"sales_{k}week_ago"})
        df = df.merge(shifted, on=MART_KEYS, how="left", validate="one_to_one")

    return df


def create_rolling_features(df: pd.DataFrame, windows=(2, 4)) -> pd.DataFrame:
    """Среднее за последние N недель, текущая неделя не входит (closed='left')."""
    df = df.sort_values(MART_KEYS).reset_index(drop=True)
    indexed = df.set_index("date")
    for w in windows:
        r = (
            indexed.groupby(KEYS, sort=False)[TARGET]
            .rolling(f"{7 * w}D", closed="left")
            .mean()
            .rename(f"mean_sales_{w}week")
            .reset_index()
        )
        df = df.merge(r, on=MART_KEYS, how="left", validate="one_to_one")

    return df


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    df = create_temporal_features(df)
    df = create_avg_sales_feature(df)
    df = create_lag_features(df)
    df = create_rolling_features(df)

    return df
