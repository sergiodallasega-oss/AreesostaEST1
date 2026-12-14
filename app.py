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


def find_existing_reports_for_date_and_team(
    df_rep: pd.DataFrame, data_report: date, squadra_target: str
) -> pd.DataFrame:
    if df_rep is None or df_rep.empty:
        return pd.DataFrame()
    if "Data" not in df_rep.columns or "Squadra" not in df_rep.columns:
        return pd.DataFrame()

    target_date_str = data_report.isoformat()
    target_sq = str(squadra_target).strip().upper()
    if not target_sq:
        return pd.DataFrame()

    date_series = df_rep["Data"].fillna("").astype(str).str.slice(0, 10)
    sq_series = df_rep["Squadra"].fillna("").astype(str).str.strip().str.upper()
    mask = (date_series == target_date_str) & (sq_series == target_sq)
    return df_rep[mask].copy()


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
        r"^\s*(-?\d{1,2}(?:[.,]\d+)?)\s*[,;\s/]\s*(-?\d{1,3}(?:[.,]\d+)?)\s*$",
        text.strip(),
    )
    if match:
        lat = float(match.group(1).replace(",", "."))
        lon = float(match.group(2).replace(",", "."))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def resolve_location(
    value: str, lat_col=None, lon_col=None, fallback_comune: str = ""
) -> tuple[float, float, str]:
    if pd.notna(lat_col) and pd.notna(lon_col):
        try:
            lat_f = float(str(lat_col).replace(",", ".").strip())
            lon_f = float(str(lon_col).replace(",", ".").strip())
            if -90 <= lat_f <= 90 and -180 <= lon_f <= 180:
                return lat_f, lon_f, "coordinate_sheet"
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
if "confirm_duplicate_key" not in st.session_state:
    st.session_state.confirm_duplicate_key = None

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
col_u_sede = find_col(
    df_utenti,
    ["Sede", "sede", "Sede_Partenza", "sede_partenza", "Indirizzo", "indirizzo"],
)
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
            username = st.selectbox(
                "👤 Seleziona Utente",
                options=df_utenti[col_u_nome].dropna().tolist(),
            )
            pin_inserito = st.text_input(
                "🔢 PIN",
                type="password",
                placeholder="Inserisci il tuo PIN",
            )
            submit_login = st.form_submit_button("🚀 Accedi", use_container_width=True)

            if submit_login:
                pin_pulito = normalize_pin_value(pin_inserito)
                if not pin_pulito:
                    st.warning("⚠️ Inserisci il tuo PIN per accedere.")
                else:
                    user_row = df_utenti[df_utenti[col_u_nome] == username].iloc[0]
                    if verify_pin(pin_pulito, user_row[col_u_pin]):
                        st.session_state.authenticated = True
                        st.session_state.user_info = user_row.to_dict()
                        st.session_state.flash_success_msg = ""
                        st.session_state.confirm_duplicate_key = None
                        st.rerun()
                    else:
                        st.error("❌ PIN non valido. Riprova.")
    with col2:
        st.info(
            "**📌 Guida rapida:**\n"
            "- 👤 Seleziona il tuo account e inserisci il **PIN** assegnato.\n"
            "- 🗺️ Ogni squadra visualizza le aree di sosta della propria zona.\n"
            "- 📝 Compila le lavorazioni dal menu a tendina ed invia il report nel tab `report`."
        )
    st.stop()

# ---------------------------------------------------------------------------
# UTENTE AUTENTICATO
# ---------------------------------------------------------------------------
user = st.session_state.user_info
utente_nome = str(user.get(col_u_nome, "Utente"))
squadra = str(user.get(col_u_sq, "")).strip().upper()
ruolo = str(user.get(col_u_ruolo, "")).strip().lower()
is_admin = ruolo == "admin" or squadra == "EST" or "admin" in utente_nome.lower()

raw_sede = user.get(col_u_sede) if col_u_sede else None
sede_utente = (
    str(raw_sede).strip()
    if pd.notna(raw_sede) and str(raw_sede).strip()
    else "Borgo Valsugana (TN)"
)
lat_sede_cfg = user.get(col_u_lat) if col_u_lat else None
lon_sede_cfg = user.get(col_u_lon) if col_u_lon else None

