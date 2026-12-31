import csv
import getopt
import sys
import tempfile
from pathlib import Path

import db
import raw_store
from context import DraftClassContext

VALID_RANKING_METHODS = ("draft_class", "potential", "overall")

# Columns without which the ranking pipeline can't produce anything meaningful.
REQUIRED_HEADERS = ("ID", "POS", "Name")


class DatasetFormatError(ValueError):
    """The uploaded file isn't a usable OOTP scouting export."""


def create_csv(file_path, draft_class_path):
    """Parse an OOTP HTML scouting report into the dataset CSV shape."""
    # Imported here so the web server doesn't load them at startup.
    import pandas as pd
    from bs4 import BeautifulSoup

    header = []
    data = []
    soup = BeautifulSoup(open(file_path), "html.parser")
    table = soup.find_all("table")[0].find_all("tr")[1].find("table")
    header_row = table.find("tr")

    for th in header_row.find_all("th"):
        try:
            header.append(th.get_text())
        except Exception:
            continue

    for table_row in table.find_all("tr")[1:]:
        row_data = []
        for td in table_row.find_all("td"):
            try:
                row_data.append(td.get_text())
            except Exception:
                continue
        data.append([cell.strip() for cell in row_data])

    pd.DataFrame(data=data, columns=header).to_csv(draft_class_path)


def _looks_like_html(path) -> bool:
    with open(path, "rb") as f:
        head = f.read(4096).lstrip().lower()
    return head.startswith(b"<") or b"<table" in head or b"<html" in head


def _validate_header(header) -> None:
    present = {h.strip() for h in header}
    missing = [h for h in REQUIRED_HEADERS if h not in present]
    if missing:
        raise DatasetFormatError(
            "The upload is missing required column(s): "
            + ", ".join(missing)
            + ". Use an OOTP player/scouting export that includes the ratings grid."
        )


def store_dataset(ctx, csv_path, ranking_method=None, validate=False) -> None:
    """Make a CSV the class's dataset: its rows and the class row's new data
    version commit together, or a bad file changes nothing."""
    with open(csv_path, newline="") as f:
        reader = csv.reader(f)
        header, rows = next(reader, []), list(reader)
    if validate:
        _validate_header(raw_store.normalise_header(header))
    with db.transaction():
        ctx.register(ranking_method)
        raw_store.save_class(ctx.name, header, rows)


def create_dataset_from_upload(name, upload_path, ranking_method="draft_class"):
    """Store an uploaded file - either an OOTP HTML report or an
    already-converted CSV - as the class's dataset."""
    if ranking_method not in VALID_RANKING_METHODS:
        raise ValueError(f"Unknown ranking_method: {ranking_method!r}")

    ctx = DraftClassContext(name)
    ctx.ensure_dirs()
    with tempfile.TemporaryDirectory() as tmp:
        if _looks_like_html(upload_path):
            converted = Path(tmp) / "dataset.csv"
            try:
                create_csv(upload_path, str(converted))
            except (IndexError, AttributeError, ValueError) as exc:
                raise DatasetFormatError(
                    "Could not parse this HTML file as an OOTP scouting report. "
                    "Export the draft class as an HTML report (or upload the "
                    "converted CSV)."
                ) from exc
            upload_path = converted
        store_dataset(ctx, upload_path, ranking_method, validate=True)
    return ctx


def create_dataset(file_path, class_name):
    """Legacy CLI helper: HTML file -> dataset + default config."""
    ctx = DraftClassContext(class_name)
    ctx.ensure_dirs()
    existed = ctx.exists()
    with tempfile.TemporaryDirectory() as tmp:
        converted = Path(tmp) / "dataset.csv"
        create_csv(file_path, str(converted))
        store_dataset(ctx, converted)
    print(f"{'Updated' if existed else 'Created'} class {class_name}.")
    print(f"Set DRAFT_CLASS_NAME = {class_name!r} in constants.py to process it.")
    print("Change its ranking method with update_config.py -r <method>.")


if __name__ == "__main__":
    class_name = None
    file_name = None
    try:
        opts, args = getopt.getopt(sys.argv[1:], "f:c:")
    except getopt.GetoptError:
        print("Invalid Option!")
        sys.exit(2)
    for opt, arg in opts:
        if opt == "-f":
            file_name = arg
        if opt == "-c":
            class_name = arg
    if class_name is None:
        print("Class name (-c) not specified.")
        sys.exit(2)
    if file_name is None:
        print("File name (-f) not specified.")
        sys.exit(2)

    file_name = file_name.replace("%20", " ")
    create_dataset(file_name, class_name)
