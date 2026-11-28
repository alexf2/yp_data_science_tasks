from typing import Sequence

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin


class FeatureSelector(BaseEstimator, TransformerMixin):
    """Оставляет только признаки модели, в фиксированном порядке."""

    def __init__(self, features: Sequence[str]):
        self.features = features

    def fit(self, X: pd.DataFrame, y=None):
        self._check(X)
        self.features_ = list(self.features)
        self.n_features_in_ = X.shape[1]
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        self._check(X)
        return X[self.features_].copy()

    def _check(self, X: pd.DataFrame) -> None:
        missing = [c for c in self.features if c not in X.columns]
        if missing:
            raise KeyError(f"FeatureSelector: нет столбцов {missing}")

    def get_feature_names_out(self, input_features=None):
        return np.asarray(self.features_, dtype=object)


class CatCaster(BaseEstimator, TransformerMixin):
    """Категории → str (пропуск → 'nan'), остальное → float64 (pd.NA → np.nan).

    CatBoost не принимает nullable Int64/Int8 с <NA> и float в cat_features.
    """

    def __init__(self, cat_features: Sequence[str] = ()):
        self.cat_features = cat_features

    def fit(self, X: pd.DataFrame, y=None):
        self.cat_ = [c for c in self.cat_features if c in X.columns]
        self.num_ = [c for c in X.columns if c not in self.cat_]
        self.columns_ = list(X.columns)
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        X = X[self.columns_].copy()
        for c in self.cat_:
            X[c] = X[c].astype("object").where(X[c].notna(), "nan").astype(str)
        X[self.num_] = X[self.num_].astype("float64")
        return X

    def get_feature_names_out(self, input_features=None):
        return np.asarray(self.columns_, dtype=object)
