"""The input workbook (diagnostika/vstup.xlsx): template, reading, and the decisions sheet.

Everything the analyst decides is stored in this one file, so an analysis can be
repeated exactly and archived together with its results.

Sheets (Czech, for the analyst):
  Návod             short instructions
  Soubory           one row per CDF file: use, reference, date, batch, sample, treatment
  Vnitřní standard  name and approximate RT (empty = no IS)
  Parametry         every parameter: value, unit, default, status, explanation
  Ruční integrace   optional: compound, file, RT, reliable correspondence (D2)
  Rozhodnutí        written by the program, decided by the analyst
"""

from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from ..analysis.params import PARAMETERS, AnalysisParams
from .matching import ACTIONS, Decision, ManualRecord
from .params import DIAG_PARAMETERS, DiagnosticParams
from .pipeline import Inputs, RunInfo

S_GUIDE, S_FILES, S_IS, S_PARAMS, S_MANUAL, S_DECISIONS = (
    "Návod", "Soubory", "Vnitřní standard", "Parametry", "Ruční integrace", "Rozhodnutí")
FILE_COLUMNS = ["Soubor", "Použít (ano/ne)", "Reference (x)", "Datum měření", "Šarže / série", "Vzorek",
                "Ošetření", "Poznámka", "Navržená reference (vyplní program)"]
PARAM_COLUMNS = ["Klíč", "Parametr", "Hodnota", "Jednotka", "Výchozí", "Stav", "Skupina", "Vysvětlení"]
MANUAL_COLUMNS = ["Látka", "Soubor", "RT [min]", "Spolehlivá korespondence (ano/ne)"]
DECISION_COLUMNS = ["Klíč", "Záznam", "Typ", "RT reference [min]", "RT vzorku – návrh [min]", "ΔRT [min]",
                    "Shoda spektra", "S/N vzorku", "Stav (program)", "Důvod", "Obrázek", "Rozhodnutí",
                    "Opravené RT vzorku [min]", "Poznámka", "Datum rozhodnutí"]
DECISION_CHOICES = ["potvrdit", "zamítnout", "není shoda", "opravit"]
# Production parameters that do not influence this tool (replicate filling, hiding rows, alkanes).
SKIPPED_ANALYSIS_KEYS = {"fill_replicates", "fill_min_snr", "fill_min_similarity", "min_area",
                         "alkane_min_molecular_ion_pct"}
HEADER_FONT = Font(bold=True)
INPUT_FILL = PatternFill("solid", fgColor="FFF7D6")   # cells the analyst fills in
CDF_SUFFIX = ".cdf"   # compared case-insensitively (.CDF, .cdf, .Cdf)

GUIDE_LINES = [
    "Diagnostika posunu RT a shody spekter – GC-MS Automat",
    "",
    "1. Zkopírujte soubory .CDF do složky diagnostika\\data (originály se nikdy nemění).",
    "2. Spusťte diagnostika.bat. Program doplní list Soubory a navrhne referenci.",
    "3. V listu Soubory vyplňte, co znáte (datum, série, vzorek, ošetření), a křížkem x označte referenci.",
    "   Bez označení se použije navržená reference (záznam s nejvyššími píky).",
    "4. V listu Vnitřní standard zadejte přibližné RT IS v referenci (prázdné = analýza bez IS).",
    "5. Spusťte diagnostika.bat znovu. Výsledky jsou ve složce exporty\\diagnostika_<datum_čas>.",
    "6. V listu Rozhodnutí u nejistých řádků zvolte: potvrdit / zamítnout / není shoda / opravit.",
    "   „zamítnout“ = shoda je nejistá; „není shoda“ = jde o různé látky; „opravit“ = zadejte správné RT.",
    "7. Spusťte znovu: rozhodnutí se použijí a zapíší do výsledků.",
    "",
    "Žluté buňky vyplňujete vy. Ostatní vyplňuje program. Před spuštěním soubor uložte a zavřete.",
    "Všechny prahy v listu Parametry jsou provizorní výchozí hodnoty, ne ověřené vědecké konstanty.",
]


