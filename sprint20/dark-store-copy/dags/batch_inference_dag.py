"""Darkstore: прогноз недельных продаж моделью CatBoost на весь горизонт plan.

create_and_save_mart_to_postgres ─┐
                                  ├─► run_batch_inference ─► save_predictions_to_postgres ─► check_predictions_table
load_model_from_s3 ───────────────┘

Временные таблицы (удаляются после использования):
  inference_data_temp_YYYYMMDD — витрина признаков;
  predictions_temp_YYYYMMDD    — прогноз до загрузки в predictions.
Результат: таблица predictions, UPSERT по (store, dept, date) + prediction_timestamp.
Через XCom передаются только имена таблиц и путь к модели.
"""

from __future__ import annotations

import logging
import pickle
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pendulum
from airflow.decorators import dag, task

from darkstore.helpers import (
    check_versions,
    drop_table,
    pg_engine,
    predict_with_pipeline,
    table_name,
    to_calendar_date,
    write_table,
    zero_anomalies,
)

log = logging.getLogger(__name__)

# --- соединения Airflow ------------------------------------------------------
PG_CONN_ID = "darkstore_postgres"
S3_CONN_ID = "darkstore_s3"

# --- имена таблиц и колонок -------------------------------------------------
MART_TABLE_PREFIX = "inference_data_temp"
PRED_TEMP_PREFIX = "predictions_temp"
PRED_TABLE = "predictions"
KEY_COLS = ["store", "dept", "date"]
PRED_COL = "predicted_weekly_sales"
TS_COL = "prediction_timestamp"

default_args = {
    "owner": "Федоров Алексей Анатольевич",
    "depends_on_past": False,
    "email": ["Aleksey-Fedorov@mailfrom.ru"],
    "email_on_failure": False,
    "email_on_retry": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=1),
}


@dataclass(frozen=True)
class Config:
    s3_bucket: str
    model_key: str
    db_schema: str
    model_tmp_dir: str

    @classmethod
    def load(cls) -> "Config":
        from airflow.models import Variable

        return cls(
            s3_bucket=Variable.get("darkstore_s3_bucket"),
            model_key=Variable.get("darkstore_model_key", default_var="models/darkstore_catboost.pkl"),
            db_schema=Variable.get("darkstore_db_schema", default_var="public"),
            model_tmp_dir=Variable.get("darkstore_model_tmp_dir", default_var="/tmp"),
        )


