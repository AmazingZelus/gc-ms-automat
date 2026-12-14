"""Entry point of the diagnostic tool: started by diagnostika.bat
(or `python app/diagnostika.py` during development).

Workflow (no programming needed):
  1st start: creates diagnostika/vstup.xlsx and the folder diagnostika/data.
  Every next start: reads the workbook, analyses the CDF files in diagnostika/data,
  writes exporty/diagnostika_<date_time>/ and writes the reference suggestion and
  the decision rows back into the workbook (the analyst's decisions are kept).
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

# This makes "import gcms_automat" work when started as `python app/diagnostika.py`.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gcms_automat import APP_NAME, __version__  # noqa: E402
from gcms_automat.paths import EXPORTS_DIR, ROOT_DIR, RUNTIME_DIR  # noqa: E402

# matplotlib keeps a font cache; without this it would write into the user's home
# folder (CLAUDE.md rule 2: write only inside the application folder).
os.environ.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / "matplotlib"))

DEFAULT_DIR = ROOT_DIR / "diagnostika"


def say(text: str) -> None:
    """Print a line to the console window (characters the console cannot show are replaced)."""
    print(text, flush=True)


def open_file(path: Path) -> None:
    """Open a file in its default program (Excel, browser); ignore failures."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606 - opens the user's own file
        else:
            webbrowser.open(path.resolve().as_uri())
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnostika posunu RT a shody spekter")
    parser.add_argument("--folder", type=Path, default=DEFAULT_DIR, help="složka se vstup.xlsx a data/")
    parser.add_argument("--out", type=Path, default=EXPORTS_DIR, help="kam zapsat výsledky")
    parser.add_argument("--no-open", action="store_true", help="neotvírat soubory po dokončení")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    # These imports are slow (numpy, matplotlib); the console shows the title first.
    say(f"{APP_NAME} {__version__} – diagnostika posunu RT a shody spekter")
    from gcms_automat.analysis.cdf import read_cdf
    from gcms_automat.diagnostics.pipeline import analyse
    from gcms_automat.diagnostics.report import write_results
    from gcms_automat.diagnostics.workbook_io import (CDF_SUFFIX, add_new_files, create_template, read_inputs,
                                                     write_back)

    folder: Path = args.folder
    data_dir = folder / "data"
    input_path = folder / "vstup.xlsx"
    data_dir.mkdir(parents=True, exist_ok=True)
    cdf_names = sorted(p.name for p in data_dir.iterdir() if p.suffix.lower() == CDF_SUFFIX)

    # ---- First start: create the input workbook ----
    if not input_path.exists():
        create_template(input_path, cdf_names)
        say(f"Vytvořen vstupní sešit: {input_path}")
        if not cdf_names:
            say(f"Zkopírujte soubory .CDF do složky {data_dir} a spusťte diagnostiku znovu.")
        else:
            say(f"Nalezeno {len(cdf_names)} souborů. Vyplňte sešit (list Návod), uložte ho a spusťte znovu.")
        if not args.no_open:
            open_file(input_path)
        return 0

    # ---- Read the workbook ----
    try:
        added = add_new_files(input_path, cdf_names)
    except PermissionError:
        say("Vstupní sešit je otevřený v jiném programu. Zavřete ho v Excelu a spusťte znovu.")
        return 1
    if added:
        say(f"Do listu Soubory přidány nové soubory: {', '.join(added)}")
    inputs, problems = read_inputs(input_path, data_dir)
    for p in problems:
        say(f"Pozor: {p}")
    infos = [r for r in inputs.runs if r.use]
    missing = [r for r in infos if not Path(r.path).exists()]
    for r in missing:
        say(f"Pozor: soubor {r.path} neexistuje, vynechán.")
    infos = [r for r in infos if r not in missing]
    if len(infos) < 2:
        say("Pro diagnostiku jsou potřeba aspoň 2 soubory označené „ano“ ve sloupci Použít.")
        return 1

    # ---- Load the runs (originals are only read) ----
    runs = []
    for r in infos:
        try:
            runs.append(read_cdf(r.path, r.name))
        except Exception as exc:  # a damaged file must not stop the others
            say(f"Pozor: soubor {r.path} nelze načíst ({exc}), vynechán.")
    if len(runs) < 2:
        say("Načteny méně než 2 soubory, diagnostiku nelze provést.")
        return 1
    inputs.runs = [r for r in inputs.runs if r.name in {x.name for x in runs}] + \
                  [r for r in inputs.runs if r.name not in {x.name for x in runs}]

    # ---- Analyse and write the results ----
    started = datetime.now().astimezone()
    say(f"Analyzuji {len(runs)} záznamů…")
    res = analyse(inputs, runs, progress=say)
    out_dir = args.out / f"diagnostika_{started:%Y%m%d_%H%M%S}"
    k = 2
    while out_dir.exists():
        out_dir = args.out / f"diagnostika_{started:%Y%m%d_%H%M%S}_{k}"
        k += 1
    say("Zapisuji výsledky (sešit, obrázky, zprávu)…")
    try:
        record = write_results(res, out_dir, input_path, ROOT_DIR, started)
    except Exception:
        # A half-written folder must not look like a finished result.
        if out_dir.exists():
            out_dir.rename(out_dir.with_name(out_dir.name + "_NEDOKONCENO"))
        raise
    try:
        write_back(input_path, res.reference_ranking, record["decision_rows"])
        say("Do vstupního sešitu zapsán návrh reference a list Rozhodnutí.")
    except PermissionError:
        say("Vstupní sešit je otevřený v Excelu: list Rozhodnutí se nepodařilo zapsat. "
            "Výsledky jsou hotové; zavřete sešit a spusťte znovu.")
    for w in res.warnings:
        say(f"Upozornění: {w}")
    say(f"Hotovo. Výsledky: {out_dir}")
    if not args.no_open:
        open_file(out_dir / "zprava.html")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # show the error in the console window, do not vanish
        traceback.print_exc()
        print("\nDiagnostika skončila s chybou (popis výše). Pošlete ho prosím autorce.")
        sys.exit(1)
