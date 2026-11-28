"""
Класс предобработки данных для датасета Global Sales.

Идея: дать студентам единый интерфейс для набора фильтров и шагов очистки.
TODO-метки указывают на места, где студент должен дописать код.
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
import pandas as pd
import numpy as np


@dataclass
class PreprocessConfig:
    region_col: str = "Region"
    category_col: str = "Product_Category"
    quantity_col: str = "Units_Sold"
    revenue_col: str = "Revenue"
    profit_col: str = "Profit"
    filters: Dict[str, Any] = field(default_factory=dict)  # e.g. {"Region": ["East", "South"]}
    drop_duplicates: bool = True
    handle_missing: str = "simple"  # "simple" | "drop" | "none"
    outlier_strategy: Optional[str] = None  # None | "iqr"
    compute_total: bool = True  # создать колонку Total = price * qty если её нет


class Preprocessor:
    def __init__(self, config: Optional[PreprocessConfig] = None):
        self.config = config or PreprocessConfig()

    def _apply_filters(self, df: pd.DataFrame) -> pd.DataFrame:
        for col, val in self.config.filters.items():
            if col not in df.columns:
                continue
            if isinstance(val, (list, tuple, set)):
                df = df[df[col].isin(val)]
            elif isinstance(val, dict) and {"min", "max"} <= set(val.keys()):
                df = df[(df[col] >= val["min"]) & (df[col] <= val["max"])]
            else:
                df = df[df[col] == val]
        return df

    def _handle_missing(self, df: pd.DataFrame) -> pd.DataFrame:
        if self.config.handle_missing == "none":
            return df
        if self.config.handle_missing == "drop":
            return df.dropna()
        # simple strategy: числовые median, категориальные mode
        num_cols = df.select_dtypes(include=[np.number]).columns
        cat_cols = df.select_dtypes(exclude=[np.number]).columns
        df[num_cols] = df[num_cols].fillna(df[num_cols].median(numeric_only=True))
        for c in cat_cols:
            if df[c].isna().any():
                df[c] = df[c].fillna(df[c].mode(dropna=True).iloc[0])
        return df

    def _deduplicate(self, df: pd.DataFrame) -> pd.DataFrame:
        return df.drop_duplicates() if self.config.drop_duplicates else df

    def _remove_outliers_iqr(self, df: pd.DataFrame, cols: Optional[List[str]] = None) -> pd.DataFrame:
        cols = cols or ["Revenue"]
        clean_df = df.copy()
        for c in cols:
            if c not in clean_df.columns:
                continue
            q1 = clean_df[c].quantile(0.25)
            q3 = clean_df[c].quantile(0.75)
            iqr = q3 - q1
            lower = q1 - 1.5 * iqr
            upper = q3 + 1.5 * iqr
            clean_df = clean_df[(clean_df[c] >= lower) & (clean_df[c] <= upper)]
        return clean_df

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df = self._apply_filters(df)
        df = self._deduplicate(df)
        df = self._handle_missing(df)
        if self.config.outlier_strategy == "iqr":
            df = self._remove_outliers_iqr(df, cols=["Total"])
        return df


def load_csv(path: str) -> pd.DataFrame:
    """Загрузка CSV с разумными опциями."""
    return pd.read_csv(path, encoding="utf-8", low_memory=False)
