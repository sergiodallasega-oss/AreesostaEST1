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
    if not isinstance(lav_string, str) or not lav_string.strip():
        return "—"
    parti = [p.strip() for p in lav_string.split(",") if p.strip()]
    formattate = []
    for p in parti:
        meta = LAVORAZIONI_META.get(p.lower())
        if meta:
            formattate.append(f"{meta['emoji']} {p}")
        else:
            formattate.append(f"🛠️ {p}")
    return ", ".join(formattate)


def generate_next_report_id(df_rep: pd.DataFrame, data_report: date) -> str:
    prefix = f"REP-{data_report.strftime('%Y%m%d')}-"
    max_num = 0
    if df_rep is not None and not df_rep.empty and "ID_Report" in df_rep.columns:
        for val in df_rep["ID_Report"].dropna().astype(str):
            if val.startswith(prefix):
                tail = val[len(prefix) :]
                if tail.isdigit():
                    max_num = max(max_num, int(tail))
    return f"{prefix}{max_num + 1:03d}"


def load_geocache() -> dict:
    if os.path.exists(GEO_CACHE_FILE):
        try:
            with open(GEO_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_geocache(cache: dict) -> None:
    try:
        os.makedirs(os.path.dirname(GEO_CACHE_FILE), exist_ok=True)
        with open(GEO_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def parse_direct_coords(text: str) -> tuple[float, float] | None:
    if not isinstance(text, str):
        return None
    match = re.match(
        r"^\s*(-?\d{1,2}\.\d+)\s*[,;\s]\s*(-?\d{1,3}\.\d+)\s*$", text.strip()
    )
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def resolve_location(
    value: str, lat_col=None, lon_col=None, fallback_comune: str = ""
) -> tuple[float, float, str]:
    if pd.notna(lat_col) and pd.notna(lon_col):
        try:
            return float(lat_col), float(lon_col), "coordinate_sheet"
        except (ValueError, TypeError):
            pass

    direct = parse_direct_coords(str(value))
    if direct is not None:
        return direct[0], direct[1], "coordinate_nella_cella"

    query = str(value).strip()
    cache = load_geocache()
    norm_key = query.upper()
    if norm_key in cache:
        lat, lon = cache[norm_key]
        return float(lat), float(lon), "cache_indirizzo"

    if query:
        try:
            geolocator = Nominatim(
                user_agent="trentino_est_aree_sosta_app_v1", timeout=5
            )
            geocode = RateLimiter(geolocator.geocode, min_delay_seconds=1.0)
            search_str = (
                query
                if "italia" in query.lower()
                else f"{query}, Trentino-Alto Adige, Italia"
            )
            loc = geocode(search_str)
            if loc:
                cache[norm_key] = [loc.latitude, loc.longitude]
                save_geocache(cache)
                return float(loc.latitude), float(loc.longitude), "geocoding_indirizzo"
        except Exception:
            pass

    comune_key = fallback_comune.strip().upper() if fallback_comune else norm_key
    for k, coords in COMUNI_COORDS_FALLBACK.items():
        if k in comune_key or comune_key in k:
            return coords[0], coords[1], "fallback_comune"

    return 46.1500, 11.6000, "fallback_generico"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    dist = 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(dist * 1.25, 2)


def calculate_route_km(
    waypoints: list[tuple[float, float]],
) -> tuple[float, list[tuple[float, float]], str]:
    if len(waypoints) < 2:
        return 0.0, waypoints, "nessun_spostamento"

    coords_str = ";".join([f"{lon:.6f},{lat:.6f}" for lat, lon in waypoints])
    url = f"https://router.project-osrm.org/route/v1/driving/{coords_str}?overview=full&geometries=geojson"

    try:
        resp = requests.get(url, timeout=6)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == "Ok" and data.get("routes"):
                route = data["routes"][0]
                dist_km = round(route["distance"] / 1000.0, 2)
                geom_coords = [
                    (lat, lon) for lon, lat in route["geometry"]["coordinates"]
                ]
                return dist_km, geom_coords, "OSRM (percorso stradale)"
    except Exception:
        pass

    total_km = 0.0
    for i in range(len(waypoints) - 1):
        total_km += haversine_km(
            waypoints[i][0],
            waypoints[i][1],
            waypoints[i + 1][0],
            waypoints[i + 1][1],
        )
    return round(total_km, 2), waypoints, "Stima geodetica (offline)"


def compute_trip_km_background(
    df_aree_source: pd.DataFrame,
    selected_area_ids: list,
    sede_partenza: str,
    lat_sede_cfg=None,
    lon_sede_cfg=None,
    sede_profilo: str = "",
    rientro_sede: bool = True,
) -> tuple[float, list[tuple[float, float]], str]:
    if not selected_area_ids:
        return 0.0, [], "nessuna_area"

    if sede_partenza.strip() == sede_profilo.strip():
        lat_sede, lon_sede, _ = resolve_location(
            sede_partenza, lat_sede_cfg, lon_sede_cfg, sede_partenza
        )
    else:
        lat_sede, lon_sede, _ = resolve_location(
            sede_partenza, None, None, sede_partenza
        )

    col_id = find_col(
        df_aree_source, ["ID", "Id", "Codice"], df_aree_source.columns[0]
    )
    col_com = find_col(df_aree_source, ["Comune", "COMUNE"], "Comune")
    col_nom = find_col(df_aree_source, ["Nome", "Area", "Denominazione"], "Area")
    col_lat = find_col(df_aree_source, ["Latitudine", "Lat", "LAT"])
    col_lon = find_col(df_aree_source, ["Longitudine", "Lon", "Lng", "LON"])

    waypoints = [(lat_sede, lon_sede)]
    for aid in selected_area_ids:
        matches = df_aree_source[df_aree_source[col_id].astype(str) == str(aid)]
        if matches.empty:
            continue
        row_area = matches.iloc[0]
        com_val = str(row_area.get(col_com, "")) if col_com else ""
        nom_val = str(row_area.get(col_nom, aid)) if col_nom else str(aid)
        query_geo = f"{nom_val}, {com_val}".strip(", ")
        lat_val = row_area.get(col_lat) if col_lat else None
        lon_val = row_area.get(col_lon) if col_lon else None
        lat_a, lon_a, _ = resolve_location(query_geo, lat_val, lon_val, com_val)
        waypoints.append((lat_a, lon_a))

    if rientro_sede and len(waypoints) > 1:
        waypoints.append((lat_sede, lon_sede))

    return calculate_route_km(waypoints)


def get_zone_sheet_name(squadra: str, available_sheets: list[str]) -> str:
    s = str(squadra).strip().upper()
    candidates = {
        "C1": ["areesostaC1", "areesostac1", "AreeSostaC1"],
        "C2": ["areesostaC2", "areesostac2", "AreeSostaC2"],
        "C3": ["areesostaC3", "areesostac3", "AreeSostaC3"],
    }.get(s, [])
    for c in candidates:
        if c in available_sheets:
            return c
    for sh in available_sheets:
        if s and s.lower() in sh.lower():
            return sh
    return available_sheets[0] if available_sheets else ""


# ---------------------------------------------------------------------------
# GESTIONE STATO SESSIONE E CARICAMENTO DATI
# ---------------------------------------------------------------------------
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
if "user_info" not in st.session_state:
    st.session_state.user_info = {}
if "form_reset_counter" not in st.session_state:
    st.session_state.form_reset_counter = 0
if "flash_success_msg" not in st.session_state:
    st.session_state.flash_success_msg = ""

try:
    sheets = load_all_sheets()
except Exception as exc:
    st.error(f"Errore di connessione a Google Apps Script: {exc}")
    st.stop()

sheet_utenti_name = find_col(
    pd.DataFrame(columns=list(sheets.keys())), ["utenti", "Utenti"], "utenti"
)
df_utenti = sheets.get(sheet_utenti_name, pd.DataFrame())

if df_utenti.empty:
    st.error("Il tab 'utenti' non e' stato trovato o e' vuoto nel Google Sheet.")
    st.stop()

col_u_nome = find_col(
    df_utenti, ["Utente", "utente", "Username", "User"], df_utenti.columns[0]
)
col_u_pin = find_col(
    df_utenti,
    ["PIN", "Pin", "pin", "Password_hash", "password_hash", "Password"],
    df_utenti.columns[1] if len(df_utenti.columns) > 1 else df_utenti.columns[0],
)
col_u_sq = find_col(
    df_utenti,
    ["Squadra", "squadra", "Zona"],
    df_utenti.columns[2] if len(df_utenti.columns) > 2 else col_u_nome,
)
col_u_ruolo = find_col(
    df_utenti,
    ["Ruolo", "ruolo", "Role"],
    df_utenti.columns[3] if len(df_utenti.columns) > 3 else col_u_nome,
)
col_u_sede = find_col(df_utenti, ["Sede", "sede", "Indirizzo"])
col_u_lat = find_col(df_utenti, ["Latitudine_Sede", "Lat_Sede", "Latitudine"])
col_u_lon = find_col(df_utenti, ["Longitudine_Sede", "Lon_Sede", "Longitudine"])

# ---------------------------------------------------------------------------
# SCHERMATA DI LOGIN CON PIN
# ---------------------------------------------------------------------------
if not st.session_state.authenticated:
    st.title("🌲🏔️ Gestione Aree di Sosta — Trentino Est")
    st.subheader("🔐 Accesso Operatori e Amministrazione")

    col1, col2 = st.columns([1, 1])
    with col1:
        with st.form("login_form"):
            username =