# ---------------------------------------------------------------- template
def create_template(path: Path, cdf_names: list[str]) -> None:
    """Create a new input workbook listing the CDF files found."""
    wb = Workbook()
    ws = wb.active
    ws.title = S_GUIDE
    for i, line in enumerate(GUIDE_LINES, start=1):
        ws.cell(row=i, column=1, value=line).font = Font(bold=(i == 1), size=13 if i == 1 else 11)
    ws.column_dimensions["A"].width = 110

    ws = wb.create_sheet(S_FILES)
    _header(ws, FILE_COLUMNS, [34, 14, 13, 14, 16, 18, 18, 24, 30])
    for name in cdf_names:
        _append_file_row(ws, name)

    ws = wb.create_sheet(S_IS)
    for r, (label, value) in enumerate([("Název", ""), ("Přibližné RT v referenci [min]", None)], start=1):
        ws.cell(row=r, column=1, value=label).font = HEADER_FONT
        cell = ws.cell(row=r, column=2, value=value)
        cell.fill = INPUT_FILL
    ws.cell(row=4, column=1, value="Prázdné RT = analýza bez vnitřního standardu. Název je jen popisek.")
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 26

    ws = wb.create_sheet(S_PARAMS)
    _header(ws, PARAM_COLUMNS, [26, 44, 12, 14, 12, 22, 22, 90])
    defaults = AnalysisParams()
    for info in PARAMETERS:
        if info.stage != "pipeline" or info.key in SKIPPED_ANALYSIS_KEYS:
            continue
        value = getattr(defaults, info.key)
        ws.append([info.key, info.label, value, info.unit, value, "existující (hlavní aplikace)",
                   f"Hlavní aplikace: {info.group}", info.help])
        ws.cell(row=ws.max_row, column=3).fill = INPUT_FILL
    dp = DiagnosticParams()
    for info in DIAG_PARAMETERS:
        value = getattr(dp, info.key)
        shown = " ".join(f"{v:g}" for v in value) if isinstance(value, list) else \
            ("ano" if value is True else "ne" if value is False else value)
        ws.append([info.key, info.label, shown, info.unit, shown, info.status, info.group, info.help])
        ws.cell(row=ws.max_row, column=3).fill = INPUT_FILL

    ws = wb.create_sheet(S_MANUAL)
    _header(ws, MANUAL_COLUMNS, [30, 34, 12, 32])
    ws.cell(row=2, column=6, value="Volitelné. Jeden řádek = jedna látka v jednom souboru. Použije se jen látka, "
                                   "která má RT i v referenci a je označena jako spolehlivá.")

    ws = wb.create_sheet(S_DECISIONS)
    _header(ws, DECISION_COLUMNS, [30, 22, 10, 12, 14, 10, 10, 10, 28, 40, 26, 14, 16, 30, 14])
    _add_decision_validation(ws)
    wb.save(path)


def _header(ws, columns: list[str], widths: list[int]) -> None:
    ws.append(columns)
    for j, width in enumerate(widths, start=1):
        cell = ws.cell(row=1, column=j)
        cell.font = HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.column_dimensions[cell.column_letter].width = width
    ws.freeze_panes = "A2"


def _append_file_row(ws, name: str) -> None:
    ws.append([name, "ano", None, None, None, None, None, None, None])
    for j in range(2, 9):
        ws.cell(row=ws.max_row, column=j).fill = INPUT_FILL


def _add_decision_validation(ws) -> None:
    dv = DataValidation(type="list", formula1='"' + ",".join(DECISION_CHOICES) + '"', allow_blank=True)
    dv.error, dv.errorTitle = "Vyberte jednu z možností v seznamu.", "Neplatné rozhodnutí"
    ws.add_data_validation(dv)
    dv.add("L2:L20000")


def add_new_files(path: Path, cdf_names: list[str]) -> list[str]:
    """Append CDF files not yet listed in the Soubory sheet; returns the added names."""
    wb = load_workbook(path)
    ws = wb[S_FILES]
    listed = {str(ws.cell(row=r, column=1).value).strip() for r in range(2, ws.max_row + 1)
              if ws.cell(row=r, column=1).value}
    added = [n for n in cdf_names if n not in listed]
    for name in added:
        _append_file_row(ws, name)
    if added:
        wb.save(path)
    return added


