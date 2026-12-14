"""Parameters of the diagnostic tool, with defaults, units, status and Czech help.

Status of each default value (written into every output):
  * "provizorní"  = a starting value proposed for this tool (Stage 1 design,
                    decision D8). NOT a validated scientific constant: judge it on
                    your own data and change it in the input workbook.
  * "existující"  = taken over unchanged from the main application.
No default below is justified by a publication; where a value is derived from a
simple argument, the argument is in the comment next to it.

Peak detection, integration, spectrum extraction and similarity weights are NOT
defined here: the tool uses the main application's AnalysisParams (same defaults,
same functions), so the diagnostic sees exactly the peaks production sees.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

PROVISIONAL = "provizorní"
EXISTING = "existující"


@dataclass(frozen=True)
class DiagParamInfo:
    """Description of one diagnostic parameter for the input workbook and outputs."""

    key: str
    label: str
    unit: str
    help: str
    group: str
    kind: str = "float"        # float | int | bool | floats
    status: str = PROVISIONAL
    minimum: float | None = None
    maximum: float | None = None


@dataclass
class DiagnosticParams:
    """Values of the diagnostic parameters. Defaults: see comments (all provisional)."""

    # ---- Internal standard (IS) ----
    # Search window around the IS reference RT [min]. 0.30 = three times the largest
    # drift seen so far (> 0.1 min), so a real shift stays well inside the window.
    is_search_min: float = 0.30
    # Minimum spectral similarity of an accepted IS match (0-1).
    is_min_similarity: float = 0.85
    # The best candidate must beat the second best by at least this similarity.
    is_min_margin: float = 0.10
    # The approximate IS RT typed by the user snaps to a detected reference peak
    # within this distance [min].
    is_snap_min: float = 0.10

    # ---- Landmarks ----
    # Search window around each reference peak [min] (same reasoning as is_search_min).
    lm_search_min: float = 0.30
    # Minimum S/N of BOTH peaks of a landmark pair (2x the production detection limit 10).
    lm_min_snr: float = 20.0
    # Minimum spectral similarity of a landmark pair (mandatory criterion).
    lm_min_similarity: float = 0.90
    # Uniqueness: the assigned partner must beat every competitor by this similarity.
    lm_min_margin: float = 0.10
    # A reference peak is NOT eligible when another reference peak inside the search
    # window has a spectrum at least this similar (e.g. siloxanes, homologues).
    lm_self_similarity: float = 0.80
    # Local consistency check: number of nearest landmarks compared with.
    lm_neighbours: int = 4
    # ... flag as "suspect" when |dRT - median of neighbours| > k x robust SD.
    lm_suspect_k: float = 3.0
    # ... lower limit of the robust SD [min] (about one scan at 0.35 s/scan), so that
    # identical neighbours (SD = 0) do not flag scan-level noise.
    lm_suspect_floor_min: float = 0.006
    # A corrected RT typed by the user snaps to a detected peak within this distance [min].
    manual_snap_min: float = 0.02

    # ---- Correction models ----
    model_c_min_landmarks: int = 3
    model_d_min_landmarks: int = 4
    # Landmarks must span at least this % of the evaluated RT range for model D.
    model_d_min_span_pct: float = 50.0
    model_e_min_landmarks: int = 5
    # No gap between neighbouring landmarks larger than this % of the RT range (model E).
    model_e_max_gap_pct: float = 25.0
    # RT error brackets for "number of peaks within tolerance" [min]; 0.04 = the
    # production alignment tolerance, 0.02 and 0.08 = half and double of it.
    rt_error_brackets: list = field(default_factory=lambda: [0.02, 0.04, 0.08])

    # ---- Spectral purity indicators ----
    # Number of the most intense ions used for the ion-apex spread.
    purity_ion_count: int = 5
    # ... only ions at least this % of the base ion (weaker ions have noisy apexes).
    purity_ion_min_pct: float = 10.0
    # "Possible coelution" flag when ANY indicator crosses its limit (flag only):
    # front-to-tail similarity below this value ...
    purity_min_front_tail: float = 0.90
    # ... or main-ion apexes spread over more than this many scans (2 scans ~ 0.7 s
    # at 0.35 s/scan: more than the apex jitter of a pure peak's ions) ...
    purity_max_ion_spread: float = 2.0
    # ... or a valley to a touching neighbour higher than this fraction of the smaller apex.
    purity_max_valley: float = 0.30

    # ---- Existing alignment: order sensitivity ----
    n_permutations: int = 20
    random_seed: int = 20261214
    # Uniform height factor per run, drawn log-uniformly between these limits.
    run_factor_low: float = 0.5
    run_factor_high: float = 2.0
    # Independent height factor per peak (compound-specific treatment effects).
    peak_factor_low: float = 0.25
    peak_factor_high: float = 4.0
    # Repetitions of each random height perturbation.
    n_height_draws: int = 10
    # Complementary cluster pairs closer than this [min] are checked for a
    # similarity just below the production threshold ...
    pair_rt_max: float = 0.10
    # ... down to this similarity.
    pair_similarity_low: float = 0.50

    # ---- Outputs ----
    save_svg: bool = False
    max_mirror_plots: int = 40

    def to_dict(self) -> dict[str, Any]:
        """Plain dict of all values (for outputs)."""
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict[str, Any], rejected: list[str] | None = None) -> "DiagnosticParams":
        """Build from user input; an invalid value keeps the default and is reported."""
        params = cls()
        rejected = rejected if rejected is not None else []
        for info in DIAG_PARAMETERS:
            if info.key not in data or data[info.key] in (None, ""):
                continue
            try:
                value = convert(info, data[info.key])
            except (TypeError, ValueError):
                rejected.append(f"{info.label}: {data[info.key]!r}")
                continue
            numbers = value if isinstance(value, list) else [value]
            out_of_range = any(
                isinstance(v, (int, float)) and not isinstance(v, bool) and (
                    (info.minimum is not None and v < info.minimum) or
                    (info.maximum is not None and v > info.maximum)) for v in numbers)
            if out_of_range:
                rejected.append(f"{info.label}: {data[info.key]!r} (mimo rozsah)")
                continue
            setattr(params, info.key, value)
        return params


def convert(info: DiagParamInfo, value: Any) -> Any:
    """Convert a raw value (number or Czech/English text) to the parameter's type."""
    if info.kind == "bool":
        if isinstance(value, str):
            text = value.strip().lower()
            if text in ("1", "true", "ano", "a", "yes"):
                return True
            if text in ("0", "false", "ne", "n", "no"):
                return False
            raise ValueError("not a yes/no value")
        return bool(value)
    if info.kind == "floats":
        items = value if isinstance(value, (list, tuple)) else \
            str(value).replace(";", " ").replace(" ,", " ").split()
        # Czech decimal commas inside a list: "0,02 0,04" -> 0.02 0.04
        return sorted(float(str(x).replace(",", ".")) for x in items)
    number = float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)
    if number != number:  # NaN
        raise ValueError("NaN")
    return int(round(number)) if info.kind == "int" else number


