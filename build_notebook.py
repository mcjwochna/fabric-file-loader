"""Build fabric_file_loader.ipynb from file_loader.py. Run it after each code change."""

import json
from pathlib import Path

ROOT = Path(__file__).parent
NOTEBOOK = ROOT / "fabric_file_loader.ipynb"

INTRO = """# Fabric file loader

Use a **Python** notebook, not PySpark. Attach a default Lakehouse with schemas and upload your files to `Files/inbox`. Then run all cells."""

INSTALL = '%pip install -q "deltalake>=1.7,<2" "openpyxl>=3.1"'

SETTINGS = """files_dir = "/lakehouse/default/Files/inbox"
schema = "dbo\""""

RUN = """import notebookutils

context = notebookutils.runtime.context
workspace_id = context["defaultLakehouseWorkspaceId"]
lakehouse_id = context["defaultLakehouseId"]

rows = load_folder(
    files_dir,
    f"abfss://{workspace_id}@onelake.dfs.fabric.microsoft.com/{lakehouse_id}/Tables/{schema}",
    storage_options={
        "bearer_token": notebookutils.credentials.getToken("storage"),
        "use_fabric_endpoint": "true",
    },
)
print(format_rows(rows))

# The good files are already loaded. The error makes a scheduled run show as failed.
failed = [row["file_name"] for row in rows if row["status"] == "failed"]
if failed:
    raise RuntimeError(f"Files not loaded: {', '.join(failed)}")"""


def loader_code():
    source = (ROOT / "file_loader.py").read_text(encoding="utf-8")
    # The command-line part has no use in a notebook.
    return source.split("\n\ndef main():")[0].rstrip()


def cell(kind, source):
    result = {"cell_type": kind, "metadata": {}, "source": source.splitlines(keepends=True)}
    if kind == "code":
        result.update(execution_count=None, outputs=[])
    return result


def build():
    cells = [cell("markdown", INTRO)]
    cells += [cell("code", s) for s in (INSTALL, SETTINGS, loader_code(), RUN)]
    notebook = {
        "cells": cells,
        "metadata": {
            "kernelspec": {"display_name": "Jupyter", "language": "python", "name": "jupyter"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 2,
    }
    return json.dumps(notebook, indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    NOTEBOOK.write_text(build(), encoding="utf-8", newline="\n")