@dag(
    dag_id="darkstore_inference",
    default_args=default_args,
    start_date=pendulum.datetime(2025, 11, 1, tz="UTC"),
    schedule="@weekly",  # воскресенье, 00:00 UTC
    catchup=False,
    max_active_runs=1,
    tags=["darkstore", "inference"],
    doc_md=__doc__,
)
def darkstore_inference():

    @task
    def create_and_save_mart_to_postgres(ds_nodash: str | None = None) -> str:
        """Витрина на весь plan → inference_data_temp_YYYYMMDD. Возвращает имя таблицы."""
        from darkstore.mart import build_inference_mart

        cfg = Config.load()
        table = table_name(MART_TABLE_PREFIX, ds_nodash)
        with pg_engine(PG_CONN_ID) as engine:
            mart = build_inference_mart(engine, cfg.db_schema)
            # category в Postgres не переносится, CatCaster в пайплайне вернёт тип
            cat_cols = mart.select_dtypes("category").columns
            mart = mart.astype({c: "string" for c in cat_cols})
            write_table(to_calendar_date(mart), engine, table, cfg.db_schema)

        return table

    @task
    def load_model_from_s3() -> str:
        """Модель из S3 → локальный файл. Возвращает путь к нему."""
        from airflow.providers.amazon.aws.hooks.s3 import S3Hook

        cfg = Config.load()
        path = Path(cfg.model_tmp_dir) / "darkstore_catboost.pkl"
        path.parent.mkdir(parents=True, exist_ok=True)

        obj = S3Hook(aws_conn_id=S3_CONN_ID).get_key(cfg.model_key, cfg.s3_bucket)
        with path.open("wb") as fh:
            obj.download_fileobj(fh)
        log.info("модель s3://%s/%s → %s (%.1f МБ)", cfg.s3_bucket, cfg.model_key, path, path.stat().st_size / 1024**2)

        return str(path)

    @task
    def run_batch_inference(mart_table: str, model_path: str, ds_nodash: str | None = None) -> str:
        """Модель + витрина → predictions_temp_YYYYMMDD. Удаляет витрину и файл модели.
        Возвращает имя временной таблицы прогноза."""
        import pandas as pd

        cfg = Config.load()

        # 1. модель; darkstore.transformers подтянется из dags/darkstore
        with open(model_path, "rb") as fh:
            desc = pickle.load(fh)
        check_versions(desc.get("versions", {}))

        pred_table = table_name(PRED_TEMP_PREFIX, ds_nodash)
        with pg_engine(PG_CONN_ID) as engine:
            # 2. витрина
            mart = pd.read_sql_table(mart_table, engine, schema=cfg.db_schema)
            if mart.empty:
                raise ValueError(f"{mart_table} пуста")

            # 3. прогноз; шаги пайплайна по очереди (sklearn 1.8 на сервере vs 1.5.2 в тетради)
            pred = zero_anomalies(predict_with_pipeline(desc["pipeline"], mart))
            result = to_calendar_date(mart[KEY_COLS].assign(**{PRED_COL: pred}))
            write_table(result, engine, pred_table, cfg.db_schema)

            # 4. уборка только после успешного прогноза: при ретрае витрина ещё нужна
            drop_table(engine, mart_table, cfg.db_schema)

        Path(model_path).unlink(missing_ok=True)
        log.info(
            "прогноз: %d строк, недель %d, %s … %s, сумма %.0f",
            len(result),
            result["date"].nunique(),
            result["date"].min(),
            result["date"].max(),
            result[PRED_COL].sum(),
        )

        return pred_table

    @task
    def save_predictions_to_postgres(pred_temp_table: str) -> str:
        """predictions_temp_YYYYMMDD → predictions (UPSERT по ключу), временная удаляется.
        Всё в одной транзакции: при ошибке predictions не меняется."""
        from sqlalchemy import text

        cfg = Config.load()
        s = cfg.db_schema
        with pg_engine(PG_CONN_ID) as engine, engine.begin() as conn:
            conn.execute(text(f"""
                CREATE TABLE IF NOT EXISTS "{s}"."{PRED_TABLE}" (
                    store              integer          NOT NULL,
                    dept               integer          NOT NULL,
                    date               date             NOT NULL,
                    {PRED_COL}         double precision NOT NULL,
                    {TS_COL}           timestamptz      NOT NULL DEFAULT now(),
                    PRIMARY KEY (store, dept, date)
                )
            """))
            res = conn.execute(text(f"""
                INSERT INTO "{s}"."{PRED_TABLE}" (store, dept, date, {PRED_COL}, {TS_COL})
                SELECT store, dept, date, {PRED_COL}, now()
                FROM "{s}"."{pred_temp_table}"
                ON CONFLICT (store, dept, date) DO UPDATE
                SET {PRED_COL} = EXCLUDED.{PRED_COL},
                    {TS_COL}   = EXCLUDED.{TS_COL}
            """))
            conn.execute(text(f'DROP TABLE "{s}"."{pred_temp_table}"'))
        log.info("UPSERT в %s.%s: %d строк", s, PRED_TABLE, res.rowcount)

        return PRED_TABLE

    @task
    def check_predictions_table(table: str) -> None:
        """Таблица есть, колонки и тип date верные, прогноз покрывает весь plan."""
        from sqlalchemy import Date, inspect, text

        cfg = Config.load()
        s = cfg.db_schema
        expected_cols = KEY_COLS + [PRED_COL, TS_COL]

        with pg_engine(PG_CONN_ID) as engine:
            insp = inspect(engine)
            if not insp.has_table(table, schema=s):
                raise ValueError(f"таблица {s}.{table} не найдена")

            cols = {c["name"]: c["type"] for c in insp.get_columns(table, schema=s)}
            if list(cols) != expected_cols:
                raise ValueError(f"колонки {list(cols)}, ожидались {expected_cols}")
            if not isinstance(cols["date"], Date):
                raise ValueError(f"date имеет тип {cols['date']}, ожидался DATE")

            with engine.connect() as conn:
                st = conn.execute(text(f"""
                    SELECT COUNT(*)                                   AS n_plan,
                           COUNT(pr.store)                            AS n_covered,
                           COUNT(*) FILTER (WHERE pr.{PRED_COL} < 0)  AS n_negative,
                           MIN(pr.date) AS date_min, MAX(pr.date) AS date_max,
                           COUNT(DISTINCT pr.date)                    AS n_weeks,
                           SUM(pr.{PRED_COL})                         AS pred_sum,
                           MAX(pr.{TS_COL})                           AS ts
                    FROM "{s}"."plan" p
                    LEFT JOIN "{s}"."{table}" pr
                           ON pr.store = p.store AND pr.dept = p.dept
                          AND pr.date = p."date"::date
                """)).mappings().one()

        if st["n_covered"] != st["n_plan"]:
            raise ValueError(f"прогноз покрывает {st['n_covered']} из {st['n_plan']} строк plan")
        if st["n_negative"]:
            raise ValueError(f"отрицательных прогнозов: {st['n_negative']}")

        log.info(
            "✅ %s.%s: %d строк plan покрыто, недель %d, %s … %s, сумма %.0f, обновлено %s",
            s,
            table,
            st["n_covered"],
            st["n_weeks"],
            st["date_min"],
            st["date_max"],
            st["pred_sum"],
            st["ts"],
        )

    mart_table = create_and_save_mart_to_postgres()
    model_path = load_model_from_s3()
    pred_temp = run_batch_inference(mart_table, model_path)
    check_predictions_table(save_predictions_to_postgres(pred_temp))


darkstore_inference()
