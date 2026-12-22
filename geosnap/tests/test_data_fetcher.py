from pathlib import Path

from geosnap._data import _fetcher


class DummyConnection:
    def __init__(self, raise_on_local=False):
        self.raise_on_local = raise_on_local
        self.calls = []

    def list_tables(self):
        return []

    def table(self, table_name):
        return f"registered:{table_name}"

    def read_parquet(self, path, table_name=None):
        self.calls.append((path, table_name))
        if self.raise_on_local and not str(path).startswith("s3://"):
            raise Exception("Geoparquet metadata does not have a version")
        return {"path": path, "table_name": table_name}


def test_fetcher_returns_registered_table(tmp_path):
    class RegisteredConnection(DummyConnection):
        def list_tables(self):
            return ["cached"]

    con = RegisteredConnection()
    result = _fetcher(
        tmp_path / "cached.parquet",
        "s3://bucket/cached.parquet",
        "warning",
        con,
        table_name="cached",
    )

    assert result == "registered:cached"
    assert con.calls == []


def test_fetcher_falls_back_to_remote_on_bad_local_geoparquet(tmp_path):
    local = tmp_path / "bad.parquet"
    local.write_text("placeholder")
    con = DummyConnection(raise_on_local=True)

    result = _fetcher(
        local,
        "s3://bucket/bad.parquet",
        "warning",
        con,
        table_name="bad",
    )

    assert result == {"path": "s3://bucket/bad.parquet", "table_name": "bad"}
    assert con.calls == [
        (str(local), "bad"),
        ("s3://bucket/bad.parquet", "bad"),
    ]