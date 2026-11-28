import logging
from contextlib import contextmanager

log = logging.getLogger(__name__)


def table_name(prefix: str, ds_nodash: str) -> str:
    """inference_data_temp + 20251102 → inference_data_temp_20251102."""
    return f"{prefix}_{ds_nodash}"


@contextmanager
def pg_engine(conn_id):
    """SQLAlchemy engine из Airflow connection; пул закрывается в конце задачи."""
    from airflow.providers.postgres.hooks.postgres import PostgresHook

    engine = PostgresHook(postgres_conn_id=conn_id).get_sqlalchemy_engine()
    try:
        yield engine
    finally:
        engine.dispose()


def drop_table(engine, table: str, schema: str) -> None:
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(text(f'DROP TABLE IF EXISTS "{schema}"."{table}"'))
    log.info("удалена %s.%s", schema, table)


def to_calendar_date(df, col: str = "date"):
    """timestamp (в т.ч. с TZ) → datetime.date: в Postgres колонка будет типа DATE."""
    import pandas as pd

    df = df.copy()
    df[col] = pd.to_datetime(df[col], utc=True).dt.date

    return df


def write_table(df, engine, table: str, schema: str) -> None:
    """Пересоздаёт таблицу (только для временных) и записывает df; date → DATE."""
    from sqlalchemy import Date

    dtype = {"date": Date()} if "date" in df.columns else None
    df.to_sql(
        table, engine, schema=schema, if_exists="replace", index=False, method="multi", chunksize=10_000, dtype=dtype
    )
    log.info("записано %d строк в %s.%s", len(df), schema, table)


def zero_anomalies(pred):
    """NaN, ±inf и отрицательные прогнозы → 0 (таргет при обучении обрезан снизу нулём)."""
    import numpy as np

    pred = np.asarray(pred, dtype="float64")
    bad = ~np.isfinite(pred) | (pred < 0)
    if bad.any():
        log.warning("аномальных прогнозов: %d из %d → 0", bad.sum(), len(pred))

    return np.where(bad, 0.0, pred)


def check_versions(saved: dict) -> None:
    """Предупреждает, если версии библиотек отличаются от тех, на которых обучена модель."""
    import catboost
    import numpy as np
    import pandas as pd
    import sklearn

    current = {
        "sklearn": sklearn.__version__,
        "catboost": catboost.__version__,
        "pandas": pd.__version__,
        "numpy": np.__version__,
    }
    for lib, ver in current.items():
        if saved.get(lib) != ver:
            log.warning("версия %s: модель %s, окружение %s", lib, saved.get(lib), ver)


def predict_with_pipeline(pipeline, X):
    """Прогноз без Pipeline.predict: шаги применяются по очереди.
    Обходит check_is_fitted/__sklearn_tags__ (sklearn ≥ 1.6 + CatBoost)."""
    for _, step in pipeline.steps[:-1]:
        X = step.transform(X)

    return pipeline.steps[-1][1].predict(X)
