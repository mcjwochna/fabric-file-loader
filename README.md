# fabric-file-loader

Drop a CSV or Excel file into a folder and get a Delta table. It is built for a Microsoft Fabric Lakehouse, and you can test the same code on a laptop.

> Tested locally with 17 automated tests, and in Microsoft Fabric (trial capacity) on 28 December 2026.

## The problem

Small files, such as price lists, mappings and budgets, often arrive by hand. A separate pipeline for each file is too much work. Manual uploads leave no record of what was loaded and when.

## What it does

1. One file becomes one table. `Order Items.csv` becomes `order_items`.
2. A file that did not change is skipped. The loader compares SHA-256 checksums.
3. Every result goes to the `file_load_log` table: loaded, skipped or failed, with the reason.
4. One bad file does not stop the other files.
5. If two files would create the same table, both fail with a clear message. Nothing is overwritten.

![The load log: two files loaded, three failed](docs/load-log.jpeg)

*The log after the first run with the sample folder. Illustration, example data.*

## Try it in Fabric

1. Create an empty Lakehouse with schemas in a Fabric workspace. A trial capacity is enough.
2. Create the folder `Files/inbox` and upload the files from `sample_data`. You can also copy them with OneLake file explorer.
3. Import `fabric_file_loader.ipynb` into the workspace.
4. Open the notebook, select **Python** as the language (not PySpark) and attach the Lakehouse as the default.
5. Run all cells.

The sample folder contains three bad files on purpose:

```text
failed   broken.xlsx      BadZipFile: File is not a zip file
loaded   customers.csv
loaded   products.xlsx
failed   stores.csv       ValueError: These files have the same table name: stores.csv, stores.xlsx. Rename one file.
failed   stores.xlsx      ValueError: These files have the same table name: stores.csv, stores.xlsx. Rename one file.
```

The last cell then stops with an error that lists the bad files. The good tables are already saved at that point. Run the last cell again, and `customers.csv` and `products.xlsx` are `skipped`.

I ran the notebook in Fabric on 28 December 2026:

| Run | Files | Result |
|---|---|---|
| 1 | The sample folder | 2 loaded, 3 failed as shown above |
| 2 | The same files | 2 skipped, 3 failed |
| 3 | One changed file, one new file, one unchanged file, no bad files | 2 loaded, 1 skipped, the run completed without an error |

### Larger files

On the same day I tested the loader with larger synthetic files, in a Python notebook with 2 vCores. I added one cell to record time and memory. The times are from single runs:

| File | Rows | Size | Load | Next run, no change |
|---|---|---|---|---|
| CSV | 1,000,000 | 43 MB | 5.2 s | skipped in 0.4 s |
| CSV | 200,000 | 8 MB | 1.6 s | skipped in 0.2 s |
| Excel | 100,000 | 3 MB | 6.2 s | skipped in 0.2 s |

- A damaged Excel file in the same folder failed, and the other three files loaded.
- After I added one row to the largest file, only that file loaded again.
- Row counts, totals, codes with leading zeros and Polish characters matched the source files.
- The notebook used about 1 GB of memory at most.

## Try it on your laptop

You need Python 3.11 or later.

```bash
git clone https://github.com/mcjwochna/fabric-file-loader
cd fabric-file-loader
pip install -r requirements.txt pytest
python -m pytest
```

The tests run the cells of the notebook on local folders. To run the notebook itself in Jupyter, replace the code in the settings cell with:

```python
files_dir = "sample_data"
tables_dir = "output"
storage_options = None
```

## How the notebook is built

| Section | Purpose |
|---|---|
| 1. Settings | The folders and the access to OneLake |
| 2. Names | Clean table names and stop name conflicts |
| 3. Read a file | One small function for each file type |
| 4. Prepare the data | Clean column names and set types that Delta accepts |
| 5. Read and write | Delta tables and the log |
| 6. Load the files | Skip, load or log an error for each file |
| 7. Run | Load all files and show the result |

## How it treats your data

- **Names:** table and column names become lower-case letters, digits and underscores.
- **Codes:** a CSV column with values such as `00123` stays text, so the zeros stay.
- **Dates:** Excel dates are saved as UTC timestamps. Dates in CSV files stay text.
- **Mixed columns:** an Excel column with numbers and text becomes text.
- **Empty files:** a file with no data rows fails, and the old table stays.

## When to use it

- Small reference files that people maintain by hand.
- A full replacement of the table on each change is acceptable.

## When not to use it

- Large files. Each file must fit in memory.
- Data that you must append or merge.
- Files with a fixed contract. The loader accepts new and missing columns without a warning.

## Limits

- **The loader replaces a table that has the same name as a file, even if the loader did not create that table.** Use a separate Lakehouse for it.
- It reads `.csv` (UTF-8) and `.xlsx`, and only the first sheet of a workbook.
- It does not read subfolders.
- If you delete or rename a file, its old table stays.
- Do not run two loads on the same folder at the same time.

Possible next steps: append mode, more sheets, subfolders, a report of deleted files, notifications.

## License

[MIT](LICENSE)