# ---------------------------------------------------------------- reading
def read_inputs(path: Path, data_dir: Path) -> tuple[Inputs, list[str]]:
    """Read the input workbook. Returns the inputs and a list of problems (Czech)."""
    wb = load_workbook(path, data_only=True)
    problems: list[str] = []

    runs: list[RunInfo] = []
    ws = wb[S_FILES]
    for r in range(2, ws.max_row + 1):
        values = [ws.cell(row=r, column=j).value for j in range(1, 9)]
        if not values[0]:
            continue
        file_name = str(values[0]).strip()
        file_path = Path(file_name) if Path(file_name).is_absolute() else data_dir / file_name
        measured = parse_date(values[3])
        if values[3] not in (None, "") and measured is None:
            problems.append(f"Soubory, řádek {r}: datum „{values[3]}“ nerozpoznáno (použijte 12.11.2026).")
        runs.append(RunInfo(name=Path(file_name).stem, path=str(file_path), use=yes(values[1], default=True),
                            is_reference=str(values[2] or "").strip().lower() in ("x", "ano", "1", "a"),
                            measured=measured, batch=text(values[4]), sample=text(values[5]),
                            treatment=text(values[6]), note=text(values[7])))

    ws = wb[S_IS]
    is_name = text(ws["B1"].value)
    is_rt = number(ws["B2"].value)
    if ws["B2"].value not in (None, "") and not math.isfinite(is_rt):
        problems.append(f"Vnitřní standard: RT „{ws['B2'].value}“ není číslo.")

    raw: dict[str, object] = {}
    ws = wb[S_PARAMS]
    for r in range(2, ws.max_row + 1):
        key = ws.cell(row=r, column=1).value
        if key:
            raw[str(key).strip()] = ws.cell(row=r, column=3).value
    rejected: list[str] = []
    analysis_raw = {k: (str(v).replace(",", ".") if isinstance(v, str) else v) for k, v in raw.items()
                    if k in {i.key for i in PARAMETERS}}
    aparams = AnalysisParams.from_dict(analysis_raw, rejected=rejected)
    dparams = DiagnosticParams.from_dict(raw, rejected=rejected)

    manual: list[ManualRecord] = []
    ws = wb[S_MANUAL]
    for r in range(2, ws.max_row + 1):
        compound, run, rt, reliable = (ws.cell(row=r, column=j).value for j in range(1, 5))
        if not compound or not run:
            continue
        value = number(rt)
        if not math.isfinite(value):
            problems.append(f"Ruční integrace, řádek {r}: RT „{rt}“ není číslo, řádek vynechán.")
            continue
        manual.append(ManualRecord(text(compound), Path(text(run)).stem, value, yes(reliable, default=True)))

    decisions = read_decisions(wb, problems)
    inputs = Inputs(runs, is_name, is_rt, aparams, dparams, decisions, manual, rejected)
    return inputs, problems


def read_decisions(wb, problems: list[str]) -> dict[str, Decision]:
    """Decisions the analyst entered in the Rozhodnutí sheet (rows with a choice only)."""
    out: dict[str, Decision] = {}
    if S_DECISIONS not in wb.sheetnames:
        return out
    ws = wb[S_DECISIONS]
    col = {name: j + 1 for j, name in enumerate(DECISION_COLUMNS)}
    for r in range(2, ws.max_row + 1):
        key = ws.cell(row=r, column=col["Klíč"]).value
        choice = text(ws.cell(row=r, column=col["Rozhodnutí"]).value).lower()
        if not key or not choice:
            continue
        action = ACTIONS.get(choice)
        if action is None:
            problems.append(f"Rozhodnutí, řádek {r}: „{choice}“ není platná volba, vynecháno.")
            continue
        corrected = number(ws.cell(row=r, column=col["Opravené RT vzorku [min]"]).value)
        if action == "correct" and not math.isfinite(corrected):
            problems.append(f"Rozhodnutí, řádek {r}: „opravit“ bez opraveného RT, vynecháno.")
            continue
        when = ws.cell(row=r, column=col["Datum rozhodnutí"]).value
        out[str(key)] = Decision(str(key), action, number(ws.cell(row=r, column=col["RT vzorku – návrh [min]"]).value),
                                 corrected, text(ws.cell(row=r, column=col["Poznámka"]).value),
                                 # A decision used for the first time is dated today.
                                 when.date().isoformat() if isinstance(when, datetime) else
                                 (text(when) or date.today().isoformat()))
    return out


