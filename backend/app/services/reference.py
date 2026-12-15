"""Reference data: TAFE plant names, notification types and the defect-category list (with clean-up of the
spellings used in the Excel register, e.g. 'Leak' / 'Leakage' / 'TAFE-LEAK' -> 'Leak')."""
import re

PLANTS = {
    "5000": "ABU Plant", "6009": "AMMAVARUPALLI", "6004": "CHAKAN", "6013": "CHENNAI", "1342": "DBR External Yard",
    "1030": "Doddaballapur Plant", "3000": "EPD - DBR Plant", "3010": "EPD - MMN Plant",
    "3030": "EPD - MMN Plant - UNIT 2", "5005": "FED Plant", "5009": "Farm Equipment Division",
    "1140": "International Business Unit", "1175": "MDU Warehouse - SBU Spare Division", "MX01": "Corporate Office",
    "MX02": "Mexico Operation", "MX03": "Mexico Spares Division", "1010": "Madurai Exports Opr-K Patti Pl",
    "1000": "Madurai Operations- K Patti Pl", "1120": "Parts Division Excise", "1125": "Parts Division Excise-New",
    "1110": "Parts Division Non Excise", "1115": "Parts Division Non Excise-New", "1190": "Parts division Exports",
    "1195": "Parts division Exports-New", "1130": "R & D Sembiam", "1121": "SBU Gurgon-WH Excise",
    "1126": "SBU Gurgon-WH Excise-New", "1111": "SBU Gurgon-WH Non Excise", "1128": "SBU Tauru-WH Excise-New",
    "1040": "Sembium Plant", "1041": "Sembium Plant - II", "1042": "TAFE Gears Division", "4000": "TAFE Gears Division",
    "1129": "TPDC - SBU Farukh Location New WH", "2000": "TPSD Plant - 1", "2020": "TPSD Plant - 2",
    "2030": "TPSD Plant - 3", "3040": "Tractors & Farm Equipment Ltd", "2031": "Tractors and Farm Equipment Ltd",
    "1045": "Tractors and Farm Equipment Ltd", "1191": "Tractors and Farm Equipment Ltd",
    "1192": "Tractors and Farm Equipment Ltd", "9000": "Turkey Operations", "9040": "Turkey Spares",
}


def plant_label(code: str | None) -> str | None:
    if not code:
        return None
    code = str(code).strip()
    name = PLANTS.get(code)
    return f"{name} - {code}" if name else code


NOTIFICATION_TYPES = {
    "A5": "Receiving Rejection - DICA", "A1": "Assembly Rejection - Line", "C1": "Assembly Rejection - Line",
    "N7": "Assembly Rework / Segregation - Line", "N8": "Assembly Rework / Segregation - Line",
    "A6": "MOS Rejection", "C5": "MOS Rejection", "CA": "Component Audit", "A2": "Machine Shop Rejection",
    "C2": "Machine Shop Rejection", "N9": "Casting Rework / Segregation - Machine shop",
}


def notification_type_label(code: str | None) -> str | None:
    if not code:
        return None
    code = code.strip().upper()
    name = NOTIFICATION_TYPES.get(code)
    return f"{name} ({code})" if name else code


# The defect categories used everywhere (TV, dashboards, AI). Order = how they are listed.
CATEGORIES = ["Leak", "Crack", "Damage", "Dimensional", "Fitment", "Aesthetic", "Paint / CED", "Profile",
              "Welding / Brazing", "Thread", "Improper application", "Operation missing", "Material", "Other"]

_RULES = [
    (r"leak", "Leak"), (r"crack", "Crack"), (r"damage|dent|nick|scratch|bend", "Damage"),
    (r"dimension|oversize|undersize|length|dia", "Dimensional"), (r"fitment|fit|assembly", "Fitment"),
    (r"aesthetic|appearance|rust|burr", "Aesthetic"), (r"paint|ced|coat|plating", "Paint / CED"),
    (r"profile", "Profile"), (r"weld|braz", "Welding / Brazing"), (r"thread", "Thread"),
    (r"improper|application", "Improper application"), (r"operation\s*miss|missing", "Operation missing"),
    (r"material", "Material"),
]


def normalize_category(raw: str | None) -> str | None:
    """'Leakage' -> 'Leak', 'Cracks' -> 'Crack', 'CED Issue' -> 'Paint / CED'. Empty / 'No Data' / numbers -> None."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not text or re.fullmatch(r"[\d\s.:-]+", text) or text.lower() in ("no data", "na", "n/a", "nil", "none"):
        return None
    low = text.lower()
    for pattern, name in _RULES:
        if re.search(pattern, low):
            return name
    return "Other"
