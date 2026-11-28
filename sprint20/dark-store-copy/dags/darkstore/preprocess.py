import numpy as np
import pandas as pd

from darkstore.const import MART_KEYS, TARGET

FACTORS = [f"factor{i}" for i in range(1, 6)]
MACRO = ["temperature", "fuel_price", "cpi", "unemployment"]
NUM_COLS = FACTORS + MACRO
F1_PLACEHOLDER = 7028.8


def clip_sales(df: pd.DataFrame) -> pd.DataFrame:
    """Отрицательные продажи → 0. NaN (строки plan) не трогаем."""
    df = df.copy()
    df[TARGET] = df[TARGET].clip(lower=0)
    return df


def clean_stores(st: pd.DataFrame) -> pd.DataFrame:
    """type → мода, size → среднее."""
    st = st.copy()
    st["type"] = st["type"].fillna(st["type"].mode().iloc[0])
    st["size"] = st["size"].fillna(round(st["size"].mean())).astype("int32")
    return st


def clean_features(f: pd.DataFrame):
    """Заглушка factor1 → NaN, пропуски факторов и макро → среднее по features.
    Возвращает (таблица, средние): средние нужны, чтобы заполнить даты plan после JOIN."""
    f = f.copy()
    f.loc[np.isclose(f["factor1"], F1_PLACEHOLDER), "factor1"] = np.nan
    means = f[NUM_COLS].mean()
    f[NUM_COLS] = f[NUM_COLS].fillna(means)
    return f, means


def join_tables(base: pd.DataFrame, st: pd.DataFrame, f: pd.DataFrame) -> pd.DataFrame:
    mart = base.merge(st, on="store", how="left", validate="many_to_one").merge(
        f, on=MART_KEYS, how="left", validate="one_to_one"
    )
    assert len(mart) == len(base), "JOIN размножил строки"
    return mart
