"""Load every CSV and Excel file in a folder into its own Delta table."""

import argparse
import hashlib
import io
import re
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

LOG_TABLE = "file_load_log"
LOG_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("logged_at", pa.timestamp("us", tz="UTC")),
        ("file_name", pa.string()),
        ("table_name", pa.string()),
        ("status", pa.string()),
        ("row_count", pa.int64()),
        ("checksum", pa.string()),
        ("message", pa.string()),
    ]
)


def clean_name(name):
    """Turn a file or column name into lower-case letters, digits and underscores."""
    # NFKD splits "é" into "e" and an accent, but it has no rule for "ł".
    text = str(name).replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^0-9a-z]+", "_", text.lower()).strip("_")
    if not text:
        raise ValueError(f"The name {str(name)!r} has no letters or digits.")
    return text


def read_csv(content):
    text = content.decode("utf-8-sig")
    header = text.split("\n", 1)[0]
    delimiter = max(",;\t|", key=header.count)
    options = {"sep": delimiter, "keep_default_na": False, "na_values": [""]}

    raw = pd.read_csv(io.StringIO(text), dtype=str, **options)
    if not isinstance(raw.index, pd.RangeIndex):
        raise ValueError("The rows have more values than the header has columns.")

    # Codes such as 00123 lose their zeros if pandas reads them as numbers.
    codes = [c for c in raw.columns if raw[c].str.match(r"0\d", na=False).any()]
    return pd.read_csv(io.StringIO(text), dtype={c: str for c in codes}, **options)


def read_file(file_name, content):
    extension = Path(file_name).suffix.lower()
    if extension == ".csv":
        df = read_csv(content)
    elif extension == ".xlsx":
        df = pd.read_excel(
            io.BytesIO(content), engine="openpyxl", keep_default_na=False, na_values=[""]
        )
    else:
        raise ValueError("Unsupported file type. Use .csv or .xlsx.")
    if df.empty:
        raise ValueError("The file has no data rows.")
    return df


def prepare(df):
    """Make column names and types safe for a Delta table."""
    names = [clean_name(c) for c in df.columns]
    repeated = sorted(n for n, count in Counter(names).items() if count > 1)
    if repeated:
        raise ValueError(f"Columns with the same name after cleaning: {', '.join(repeated)}.")
    df = df.set_axis(names, axis=1).convert_dtypes()

    for column in df.columns:
        if isinstance(df[column].dtype, pd.DatetimeTZDtype):
            continue
        if pd.api.types.is_datetime64_any_dtype(df[column]):
            # The Fabric SQL endpoint does not list timestamps without a time zone as supported.
            df[column] = df[column].dt.tz_localize("UTC")
        elif df[column].dtype == object:
            # Delta needs one type per column. Excel allows a mix.
            df[column] = df[column].map(str, na_action="ignore").astype("string")
    return df


def join_path(folder, name):
    return f"{str(folder).rstrip('/')}/{name}"


def last_checksums(log_path, storage_options):
    """Return the checksum of the last successful load of each table."""
    if not DeltaTable.is_deltatable(log_path, storage_options):
        return {}
    log = DeltaTable(log_path, storage_options=storage_options).to_pyarrow_table(
        engine="datafusion"
    )
    loaded = [row for row in log.to_pylist() if row["status"] == "loaded"]
    loaded.sort(key=lambda row: row["logged_at"])
    return {row["table_name"]: row["checksum"] for row in loaded}


def load_folder(files_dir, tables_dir, storage_options=None):
    """Load all files, write the log table and return the log rows of this run."""
    # "~$" files are locks that Excel creates while a workbook is open.
    files = sorted(
        (p for p in Path(files_dir).iterdir()
         if p.is_file() and not p.name.startswith(("~$", "."))),
        key=lambda p: p.name,
    )
    log_path = join_path(tables_dir, LOG_TABLE)
    checksums = last_checksums(log_path, storage_options)

    owners = {}
    for file in files:
        try:
            owners.setdefault(clean_name(file.stem), []).append(file.name)
        except ValueError:
            pass  # The loop below reports the same error in the log.

    run_id = str(uuid.uuid4())
    rows = []
    for file in files:
        row = dict.fromkeys(LOG_SCHEMA.names)
        row.update(run_id=run_id, file_name=file.name)
        try:
            table = row["table_name"] = clean_name(file.stem)
            if table == LOG_TABLE:
                raise ValueError(f"The table name {LOG_TABLE} is reserved. Rename the file.")
            if len(owners[table]) > 1:
                raise ValueError(f"Same table name for: {', '.join(owners[table])}. Rename one file.")

            content = file.read_bytes()
            row["checksum"] = hashlib.sha256(content).hexdigest()
            table_path = join_path(tables_dir, table)
            if checksums.get(table) == row["checksum"] and DeltaTable.is_deltatable(
                table_path, storage_options
            ):
                row["status"] = "skipped"
            else:
                df = prepare(read_file(file.name, content))
                write_deltalake(
                    table_path,
                    pa.Table.from_pandas(df, preserve_index=False),
                    mode="overwrite",
                    schema_mode="overwrite",
                    storage_options=storage_options,
                )
                row.update(status="loaded", row_count=len(df))
        except Exception as error:  # One bad file must not stop the other files.
            row.update(status="failed", message=f"{type(error).__name__}: {error}")
        row["logged_at"] = datetime.now(timezone.utc)
        rows.append(row)

    if rows:
        write_deltalake(
            log_path,
            pa.Table.from_pylist(rows, schema=LOG_SCHEMA),
            mode="append",
            storage_options=storage_options,
        )
    return rows


def format_rows(rows):
    lines = [f"{'STATUS':<8} {'ROWS':>5}  {'FILE':<16} DETAILS"]
    for row in rows:
        count = "" if row["row_count"] is None else row["row_count"]
        details = row["message"] or f"table: {row['table_name']}"
        lines.append(f"{row['status']:<8} {count:>5}  {row['file_name']:<16} {details}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files_dir", help="folder with .csv and .xlsx files")
    parser.add_argument("tables_dir", help="folder for the Delta tables")
    args = parser.parse_args()
    rows = load_folder(args.files_dir, args.tables_dir)
    print(format_rows(rows))
    return 1 if any(row["status"] == "failed" for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
