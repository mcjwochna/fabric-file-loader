import json
from pathlib import Path

import pandas as pd
import pytest
from deltalake import DeltaTable

ROOT = Path(__file__).parents[1]
NOTEBOOK = json.loads((ROOT / "fabric_file_loader.ipynb").read_text(encoding="utf-8"))
CODE = ["".join(c["source"]) for c in NOTEBOOK["cells"] if c["cell_type"] == "code"]
INSTALL, SETTINGS, *DEFINITIONS, RUN = CODE
LOG_TABLE = "file_load_log"


def start_notebook(files_dir, tables_dir):
    """Run all definition cells with local folders in place of the Fabric settings."""
    scope = {"files_dir": str(files_dir), "tables_dir": str(tables_dir), "storage_options": None}
    for cell in DEFINITIONS:
        exec(cell, scope)
    return scope


@pytest.fixture
def folders(tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    return files, tmp_path / "tables"


def load(folders):
    return {row["file_name"]: row for row in start_notebook(*folders)["load_all"]()}


def table(folders, name):
    return DeltaTable(str(folders[1] / name)).to_pyarrow_table(engine="datafusion")


def write(folders, name, text, encoding="utf-8"):
    (folders[0] / name).write_bytes(text.encode(encoding))


def test_file_name_becomes_table_name(folders):
    write(folders, "Order Items.csv", "id,qty\n1,2\n")
    assert load(folders)["Order Items.csv"]["status"] == "loaded"
    assert table(folders, "order_items").to_pylist() == [{"id": 1, "qty": 2}]


def test_unchanged_file_is_skipped(folders):
    write(folders, "a.csv", "id\n1\n")
    load(folders)
    assert load(folders)["a.csv"]["status"] == "skipped"
    assert DeltaTable(str(folders[1] / "a")).version() == 0


def test_changed_file_replaces_table_and_columns(folders):
    write(folders, "a.csv", "id\n1\n")
    load(folders)
    write(folders, "a.csv", "id,name\nx,y\n")
    assert load(folders)["a.csv"]["status"] == "loaded"
    assert table(folders, "a").to_pylist() == [{"id": "x", "name": "y"}]


def test_change_back_to_older_content_is_loaded(folders):
    for value in (1, 2, 1):
        write(folders, "a.csv", f"id\n{value}\n")
        assert load(folders)["a.csv"]["status"] == "loaded"
    assert table(folders, "a").to_pylist() == [{"id": 1}]


def test_every_result_is_logged(folders):
    write(folders, "good.csv", "id\n1\n")
    write(folders, "empty.csv", "")
    load(folders)
    load(folders)
    log = table(folders, LOG_TABLE).to_pylist()
    results = sorted((row["file_name"], row["status"]) for row in log)
    assert results == [
        ("empty.csv", "failed"),
        ("empty.csv", "failed"),
        ("good.csv", "loaded"),
        ("good.csv", "skipped"),
    ]
    assert len({row["run_id"] for row in log}) == 2


def test_broken_file_does_not_stop_the_others(folders):
    write(folders, "a_broken.xlsx", "this is not a workbook")
    write(folders, "b_good.csv", "id\n1\n")
    rows = load(folders)
    assert rows["a_broken.xlsx"]["status"] == "failed"
    assert rows["a_broken.xlsx"]["message"]
    assert rows["b_good.csv"]["status"] == "loaded"


def test_same_table_name_fails_and_keeps_the_old_table(folders):
    write(folders, "stores.csv", "id\n1\n")
    load(folders)
    write(folders, "Stores.xlsx", "any content")
    rows = load(folders)
    assert {row["status"] for row in rows.values()} == {"failed"}
    assert "Stores.xlsx, stores.csv" in rows["stores.csv"]["message"]
    assert table(folders, "stores").to_pylist() == [{"id": 1}]


@pytest.mark.parametrize("content", ["", "id,name\n"])
def test_empty_file_keeps_the_old_table(folders, content):
    write(folders, "a.csv", "id\n1\n")
    load(folders)
    write(folders, "a.csv", content)
    assert load(folders)["a.csv"]["status"] == "failed"
    assert table(folders, "a").to_pylist() == [{"id": 1}]


def test_column_names_are_cleaned(folders):
    write(folders, "a.csv", "Unit Price (EUR),Łódź\n1.5,x\n")
    load(folders)
    assert table(folders, "a").column_names == ["unit_price_eur", "lodz"]


def test_equal_column_names_after_cleaning_fail(folders):
    write(folders, "a.csv", "Unit Price,unit_price\n1,2\n")
    assert "unit_price" in load(folders)["a.csv"]["message"]


def test_csv_values_keep_their_meaning(folders):
    write(folders, "a.csv", "code;country;note\n00123;NA;\n4;PL;x\n", "utf-8-sig")
    load(folders)
    assert table(folders, "a").to_pylist() == [
        {"code": "00123", "country": "NA", "note": None},
        {"code": "4", "country": "PL", "note": "x"},
    ]


def test_rows_longer_than_the_header_fail(folders):
    write(folders, "a.csv", "id,name\n1,x,extra\n2,y,extra\n")
    assert load(folders)["a.csv"]["status"] == "failed"


def test_excel_types(folders):
    df = pd.DataFrame(
        {
            "day": pd.to_datetime(["2026-01-31", None]),
            "mixed": [1, "a"],
            "count": [1, None],
            "blank": [None, None],
        }
    )
    df.to_excel(folders[0] / "a.xlsx", index=False)
    row = load(folders)["a.xlsx"]
    assert row["status"] == "loaded", row
    result = table(folders, "a")
    assert result.schema.field("day").type.tz == "UTC"
    assert result.column("day").to_pylist()[0].isoformat() == "2026-01-31T00:00:00+00:00"
    assert result.column("mixed").to_pylist() == ["1", "a"]
    assert result.column("count").to_pylist() == [1, None]
    assert result.column("blank").to_pylist() == [None, None]


def test_reserved_and_unsupported_files_fail(folders):
    write(folders, f"{LOG_TABLE}.csv", "id\n1\n")
    write(folders, "notes.txt", "hello")
    write(folders, "~$open.xlsx", "Excel lock file")
    rows = load(folders)
    assert "not permitted" in rows[f"{LOG_TABLE}.csv"]["message"]
    assert "not supported" in rows["notes.txt"]["message"]
    assert "~$open.xlsx" not in rows


def test_name_without_letters_or_digits_fails(folders):
    write(folders, "---.csv", "id\n1\n")
    write(folders, "a.csv", "%,id\n1,2\n")
    assert {row["status"] for row in load(folders).values()} == {"failed"}


def test_last_cell_loads_the_sample_data_and_reports_bad_files(tmp_path, capsys):
    scope = start_notebook(ROOT / "sample_data", tmp_path)
    with pytest.raises(RuntimeError, match="broken.xlsx, stores.csv, stores.xlsx"):
        exec(RUN, scope)
    assert {row["file_name"]: row["status"] for row in scope["log"]} == {
        "broken.xlsx": "failed",
        "customers.csv": "loaded",
        "products.xlsx": "loaded",
        "stores.csv": "failed",
        "stores.xlsx": "failed",
    }
    assert "loaded   customers.csv" in capsys.readouterr().out