with st.sidebar:
    st.markdown(f"### 👤 {utente_nome}")
    st.markdown(f"- 🛡️ Squadra: **{squadra}**")
    st.markdown(f"- 🏷️ Ruolo: **{ruolo}**")
    st.markdown(f"- 📍 Sede di partenza: **{sede_utente}**")
    if is_admin:
        st.divider()

        if st.button("🔄 Aggiorna dati da Google Sheet", use_container_width=True):
            load_all_sheets.clear()
            st.rerun()

        excel_bytes = export_excel_bytes(sheets)
        st.download_button(
            label="📥 Scarica Backup Excel (.xlsx)",
            data=excel_bytes,
            file_name=f"aree_sosta_trentino_est_{date.today().isoformat()}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    st.divider()
    if st.button("🚪 Esci (Logout)", use_container_width=True):
        st.session_state.authenticated = False
        st.session_state.user_info = {}
        st.session_state.flash_success_msg = ""
        st.session_state.confirm_duplicate_key = None
        st.rerun()

st.title("📋🌲 Report Giornaliero Manutenzione Aree di Sosta")

zone_sheets_all = [s for s in sheets.keys() if s.lower().startswith("areesosta")]
if not zone_sheets_all:
    zone_sheets_all = [
        s for s in sheets.keys() if s not in (sheet_utenti_name, REPORT_SHEET_NAME)
    ]

if is_admin:
    zona_selezionata = st.selectbox(
        "🗺️ Seleziona Zona da visualizzare / rendicontare", zone_sheets_all
    )
else:
    zona_selezionata = get_zone_sheet_name(squadra, zone_sheets_all)
    st.caption(
        f"📍 Zona assegnata: **{zona_selezionata}** · 👷 Squadra **{squadra}** · 🏠 Sede: **{sede_utente}**"
    )

df_aree = sheets[zona_selezionata].copy()
col_a_id = find_col(df_aree, ["ID", "Id", "Codice"], df_aree.columns[0])
col_a_com = find_col(
    df_aree,
    ["Comune", "COMUNE"],
    df_aree.columns[1] if len(df_aree.columns) > 1 else df_aree.columns[0],
)
col_a_nom = find_col(
    df_aree,
    ["Nome", "Area", "Denominazione"],
    df_aree.columns[2] if len(df_aree.columns) > 2 else df_aree.columns[0],
)
col_a_lat = find_col(df_aree, ["Latitudine", "Lat", "LAT"])
col_a_lon = find_col(df_aree, ["Longitudine", "Lon", "Lng", "LON"])

df_aree[col_a_com] = (
    df_aree[col_a_com].fillna("NON SPECIFICATO").astype(str).str.strip()
)
df_aree[col_a_nom] = df_aree[col_a_nom].fillna("").astype(str).str.strip()

if is_admin:
    tab_report, tab_storico, tab_admin = st.tabs(
        [
            "📝 Nuovo Report Giornaliero",
            "📊 Storico Report & Km",
            "⚙️ Gestione Sedi & Coordinate",
        ]
    )
else:
    tab_report, tab_storico = st.tabs(
        [
            "📝 Nuovo Report Giornaliero",
            "📊 Storico Report Giornalieri",
        ]
    )
    tab_admin = None

# ---------------------------------------------------------------------------
# TAB 1: NUOVO REPORT GIORNALIERO
# ---------------------------------------------------------------------------
with tab_report:
    if st.session_state.flash_success_msg:
        st.success(st.session_state.flash_success_msg)
        st.session_state.flash_success_msg = ""

    reset_id = st.session_state.form_reset_counter
    oggi = date.today()

    if is_admin:
        col_sx, col_dx = st.columns([1.2, 1])
    else:
        col_sx = st.container()
        col_dx = None

    aree_selezionate_dati = []

    with col_sx:
        st.subheader("📅 1. Data e Dettagli Giornata")
        st.caption(
            f"📅 È possibile inserire report solo per la data odierna ({oggi.strftime('%d/%m/%Y')}) o per date passate."
        )
        if is_admin:
            c1, c2 = st.columns(2)
            with c1:
                data_report = st.date_input(
                    "🗓️ Data intervento",
                    value=oggi,
                    max_value=oggi,
                    key=f"data_report_{reset_id}",
                )
            with c2:
                sede_partenza = st.text_input(
                    "📍 Sede di partenza (indirizzo o lat, lon)",
                    value=sede_utente,
                    key=f"sede_partenza_{reset_id}",
                )
            rientro_sede = st.checkbox(
                "🔄 Includi rientro in sede nel calcolo dei Km",
                value=True,
                key=f"rientro_{reset_id}",
            )
        else:
            data_report = st.date_input(
                "🗓️ Data intervento",
                value=oggi,
                max_value=oggi,
                key=f"data_report_{reset_id}",
            )
            sede_partenza = sede_utente
            rientro_sede = True

        # Squadra effettiva di riferimento per la rendicontazione
        if is_admin:
            zona_upper = str(zona_selezionata).upper()
            if zona_upper.endswith("C1"):
                squadra_riferimento = "C1"
            elif zona_upper.endswith("C2"):
                squadra_riferimento = "C2"
            elif zona_upper.endswith("C3"):
                squadra_riferimento = "C3"
            else:
                squadra_riferimento = squadra
        else:
            squadra_riferimento = squadra

        df_rep_corrente = sheets.get(REPORT_SHEET_NAME, pd.DataFrame())
        duplicati_esistenti = find_existing_reports_for_date_and_team(
            df_rep_corrente, data_report, squadra_riferimento
        )
        chiave_duplicato_attuale = f"{data_report.isoformat()}_{squadra_riferimento}"

        if not duplicati_esistenti.empty:
            id_esistenti = (
                duplicati_esistenti["ID_Report"].dropna().astype(str).unique().tolist()
                if "ID_Report" in duplicati_esistenti.columns
                else []
            )
            st.warning(
                f"⚠️ **Attenzione:** risulta già presente un report per la squadra **`{squadra_riferimento}`** "
                f"in data **`{data_report.strftime('%d/%m/%Y')}`** "
                f"({len(duplicati_esistenti)} righe"
                + (f", ID: `{', '.join(id_esistenti)}`" if id_esistenti else "")
                + ")."
            )

        st.divider()
        st.subheader("🏡 2. Seleziona Aree per Comune e Inserisci Lavorazioni")
        comuni_ordinati = sorted(df_aree[col_a_com].unique().tolist())

        for comune in comuni_ordinati:
            df_comune = df_aree[df_aree[col_a_com] == comune].sort_values(
                by=col_a_nom
            )
            selezionate_in_comune = []

            for _, row_a in df_comune.iterrows():
                area_id = row_a[col_a_id]
                chk_key = f"chk_{reset_id}_{zona_selezionata}_{area_id}"
                if st.session_state.get(chk_key, False):
                    selezionate_in_comune.append(row_a)

            badge_count = (
                f" · ✅ {len(selezionate_in_comune)} selezionate"
                if selezionate_in_comune
                else ""
            )
            with st.expander(
                f"🏘️ **{comune}** ({len(df_comune)} aree){badge_count}",
                expanded=bool(selezionate_in_comune),
            ):
                for _, row_a in df_comune.iterrows():
                    area_id = row_a[col_a_id]
                    nome_area = row_a[col_a_nom]
                    chk_key = f"chk_{reset_id}_{zona_selezionata}_{area_id}"
                    lav_key = f"lav_{reset_id}_{zona_selezionata}_{area_id}"
                    nota_key = f"nota_{reset_id}_{zona_selezionata}_{area_id}"

                    is_checked = st.checkbox(
                        f"📍 **[{area_id}]** {nome_area}",
                        key=chk_key,
                    )

                    if is_checked:
                        col_i1, col_i2 = st.columns([1.4, 1])
                        with col_i1:
                            lav_scelte = st.multiselect(
                                "🛠️ Lavorazioni svolte",
                                options=LAVORAZIONI_DISPONIBILI,
                                format_func=lambda x: LAVORAZIONI_META[x]["label"],
                                key=lav_key,
                            )
                        with col_i2:
                            nota_val = st.text_input(
                                "📝 Note (opzionale)",
                                key=nota_key,
                                placeholder="Es. erba alta, panchina...",
                            )

                        if lav_scelte:
                            icon_cols = st.columns(len(lav_scelte))
                            for i_lav, l_code in enumerate(lav_scelte):
                                m_info = LAVORAZIONI_META[l_code]
                                with icon_cols[i_lav]:
                                    if os.path.exists(m_info["icon"]):
                                        st.image(m_info["icon"], width=28)
                                    st.caption(m_info["label"])

                        aree_selezionate_dati.append(
                            {
                                "row": row_a,
                                "lavorazioni": lav_scelte,
                                "note": nota_val,
                            }
                        )

        st.divider()

        ha_gia_confermato_duplicato = (
            st.session_state.confirm_duplicate_key == chiave_duplicato_attuale
        )
        if not duplicati_esistenti.empty and not ha_gia_confermato_duplicato:
            conferma_duplicato = st.checkbox(
                f"Confermo di voler aggiungere comunque un ulteriore report per **{squadra_riferimento}** del **{data_report.strftime('%d/%m/%Y')}**",
                key=f"conf_dup_{reset_id}_{chiave_duplicato_attuale}",
            )
            if conferma_duplicato:
                st.session_state.confirm_duplicate_key = chiave_duplicato_attuale
                ha_gia_confermato_duplicato = True

        if st.button(
            "💾 Invia Report Giornaliero", type="primary", use_container_width=True
        ):
            oggi_check = date.today()
            if data_report > oggi_check:
                st.error(
                    f"🚫 Inserimento bloccato: la data selezionata ({data_report.strftime('%d/%m/%Y')}) è nel futuro. "
                    f"Puoi inviare report solo per oggi ({oggi_check.strftime('%d/%m/%Y')}) o per giornate passate."
                )
            elif not aree_selezionate_dati:
                st.warning(
                    "⚠️ Seleziona almeno un'area di sosta prima di inviare il report."
                )
            elif not duplicati_esistenti.empty and not ha_gia_confermato_duplicato:
                st.error(
                    f"🛑 Invio bloccato: esiste già un report per la squadra **{squadra_riferimento}** "
                    f"in data **{data_report.strftime('%d/%m/%Y')}**. "
                    "Seleziona la casella di conferma qui sopra se vuoi procedere comunque."
                )
            else:
                aree_senza_lav = [
                    f"[{item['row'][col_a_id]}] {item['row'][col_a_com]} — {item['row'][col_a_nom]}"
                    for item in aree_selezionate_dati
                    if not item["lavorazioni"]
                ]
                if aree_senza_lav:
                    st.warning(
                        "⚠️ Seleziona almeno una lavorazione per: "
                        + ", ".join(aree_senza_lav)
                    )
                else:
                    selected_ids = [
                        item["row"][col_a_id] for item in aree_selezionate_dati
                    ]
                    with st.spinner(
                        "⏳ Invio al tab 'report' tramite Apps Script e calcolo percorso..."
                    ):
                        km_totali, _, _ = compute_trip_km_background(
                            df_aree_source=df_aree,
                            selected_area_ids=selected_ids,
                            sede_partenza=sede_partenza,
                            lat_sede_cfg=lat_sede_cfg,
                            lon_sede_cfg=lon_sede_cfg,
                            sede_profilo=sede_utente,
                            rientro_sede=rientro_sede,
                        )

                        df_rep = sheets.get(REPORT_SHEET_NAME, pd.DataFrame())
                        id_report = generate_next_report_id(df_rep, data_report)
                        timestamp_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                        nuove_righe = []
                        for ordine, item in enumerate(aree_selezionate_dati, start=1):
                            r_a = item["row"]
                            nuove_righe.append(
                                {
                                    "ID_Report": id_report,
                                    "Data": data_report.isoformat(),
                                    "Utente": utente_nome,
                                    "Squadra": squadra_riferimento,
                                    "Sede_Partenza": sede_partenza,
                                    "ID_Area": r_a[col_a_id],
                                    "Comune": r_a[col_a_com],
                                    "Nome_Area": r_a[col_a_nom],
                                    "Lavorazioni": ", ".join(item["lavorazioni"]),
                                    "Note": item["note"],
                                    "Ordine_Visita": ordine,
                                    "Km_Giornalieri_Totali": km_totali,
                                    "Rientro_In_Sede": "Sì" if rientro_sede else "No",
                                    "Timestamp_Invio": timestamp_now,
                                }
                            )

                        append_report_rows_to_sheet(nuove_righe)

                    st.session_state.form_reset_counter += 1
                    st.session_state.confirm_duplicate_key = None
                    st.session_state.flash_success_msg = (
                        f"✅ **CONFERMA SALVATAGGIO:** I dati sono stati salvati correttamente nel foglio Google "
                        f"(tab **`{REPORT_SHEET_NAME}`**).\n\n"
                        f"- **ID Report:** `{id_report}`\n"
                        f"- **Squadra:** `{squadra_riferimento}`\n"
                        f"- **Sede di partenza:** `{sede_partenza}`\n"
                        f"- **Data intervento:** `{data_report.strftime('%d/%m/%Y')}`\n"
                        f"- **Aree salvate:** `{len(nuove_righe)}`\n"
                        f"- **Salvato il:** `{timestamp_now}`"
                    )
                    st.rerun()

    if is_admin and col_dx is not None:
        with col_dx:
            st.subheader("🗺️ Calcolo Percorso e Km (Solo Admin)")
            if not aree_selezionate_dati:
                st.info(
                    "ℹ️ Seleziona una o più aree a sinistra per visualizzare percorso e chilometri."
                )
            else:
                if sede_partenza.strip() == sede_utente.strip():
                    lat_sede, lon_sede, src_sede = resolve_location(
                        sede_partenza, lat_sede_cfg, lon_sede_cfg, sede_partenza
                    )
                else:
                    lat_sede, lon_sede, src_sede = resolve_location(
                        sede_partenza, None, None, sede_partenza
                    )

                waypoints = [(lat_sede, lon_sede)]
                tappe_dettaglio = [
                    {
                        "Tappa": "🏠 Partenza (Sede)",
                        "Luogo": sede_partenza,
                        "Lat": lat_sede,
                        "Lon": lon_sede,
                        "Fonte": src_sede,
                    }
                ]

                for idx_t, item in enumerate(aree_selezionate_dati, start=1):
                    r_a = item["row"]
                    com_v = str(r_a.get(col_a_com, ""))
                    nom_v = str(r_a.get(col_a_nom, ""))
                    q_geo = f"{nom_v}, {com_v}".strip(", ")
                    lat_v = r_a.get(col_a_lat) if col_a_lat else None
                    lon_v = r_a.get(col_a_lon) if col_a_lon else None
                    lat_a, lon_a, src_a = resolve_location(q_geo, lat_v, lon_v, com_v)
                    waypoints.append((lat_a, lon_a))
                    tappe_dettaglio.append(
                        {
                            "Tappa": f"📍 Tappa {idx_t}",
                            "Luogo": f"{com_v} — {nom_v}",
                            "Lat": lat_a,
                            "Lon": lon_a,
                            "Fonte": src_a,
                        }
                    )

                if rientro_sede and len(waypoints) > 1:
                    waypoints.append((lat_sede, lon_sede))
                    tappe_dettaglio.append(
                        {
                            "Tappa": "🔄 Rientro (Sede)",
                            "Luogo": sede_partenza,
                            "Lat": lat_sede,
                            "Lon": lon_sede,
                            "Fonte": src_sede,
                        }
                    )

                km_tot, route_geom, metodo = calculate_route_km(waypoints)
                m1, m2 = st.columns(2)
                m1.metric("🛣️ Km Totali Stimati", f"{km_tot:.2f} km")
                m2.metric("📌 Aree Selezionate", f"{len(aree_selezionate_dati)}")
                st.caption(f"📡 Metodo: **{metodo}**")

                fmap = folium.Map(location=[lat_sede, lon_sede], zoom_start=11)
                folium.Marker(
                    [lat_sede, lon_sede],
                    popup=f"Sede: {sede_partenza}",
                    tooltip="Sede di partenza",
                    icon=folium.Icon(color="red", icon="home", prefix="fa"),
                ).add_to(fmap)

                for t in tappe_dettaglio[1:]:
                    if "Rientro" in t["Tappa"]:
                        continue
                    folium.Marker(
                        [t["Lat"], t["Lon"]],
                        popup=f"{t['Tappa']}: {t['Luogo']}",
                        tooltip=f"{t['Tappa']}: {t['Luogo']}",
                        icon=folium.Icon(color="green", icon="tree", prefix="fa"),
                    ).add_to(fmap)

                if len(route_geom) >= 2:
                    folium.PolyLine(
                        route_geom, color="#1f77b4", weight=4, opacity=0.85
                    ).add_to(fmap)

                st_folium(fmap, height=340, use_container_width=True)

                with st.expander("🧭 Dettaglio coordinate tappe"):
                    st.dataframe(
                        pd.DataFrame(tappe_dettaglio),
                        use_container_width=True,
                        hide_index=True,
                    )

# ---------------------------------------------------------------------------
# TAB 2: STORICO REPORT
# ---------------------------------------------------------------------------
with tab_storico:
    df_rep = sheets.get(REPORT_SHEET_NAME, pd.DataFrame()).copy()

    if df_rep.empty:
        st.info(f"📭 Nessun report registrato nel tab `{REPORT_SHEET_NAME}`.")
    else:
        if not is_admin:
            df_view = df_rep[df_rep["Utente"].astype(str) == utente_nome].copy()
        else:
            df_view = df_rep.copy()

        if df_view.empty:
            st.info("📭 Non hai ancora inserito alcun report giornaliero.")
        else:
            df_view["Data_str"] = df_view["Data"].astype(str).str.slice(0, 10)
            giornate_disp = sorted(
                df_view["Data_str"].dropna().unique().tolist(), reverse=True
            )
            comuni_disp = ["Tutti i Comuni"] + sorted(
                df_view["Comune"].dropna().astype(str).unique().tolist()
            )

            f1, f2 = st.columns(2)
            with f1:
                filtro_giornata = st.selectbox(
                    "📅 Filtra per giornata",
                    options=["Tutte le giornate"] + giornate_disp,
                )
            with f2:
                filtro_comune = st.selectbox(
                    "🏘️ Filtra per Comune", options=comuni_disp
                )

            df_filtrato = df_view.copy()
            if filtro_giornata != "Tutte le giornate":
                df_filtrato = df_filtrato[
                    df_filtrato["Data_str"] == filtro_giornata
                ]
            if filtro_comune != "Tutti i Comuni":
                df_filtrato = df_filtrato[df_filtrato["Comune"] == filtro_comune]

            if is_admin:
                df_uniche = df_filtrato.drop_duplicates(subset=["ID_Report"])
                km_somma = (
                    pd.to_numeric(
                        df_uniche["Km_Giornalieri_Totali"], errors="coerce"
                    )
                    .fillna(0)
                    .sum()
                )
                k1, k2, k3 = st.columns(3)
                k1.metric("📄 Report Totali", len(df_uniche))
                k2.metric("🌲 Interventi su Aree", len(df_filtrato))
                k3.metric("🛣️ Km Totali Percorsi", f"{km_somma:.2f} km")

            if "Lavorazioni" in df_filtrato.columns:
                df_filtrato["Lavorazioni_Formattate"] = df_filtrato[
                    "Lavorazioni"
                ].apply(format_lavorazioni_con_emoji)

            colonne_mostra = [
                c
                for c in [
                    "ID_Report",
                    "Data_str",
                    "Squadra",
                    "Utente",
                    "Sede_Partenza",
                    "Comune",
                    "Nome_Area",
                    "Lavorazioni_Formattate",
                    "Note",
                    "Km_Giornalieri_Totali",
                ]
                if c in df_filtrato.columns
            ]
            st.dataframe(
                df_filtrato[colonne_mostra],
                use_container_width=True,
                hide_index=True,
            )

# ---------------------------------------------------------------------------
# TAB 3: GESTIONE SEDI & COORDINATE (SOLO ADMIN)
# ---------------------------------------------------------------------------
if is_admin and tab_admin is not None:
    with tab_admin:
        st.subheader("🏢 Configurazione Sedi Utenti (`utenti`)")
        st.caption(
            "Inserisci nella colonna **Sede** l'indirizzo completo o le coordinate `lat, lon` (anche con virgola decimale, es. `46.0522, 11.4553`)."
        )
        edited_utenti = st.data_editor(
            df_utenti,
            use_container_width=True,
            num_rows="dynamic",
            key="editor_utenti",
        )
        if st.button("💾 Salva modifiche tab Utenti su Google Sheet"):
            overwrite_worksheet_df(sheet_utenti_name, edited_utenti)
            st.success("✅ Tab Utenti aggiornato su Google Sheet.")
            st.rerun()

        st.divider()
        st.subheader(f"📍 Coordinate Aree di Sosta (`{zona_selezionata}`)")
        edited_aree = st.data_editor(
            sheets[zona_selezionata],
            use_container_width=True,
            num_rows="dynamic",
            key="editor_aree",
        )
        if st.button(f"💾 Salva modifiche `{zona_selezionata}` su Google Sheet"):
            overwrite_worksheet_df(zona_selezionata, edited_aree)
            st.success(f"✅ Tab `{zona_selezionata}` aggiornato su Google Sheet.")
            st.rerun()