# ---------------------------------------------------------------- writing back
def write_back(path: Path, suggestion: list[tuple[str, float]], rows: list[dict]) -> None:
    """Write the reference suggestion and the decision rows into the input workbook.

    The analyst's decisions, corrected RTs, notes and dates are kept for every key.
    Rows the program no longer proposes but that carry a decision are kept at the end.
    A decision without a date gets today's date (when it was first used).
    """
    wb = load_workbook(path)
    # ---- Suggested reference (rank 1 marked) ----
    ws = wb[S_FILES]
    rank = {name: i + 1 for i, (name, _) in enumerate(suggestion)}
    for r in range(2, ws.max_row + 1):
        name = ws.cell(row=r, column=1).value
        if name:
            k = rank.get(Path(str(name)).stem)
            ws.cell(row=r, column=9, value=("navrženo (pořadí 1)" if k == 1 else f"pořadí {k}") if k else None)

    # ---- Decisions ----
    ws = wb[S_DECISIONS]
    col = {name: j + 1 for j, name in enumerate(DECISION_COLUMNS)}
    kept: dict[str, list] = {}
    for r in range(2, ws.max_row + 1):
        key = ws.cell(row=r, column=1).value
        if key:
            kept[str(key)] = [ws.cell(row=r, column=j).value for j in range(1, len(DECISION_COLUMNS) + 1)]
    ws.delete_rows(2, max(ws.max_row - 1, 0))
    today = date.today().isoformat()
    written = set()
    for row in rows:
        old = kept.get(row["key"])
        values = [row["key"], row["run"], row["type"], row["ref_rt"], row["sample_rt"], row["delta_rt"],
                  row["similarity"], row["snr"], row["status"], row["reason"], row["figure"], None, None, None, None]
        if old is not None:
            for name in ("Rozhodnutí", "Opravené RT vzorku [min]", "Poznámka", "Datum rozhodnutí"):
                values[col[name] - 1] = old[col[name] - 1]
            # The proposal the analyst decided on is kept, so "potvrdit" keeps meaning that pair.
            if old[col["Rozhodnutí"] - 1]:
                values[col["RT vzorku – návrh [min]"] - 1] = old[col["RT vzorku – návrh [min]"] - 1]
                if not old[col["Datum rozhodnutí"] - 1]:
                    values[col["Datum rozhodnutí"] - 1] = today
        ws.append([_clean(v) for v in values])
        written.add(row["key"])
    for key, old in kept.items():
        if key not in written and old[col["Rozhodnutí"] - 1]:
            old[col["Stav (program)"] - 1] = "už nenavrženo (rozhodnutí ponecháno)"
            ws.append(old)
    for r in range(2, ws.max_row + 1):
        for name in ("Rozhodnutí", "Opravené RT vzorku [min]", "Poznámka"):
            ws.cell(row=r, column=col[name]).fill = INPUT_FILL
        for name in ("RT reference [min]", "RT vzorku – návrh [min]", "ΔRT [min]", "Opravené RT vzorku [min]"):
            ws.cell(row=r, column=col[name]).number_format = "0.0000"
        for name in ("Shoda spektra",):
            ws.cell(row=r, column=col[name]).number_format = "0.000"
    ws.data_validations.dataValidation = []
    _add_decision_validation(ws)
    wb.save(path)


# ---------------------------------------------------------------- small parsers
def _clean(value):
    """NaN -> empty cell (missing is not zero)."""
    return None if isinstance(value, float) and not math.isfinite(value) else value


def text(value) -> str:
    return "" if value is None else str(value).strip()


def yes(value, default: bool) -> bool:
    if value in (None, ""):
        return default
    return str(value).strip().lower() in ("ano", "a", "x", "1", "true", "yes")


def number(value) -> float:
    """Number from a cell; Czech decimal comma accepted; NaN if not a number."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return math.nan


def parse_date(value) -> date | None:
    """Date from an Excel date cell or text (12.11.2026, 2026-11-12)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value in (None, ""):
        return None
    for fmt in ("%d.%m.%Y", "%d. %m. %Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    return None
