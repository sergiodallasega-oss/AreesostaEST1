import hashlib
import json
import math
import os
import re
from datetime import date, datetime
from io import BytesIO

import folium
from geopy.extra.rate_limiter import RateLimiter
from geopy.geocoders import Nominatim
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

# ---------------------------------------------------------------------------
# CONFIGURAZIONE PAGINA E COSTANTI
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Report Giornaliero Aree di Sosta — Trentino Est",
    page_icon="🌲",
    layout="wide",
)

GEO_CACHE_FILE = os.path.join("data", "geocache.json")
ASSETS_DIR = "assets"
REPORT_SHEET_NAME = "report"

REPORT_COLUMNS = [
    "ID_Report",
    "Data",
    "Utente",
    "Squadra",
    "Sede_Partenza",
    "ID_Area",
    "Comune",
    "Nome_Area",
    "Lavorazioni",
    "Note",
    "Ordine_Visita",
    "Km_Giornalieri_Totali",
    "Rientro_In_Sede",
    "Timestamp_Invio",
]

LAVORAZIONI_DISPONIBILI = [
    "taglio erba",
    "controllo-rifiuti",
    "manutenzione arredi",
    "manutenzione staccionate",
    "spazzamento foglie",
]

LAVORAZIONI_META = {
    "taglio erba": {
        "emoji": "🌱",
        "label": "🌱 Taglio erba",
        "icon": os.path.join(ASSETS_DIR, "taglio_erba.svg"),
    },
    "controllo-rifiuti": {
        "emoji": "♻️",
        "label": "♻️ Controllo-rifiuti",
        "icon": os.path.join(ASSETS_DIR, "controllo_rifiuti.svg"),
    },
    "manutenzione arredi": {
        "emoji": "🪑",
        "label": "🪑 Manutenzione arredi",
        "icon": os.path.join(ASSETS_DIR, "manutenzione_arredi.svg"),
    },
    "manutenzione staccionate": {
        "emoji": "🪵",
        "label": "🪵 Manutenzione staccionate",
        "icon": os.path.join(ASSETS_DIR, "manutenzione_staccionate.svg"),
    },
    "spazzamento foglie": {
        "emoji": "🍂",
        "label": "🍂 Spazzamento foglie",
        "icon": os.path.join(ASSETS_DIR, "spazzamento_foglie.svg"),
    },
}

COMUNI_COORDS_FALLBACK = {
    "CANAZEI": (46.4769, 11.7725),
    "CASTELLO-MOLINA DI FIEMME": (46.2797, 11.4339),
    "CAVALESE": (46.2903, 11.4606),
    "MOENA": (46.3775, 11.6633),
    "PANCHIA' / ZIANO": (46.2861, 11.5644),
    "PREDAZZO": (46.3133, 11.6019),
    "SAN JAN DI FASSA": (46.4258, 11.6897),
    "SORAGA": (46.3958, 11.6675),
    "TESERO": (46.2897, 11.5117),
    "VILLE DI FIEMME": (46.3025, 11.4839),
    "VIGO DI FASSA": (46.4189, 11.6744),
    "CAPRIANA": (46.2619, 11.3364),
    "ZIANO": (46.2861, 11.5644),
    "MASI DI CAVALESE": (46.2825, 11.4647),
    "CANAL SAN BOVO": (46.1564, 11.7336),
    "IMER": (46.1503, 11.7944),
    "MEZZANO": (46.1558, 11.8092),
    "TRANSACQUA": (46.1764, 11.8306),
    "TONADICO": (46.1825, 11.8414),
    "SIROR": (46.1869, 11.8297),
    "SAGRON MIS": (46.1961, 11.9436),
    "PRIMIERO SAN MARTINO DI CASTROZZA": (46.1772, 11.8297),
    "BIENO": (46.0825, 11.5572),
    "BORGO VALSUGANA": (46.0522, 11.4553),
    "CASTEL IVANO": (46.0683, 11.5214),
    "CASTELLO TESINO": (46.0647, 11.6336),
    "PIEVE TESINO": (46.0692, 11.6114),
    "RONCHI VALSUGANA": (46.0694, 11.4361),
    "SCURELLE": (46.0653, 11.5067),
    "TELVE": (46.0717, 11.4806),
    "TORCEGNO": (46.0753, 11.4508),
    "GRIGNO": (46.0172, 11.6378),
    "NOVALEDO": (46.0231, 11.3669),
}


# ---------------------------------------------------------------------------
# CONNESSIONE TRAMITE GOOGLE APPS SCRIPT
# ---------------------------------------------------------------------------
def _get_apps_script_config() -> tuple[str, str]:
    cfg = st.secrets.get("apps_script", {})
    webhook_url = str(cfg.get("webhook_url", "")).strip()
    token = str(cfg.get("token", "")).strip()
    if not webhook_url:
        raise RuntimeError(
            "Manca 'apps_script.webhook_url' nei Secrets di Streamlit."
        )
    return webhook_url, token


