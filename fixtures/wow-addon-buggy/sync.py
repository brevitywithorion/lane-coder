"""Companion script that regenerates SampleAddon data from a local CSV export."""

import csv
from pathlib import Path

OUTPUT_PATH = 'WTF/Account/SavedVariables/SampleAddon.lua'
SOURCE_CSV = Path("export.csv")


def render(rows):
    lines = ["SampleAddonData = {"]
    for row in rows:
        lines.append(f'    ["{row["key"]}"] = {row["value"]},')
    lines.append("}")
    return "\n".join(lines) + "\n"


def main():
    rows = []
    if SOURCE_CSV.exists():
        with SOURCE_CSV.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    Path(OUTPUT_PATH).write_text(render(rows), encoding="utf-8")


if __name__ == "__main__":
    main()
