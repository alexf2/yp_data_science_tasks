import logging

import pandas as pd

from darkstore.const import TARGET
from darkstore.features import build_features
from darkstore.preprocess import NUM_COLS, clean_features, clean_stores, clip_sales, join_tables
from darkstore.tables import load_data

log = logging.getLogger(__name__)

AVG_COL = "avg_sales_store_dept_before"
LAG_COLS = [  # недели plan дальше первой и новые пары → 0
    "sales_1week_ago",
    "sales_2week_ago",
    "sales_4week_ago",
    "mean_sales_2week",
    "mean_sales_4week",
]


def fill_avg_for_new_pairs(out: pd.DataFrame) -> pd.DataFrame:
    """avg у пар без истории → медиана avg по отделу среди пар с историей,
    если отдел целиком новый, то медиана по всем парам."""
    pairs = out.drop_duplicates(["store", "dept"])[["store", "dept", AVG_COL]].dropna()
    dept_median = pairs.groupby("dept")[AVG_COL].median()
    n_new = out[AVG_COL].isna().sum()
    out[AVG_COL] = out[AVG_COL].fillna(out["dept"].map(dept_median)).fillna(pairs[AVG_COL].median())
    log.info("avg для новых пар → медиана по отделу: %d строк", n_new)

    return out


def build_inference_mart(engine, schema_name: str) -> pd.DataFrame:
    """Витрина на весь горизонт plan. Лаги недель после первой → 0 (батч-прогноз
    фиксированной моделью), avg у новых пар → медиана по отделу."""
    data = load_data(engine, schema_name)
    plan_start, plan_end = data.plan.df["date"].min(), data.plan.df["date"].max()

    # 1. очистка как в EDA + JOIN; у дат plan нет features → средние
    base = clip_sales(data.sales_with_plan())
    f, f_means = clean_features(data.features.df)
    mart = join_tables(base, clean_stores(data.stores.df), f)
    mart[NUM_COLS] = mart[NUM_COLS].fillna(f_means)

    # 2. признаки по истории + plan
    mart = build_features(mart)

    # 3. весь горизонт plan
    out = mart[mart["date"].between(plan_start, plan_end)].copy()
    assert out[TARGET].isna().all(), "в строки plan попал таргет"
    out = out.drop(columns=TARGET)

    # 4. пропуски: avg → медиана по отделу, лаги/rolling → 0
    out = fill_avg_for_new_pairs(out)
    filled = out[LAG_COLS].isna().sum()
    out[LAG_COLS] = out[LAG_COLS].fillna(0)

    n = len(out)
    out = out.dropna()  # страховка, строк терять не должны
    if len(out) != len(data.plan.df):
        log.warning("витрина %d строк, plan %d", len(out), len(data.plan.df))

    log.info(
        "plan: %d строк из %d, недель %d, %s … %s",
        len(out),
        len(data.plan.df),
        out["date"].nunique(),
        plan_start.date(),
        plan_end.date(),
    )
    log.info("лаги → 0: %s; удалено с NaN: %d", filled[filled > 0].to_dict(), n - len(out))

    out = out.sort_values(["date", "store", "dept"]).reset_index(drop=True)
    out.attrs["name"] = "inference_mart"

    return out
