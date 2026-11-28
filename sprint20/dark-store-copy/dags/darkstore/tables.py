import logging
import time
from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional, Protocol

import numpy as np
import pandas as pd
from sqlalchemy import text

from darkstore.const import MART_KEYS

DATE = "date"
KEY = "Int64"  # ключи: store, dept
INT32 = "Int32"
FLAG = "Int8"  # bool → 0/1/<NA>

log = logging.getLogger(__name__)


class TableProto(Protocol):
    name: str
    description: str
    columns: Dict[str, str]
    df: Optional[pd.DataFrame]


class DarkstoreTablesProto(Protocol):
    sales: TableProto
    stores: TableProto
    features: TableProto
    plan: TableProto


@dataclass
class Table(TableProto):
    name: str
    description: str
    columns: Dict[str, str]
    df: Optional[pd.DataFrame] = None

    @property
    def dtype(self) -> Dict[str, str]:
        return {c: t for c, t in self.columns.items() if t != DATE}

    @property
    def parse_dates(self) -> Dict[str, dict]:
        return {c: {"utc": True} for c, t in self.columns.items() if t == DATE}

    @property
    def date_columns(self) -> List[str]:
        return [c for c, t in self.columns.items() if t == DATE]

    def select_sql(self, schema_name: str) -> str:
        cols = ", ".join(f'"{c}"' for c in self.columns)
        return f'SELECT {cols} FROM "{schema_name}"."{self.name}"'

    def apply_types(self, df: pd.DataFrame) -> pd.DataFrame:
        """Приводит сырые значения из asyncpg к типам из self.columns."""
        for c, t in self.columns.items():
            s = df[c]
            if t == DATE:
                df[c] = pd.to_datetime(s, utc=True)
            elif t == FLAG:
                df[c] = s.astype("boolean").astype(FLAG)  # True/False/None → 1/0/<NA>
            elif t in (KEY, INT32):
                df[c] = pd.to_numeric(s).astype(t)  # None → <NA>
            elif t == "float64":
                df[c] = pd.to_numeric(s).astype("float64")  # None → NaN
            else:
                df[c] = s.astype(t)  # category и пр.

        return df

    def postprocess(self) -> None:
        """Приводит DATE-столбцы к точности до дня."""
        for c in self.date_columns:
            s = self.df[c]
            not_midnight = (s.notna() & (s != s.dt.normalize())).sum()
            if not_midnight:
                log.warning(f"⚠️ {self.name}.{c}: {not_midnight} значений не на полночь, обнуляю время")
            self.df[c] = s.dt.normalize()


@dataclass
class DarkstoreTables(DarkstoreTablesProto):
    sales: Table = field(
        default_factory=lambda: Table(
            name="sales",
            description="Исторические продажи по неделям",
            columns={
                "store": KEY,
                "dept": KEY,
                "date": DATE,
                "weekly_sales": "float64",
                "is_holiday": FLAG,
            },
        )
    )
    stores: Table = field(
        default_factory=lambda: Table(
            name="stores",
            description="Дарксторы",
            columns={
                "store": KEY,
                "type": "category",
                "size": INT32,
            },
        )
    )
    features: Table = field(
        default_factory=lambda: Table(
            name="features",
            description="Внешние факторы",
            columns={
                "store": KEY,
                "dept": KEY,
                "date": DATE,
                "temperature": "float64",
                "fuel_price": "float64",
                "factor1": "float64",
                "factor2": "float64",
                "factor3": "float64",
                "factor4": "float64",
                "factor5": "float64",
                "cpi": "float64",
                "unemployment": "float64",
            },
        )
    )
    plan: Table = field(
        default_factory=lambda: Table(
            name="plan",
            description="Данные для инференса",
            columns={
                "store": KEY,
                "dept": KEY,
                "date": DATE,
                "is_holiday": FLAG,
            },
        )
    )

    def sales_with_plan(self) -> pd.DataFrame:
        """История продаж + plan в одном фрейме; у строк plan weekly_sales = NaN."""
        if self.sales.df is None or self.plan.df is None:
            raise ValueError("sales и plan должны быть загружены (load_data)")

        keys = MART_KEYS
        sales = self.sales.df
        plan = self.plan.df.assign(weekly_sales=np.nan)[sales.columns]  # порядок колонок как в sales

        overlap = sales[keys].merge(plan[keys], on=keys)
        assert overlap.empty, f"plan пересекается с sales: {len(overlap)} строк"
        assert plan["date"].min() > sales["date"].max(), "plan должен начинаться после истории"

        out = pd.concat([sales, plan], ignore_index=True)
        out = out.astype(self.sales.dtype)  # KEY/FLAG/float64, как задано в схеме sales
        out.attrs["name"] = "sales_with_plan"

        return out.sort_values(keys).reset_index(drop=True)


def load_table(conn, table: Table, schema_name: str) -> Table:
    t0 = time.perf_counter()
    df = pd.read_sql_query(text(table.select_sql(schema_name)), con=conn)
    table.df = table.apply_types(df)
    table.postprocess()
    table.df.attrs["name"] = table.name
    rows, cols = table.df.shape
    log.info(f"✅ {table.name}: {rows} строк x {cols} колонок за {time.perf_counter() - t0:.1f} с")

    return table


def load_data(engine, schema_name: str = "public") -> DarkstoreTables:
    data = DarkstoreTables()
    with engine.connect() as conn:
        for f in fields(data):
            load_table(conn, getattr(data, f.name), schema_name)

    return data