# This is the list the input workbook's parameter sheet is built from.
DIAG_PARAMETERS: list[DiagParamInfo] = [
    DiagParamInfo("is_search_min", "IS: okno hledání ±", "min",
                  "Jak daleko od RT vnitřního standardu v referenci se hledá v ostatních záznamech. "
                  "Musí být větší než největší očekávaný posun.", "Vnitřní standard", minimum=0.01),
    DiagParamInfo("is_min_similarity", "IS: min. shoda spektra", "0–1",
                  "Nižší shoda = IS se automaticky nepřijme (jde do ruční kontroly).", "Vnitřní standard",
                  minimum=0, maximum=1),
    DiagParamInfo("is_min_margin", "IS: min. náskok před 2. kandidátem", "0–1",
                  "Když má druhý kandidát v okně skoro stejnou shodu, je IS „nejednoznačný“.",
                  "Vnitřní standard", minimum=0, maximum=1),
    DiagParamInfo("is_snap_min", "IS: přichycení zadaného RT", "min",
                  "Zadané přibližné RT IS se přiřadí nejbližšímu nalezenému píku v referenci do této vzdálenosti.",
                  "Vnitřní standard", minimum=0.001),
    DiagParamInfo("lm_search_min", "Orientační body: okno hledání ±", "min",
                  "RT slouží jen jako hranice hledání, ne jako kritérium shody.", "Orientační body", minimum=0.01),
    DiagParamInfo("lm_min_snr", "Orientační body: min. S/N", "S/N",
                  "Povinné kritérium pro oba píky dvojice.", "Orientační body", minimum=0),
    DiagParamInfo("lm_min_similarity", "Orientační body: min. shoda spektra", "0–1",
                  "Povinné kritérium. Dvojice pod prahem se do přiřazení vůbec nedostane.", "Orientační body",
                  minimum=0, maximum=1),
    DiagParamInfo("lm_min_margin", "Orientační body: min. náskok před konkurentem", "0–1",
                  "Když konkurenční pík v okně má podobnou shodu, dvojice je „nejistá“.", "Orientační body",
                  minimum=0, maximum=1),
    DiagParamInfo("lm_self_similarity", "Orientační body: vyloučit podobná spektra v referenci", "0–1",
                  "Pík reference se nepoužije, když je v okně jiný pík reference s takto podobným spektrem "
                  "(siloxany, homologické řady).", "Orientační body", minimum=0, maximum=1),
    DiagParamInfo("lm_neighbours", "Kontrola souladu: počet sousedů", "", "", "Orientační body",
                  kind="int", minimum=2),
    DiagParamInfo("lm_suspect_k", "Kontrola souladu: násobek robustní SD", "×",
                  "Bod se označí jako „podezřelý“ (neodstraní se), když se jeho ΔRT liší od sousedů víc.",
                  "Orientační body", minimum=0.5),
    DiagParamInfo("lm_suspect_floor_min", "Kontrola souladu: min. SD", "min",
                  "Dolní mez robustní SD (asi 1 sken).", "Orientační body", minimum=0),
    DiagParamInfo("manual_snap_min", "Ruční RT: přichycení k píku", "min",
                  "Ručně zadané RT (oprava, ruční integrace) se přiřadí nejbližšímu nalezenému píku do této vzdálenosti.",
                  "Orientační body", minimum=0.001),
    DiagParamInfo("model_c_min_landmarks", "Model C: min. počet bodů", "", "", "Modely korekce",
                  kind="int", minimum=1),
    DiagParamInfo("model_d_min_landmarks", "Model D: min. počet bodů", "", "", "Modely korekce",
                  kind="int", minimum=3),
    DiagParamInfo("model_d_min_span_pct", "Model D: min. rozpětí bodů", "% rozsahu RT", "", "Modely korekce",
                  minimum=0, maximum=100),
    DiagParamInfo("model_e_min_landmarks", "Model E: min. počet bodů", "", "", "Modely korekce",
                  kind="int", minimum=3),
    DiagParamInfo("model_e_max_gap_pct", "Model E: max. mezera mezi body", "% rozsahu RT", "", "Modely korekce",
                  minimum=1, maximum=100),
    DiagParamInfo("rt_error_brackets", "Hranice chyby RT", "min",
                  "Pro počty bodů s chybou do dané meze, např. 0,02 0,04 0,08.", "Modely korekce",
                  kind="floats", minimum=0),
    DiagParamInfo("purity_ion_count", "Čistota píku: počet iontů", "", "", "Čistota píku", kind="int", minimum=2),
    DiagParamInfo("purity_ion_min_pct", "Čistota píku: min. intenzita iontu", "% základního", "",
                  "Čistota píku", minimum=0, maximum=100),
    DiagParamInfo("purity_min_front_tail", "Možná koeluce: min. shoda náběh/sestup", "0–1",
                  "Spektrum v polovině výšky na náběhu a na sestupu píku. Čistý pík ≈ 1.", "Čistota píku",
                  minimum=0, maximum=1),
    DiagParamInfo("purity_max_ion_spread", "Možná koeluce: max. rozptyl vrcholů iontů", "skenů", "",
                  "Čistota píku", minimum=0),
    DiagParamInfo("purity_max_valley", "Možná koeluce: max. údolí k sousedovi", "podíl výšky",
                  "Výška údolí k dotýkajícímu se sousednímu píku / menší z obou vrcholů.", "Čistota píku",
                  minimum=0, maximum=1),
    DiagParamInfo("n_permutations", "Pořadí souborů: počet náhodných permutací", "", "", "Citlivost zarovnání",
                  kind="int", minimum=0),
    DiagParamInfo("random_seed", "Počáteční hodnota náhody (seed)", "",
                  "Stejný seed = stejné náhodné permutace a výšky (opakovatelnost).", "Citlivost zarovnání",
                  kind="int", minimum=0),
    DiagParamInfo("run_factor_low", "Výšky po záznamech: min. faktor", "×", "", "Citlivost zarovnání",
                  minimum=0.001),
    DiagParamInfo("run_factor_high", "Výšky po záznamech: max. faktor", "×", "", "Citlivost zarovnání",
                  minimum=0.001),
    DiagParamInfo("peak_factor_low", "Výšky po píkách: min. faktor", "×",
                  "Nezávislá změna výšky každého píku (látkově specifický vliv ošetření).", "Citlivost zarovnání",
                  minimum=0.001),
    DiagParamInfo("peak_factor_high", "Výšky po píkách: max. faktor", "×", "", "Citlivost zarovnání",
                  minimum=0.001),
    DiagParamInfo("n_height_draws", "Počet opakování náhodných výšek", "", "", "Citlivost zarovnání",
                  kind="int", minimum=0),
    DiagParamInfo("pair_rt_max", "Rozdělené skupiny: max. vzdálenost", "min", "", "Citlivost zarovnání",
                  minimum=0),
    DiagParamInfo("pair_similarity_low", "Rozdělené skupiny: min. shoda", "0–1", "", "Citlivost zarovnání",
                  minimum=0, maximum=1),
    DiagParamInfo("save_svg", "Ukládat obrázky i jako SVG", "ano/ne", "", "Výstupy", kind="bool"),
    DiagParamInfo("max_mirror_plots", "Max. počet zrcadlových spekter", "", "", "Výstupy", kind="int", minimum=0),
]

# This checks that every dataclass field has exactly one description (developer safety).
assert {i.key for i in DIAG_PARAMETERS} == {f.name for f in fields(DiagnosticParams)}
