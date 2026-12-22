from pathlib import Path
from typing import Optional, Tuple

import duckdb
import lancedb


DATASET_ROOT = Path(__file__).resolve().parents[1] / "data" / "bundled"


class LanceDBManager:
    def __init__(self):
        self._db = None
        self._tables = {}
        self._duckdb_conn = None

    def open_table(
        self, table_name: str = "imdb_top_1000"
    ) -> Tuple[Optional[object], Optional[str]]:
        """Open and cache a table from the bundled local dataset."""
        if table_name in self._tables:
            return self._tables[table_name], None

        try:
            if self._db is None:
                if not DATASET_ROOT.is_dir():
                    return None, f"未找到随示例发布的 LanceDB 数据：{DATASET_ROOT}"
                self._db = lancedb.connect(DATASET_ROOT)
            table = self._db.open_table(table_name)
            self._tables[table_name] = table
            return table, None
        except Exception as error:
            return None, f"打开本地 LanceDB 表 {table_name} 失败: {error}"

    def get_metadata_table(self) -> Tuple[Optional[object], Optional[str]]:
        return self.open_table("metadata_table")

    def get_duckdb_connection(self) -> duckdb.DuckDBPyConnection:
        if self._duckdb_conn is None:
            self._duckdb_conn = duckdb.connect()
        return self._duckdb_conn


lancedb_manager = LanceDBManager()