def _parse_json_response(resp: requests.Response) -> dict:
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(
            f"Risposta non JSON da Apps Script (verifica permessi 'Chiunque'): {resp.text[:250]}"
        ) from exc
    if not data.get("ok"):
        raise RuntimeError(f"Errore Apps Script: {data.get('error', 'sconosciuto')}")
    return data


@st.cache_data(ttl=120)
def load_all_sheets() -> dict[str, pd.DataFrame]:
    webhook_url, token = _get_apps_script_config()
    resp = requests.get(
        webhook_url,
        params={"token": token},
        timeout=25,
        allow_redirects=True,
    )
    data = _parse_json_response(resp)
    raw_sheets = data.get("sheets", {})

    sheets: dict[str, pd.DataFrame] = {}
    for sheet_name, values in raw_sheets.items():
        if not values or not isinstance(values, list):
            sheets[sheet_name] = pd.DataFrame()
            continue
        headers = values[0]
        rows = values[1:]
        df = pd.DataFrame(rows, columns=headers)
        df.replace("", pd.NA, inplace=True)
        for col in [
            "ID",
            "ID_originale",
            "Latitudine",
            "Longitudine",
            "Ordine_Visita",
            "Km_Giornalieri_Totali",
        ]:
            if col in df.columns:
                converted = pd.to_numeric(df[col], errors="coerce")
                df[col] = converted.where(converted.notna(), df[col])
        sheets[sheet_name] = df

    if REPORT_SHEET_NAME not in sheets:
        sheets[REPORT_SHEET_NAME] = pd.DataFrame(columns=REPORT_COLUMNS)

    return sheets


def append_report_rows_to_sheet(nuove_righe: list[dict]) -> None:
    webhook_url, token = _get_apps_script_config()
    rows_payload = [
        [
            str(riga.get(col, "")) if riga.get(col) is not None else ""
            for col in REPORT_COLUMNS
        ]
        for riga in nuove_righe
    ]
    payload = {
        "action": "append_report",
        "token": token,
        "headers": REPORT_COLUMNS,
        "rows": rows_payload,
    }
    resp = requests.post(webhook_url, json=payload, timeout=25, allow_redirects=True)
    _parse_json_response(resp)
    load_all_sheets.clear()


def overwrite_worksheet_df(sheet_name: str, df: pd.DataFrame) -> None:
    webhook_url, token = _get_apps_script_config()
    df_clean = df.fillna("")
    payload_rows = [df_clean.columns.tolist()] + df_clean.astype(str).values.tolist()
    payload = {
        "action": "overwrite_sheet",
        "token": token,
        "sheet_name": sheet_name,
        "rows": payload_rows,
    }
    resp = requests.post(webhook_url, json=payload, timeout=25, allow_redirects=True)
    _parse_json_response(resp)
    load_all_sheets.clear()


def export_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
    return output.getvalue()


# ---------------------------------------------------------------------------
# FUNZIONI DI SUPPORTO E VERIFICA PIN
# ---------------------------------------------------------------------------
def find_col(
    df: pd.DataFrame, candidates: list[str], default: str | None = None
) -> str | None:
    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        c_low = cand.strip().lower()
        if c_low in cols_lower:
            return cols_lower[c_low]
    for cand in candidates:
        c_low = cand.strip().lower()
        for orig_low, orig_col in cols_lower.items():
            if c_low in orig_low:
                return orig_col
    return default


def normalize_pin_value(val) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)) or pd.isna(val):
        return ""
    if isinstance(val, (int, float)):
        if float(val).is_integer():
            return str(int(val))
        return str(val).strip()
    s = str(val).strip()
    if re.fullmatch(r"\d+\.0", s):
        return s[:-2]
    return s


def verify_pin(plain_pin: str, stored_pin: str) -> bool:
    plain_norm = normalize_pin_value(plain_pin)
    stored_norm = normalize_pin_value(stored_pin)
    if not plain_norm or not stored_norm:
        return False
    if "$" in stored_norm:
        salt, digest = stored_norm.split("$", 1)
        check_1 = hashlib.sha256((salt + plain_norm).encode("utf-8")).hexdigest()
        check_2 = hashlib.sha256((plain_norm + salt).encode("utf-8")).hexdigest()
        return digest in (check_1, check_2)
    simple_sha = hashlib.sha256(plain_norm.encode("utf-8")).hexdigest()
    return plain_norm == stored_norm or simple_sha == stored_norm


def format_lavorazioni_con_emoji(lav_string: str) -> str:
