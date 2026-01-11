import json
import re
from datetime import datetime, date, timedelta
from io import BytesIO
from pathlib import Path
from calendar import monthrange
import datetime as dt

import pandas as pd
import streamlit as st

MAPPINGS_PATH = Path("doctor_mappings.json")
UPLOAD_DIR = Path("uploads")
UPLOAD_META_PATH = UPLOAD_DIR / "uploads_meta.json"

# ---------- TARGET MONTH STATE ----------
if "target_month" not in st.session_state:
    today_dt = dt.date.today()
    st.session_state.target_month = dt.date(today_dt.year, today_dt.month, 1)

# If a new month was set by a button action, apply it before rendering widgets
if "pending_target_month" in st.session_state:
    st.session_state.target_month = st.session_state.pending_target_month
    del st.session_state["pending_target_month"]


def shift_target_month(delta: int):
    """Move target_month by whole months."""
    d = st.session_state.target_month
    month_index = d.year * 12 + (d.month - 1) + delta
    new_year = month_index // 12
    new_month = month_index % 12 + 1
    st.session_state.target_month = dt.date(new_year, new_month, 1)


# ---------- Mapping helpers ----------
def load_mappings() -> dict:
    """Load doctor alias mappings from disk."""
    if not MAPPINGS_PATH.exists():
        return {"aliases": []}
    with MAPPINGS_PATH.open("r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {"aliases": []}


def save_mappings(data: dict) -> None:
    """Persist doctor alias mappings to disk."""
    MAPPINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def build_alias_lookups(data: dict) -> dict:
    """Return per-source lookups: mercy, remote, and general aliases."""
    mercy = {}
    remote = {}
    general = {}

    def add_to_lookup(val, norm, target):
        if not val:
            return
        cleaned = " ".join(str(val).replace("\u00a0", " ").replace(",", " ").split()).lower()
        target[cleaned] = norm

    for entry in data.get("aliases", []):
        norm = str(entry.get("normalized", "")).strip()
        if not norm:
            continue
        # Source-specific
        add_to_lookup(entry.get("mercy_raw"), norm, mercy)
        add_to_lookup(entry.get("remote_raw"), norm, remote)
        # Legacy single raw field
        add_to_lookup(entry.get("raw"), norm, general)
        # Extra aliases
        for alias in entry.get("aliases", []):
            add_to_lookup(alias, norm, general)

    return {"mercy": mercy, "remote": remote, "general": general}


def normalize_name(raw_name: str, source: str, lookups: dict) -> tuple[str, str]:
    """Return display name and a stable key for matching (source-aware)."""
    if raw_name is None:
        return "", ""
    cleaned = " ".join(str(raw_name).replace("\u00a0", " ").replace(",", " ").split())
    candidate = cleaned.lower()
    mapped = cleaned
    if source == "Mercy" and candidate in lookups.get("mercy", {}):
        mapped = lookups["mercy"][candidate]
    elif source == "Remote ICU" and candidate in lookups.get("remote", {}):
        mapped = lookups["remote"][candidate]
    elif candidate in lookups.get("general", {}):
        mapped = lookups["general"][candidate]
    display = mapped.title()
    # Build a forgiving key: strip punctuation, collapse spaces, allow extra trailing tokens to match
    token_text = re.sub(r"[^a-z0-9]+", " ", mapped.lower()).strip()
    tokens = token_text.split()
    if len(tokens) >= 2:
        key = " ".join(tokens[:2])  # first + second token (ignores extra middle/last tokens)
    else:
        key = " ".join(tokens)
    return display, key


# ---------- Upload persistence helpers ----------
def load_upload_meta() -> dict:
    if UPLOAD_META_PATH.exists():
        try:
            return json.loads(UPLOAD_META_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_upload_meta(meta: dict):
    UPLOAD_DIR.mkdir(exist_ok=True)
    UPLOAD_META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def month_key(dt: date) -> str:
    return f"{dt.year:04d}_{dt.month:02d}"


def schedule_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def record_upload(kind: str, content: bytes, target_month: date, ext: str = "xlsx", schedule: str | None = None):
    """Persist the uploaded file and timestamp per month. kind: 'mercy' or 'remote'."""
    UPLOAD_DIR.mkdir(exist_ok=True)
    key = month_key(target_month)
    sched = schedule_slug(schedule or "vhospitalist")
    fname = f"{kind}_{sched}_{key}.{ext}"
    (UPLOAD_DIR / fname).write_bytes(content)
    meta = load_upload_meta()
    ts = datetime.now().isoformat(timespec="seconds")
    meta.setdefault(f"{kind}_{sched}", {})[key] = {"file": fname, "uploaded_at": ts}
    meta[f"{kind}_{sched}_latest"] = {"file": fname, "uploaded_at": ts}
    save_upload_meta(meta)
    return meta


def load_saved_upload(kind: str, target_month: date, ext: str = "xlsx", schedule: str | None = None) -> bytes | None:
    key = month_key(target_month)
    sched = schedule_slug(schedule or "vhospitalist")
    path = UPLOAD_DIR / f"{kind}_{sched}_{key}.{ext}"
    if path.exists():
        return path.read_bytes()
    return None


def format_uploaded_at(meta: dict, kind: str, schedule: str | None, target_month: date) -> str:
    sched = schedule_slug(schedule or "vhospitalist")
    key = month_key(target_month)
    info = meta.get(f"{kind}_{sched}", {}).get(key) or meta.get(f"{kind}_{sched}_latest")
    if not info:
        return "—"
    try:
        dt = datetime.fromisoformat(info["uploaded_at"])
        return dt.strftime("%B %d, %Y, %I:%M %p")
    except Exception:
        return info.get("uploaded_at", "—")


# ---------- Parsing helpers ----------
def extract_day(cell_value):
    """Return day-of-month int if cell looks like a day number."""
    if pd.isna(cell_value):
        return None
    text = str(cell_value).strip()
    if not text:
        return None
    # Direct integer like 1, 2, 31, possibly with .0
    if re.fullmatch(r"\d{1,2}(?:\.0)?", text):
        day = int(float(text))
        if 1 <= day <= 31:
            return day
    # Month name + day, e.g., Jan 04, January 4
    m = re.match(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(\d{1,2})", text, re.IGNORECASE)
    if m:
        day = int(m.group(2))
        if 1 <= day <= 31:
            return day
    # Day + month name, e.g., 04 Jan
    m = re.match(r"(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*", text, re.IGNORECASE)
    if m:
        day = int(m.group(1))
        if 1 <= day <= 31:
            return day
    # Formats like 12/1, 12/01/2024 etc.
    m = re.match(r"(\d{1,2})[/-](\d{1,2})", text)
    if m:
        day = int(m.group(2))
        if 1 <= day <= 31:
            return day
    return None


def parse_time_fragment(fragment: str):
    """Parse a time fragment like '7a', '7p', '19:00' into hours since midnight."""
    frag = fragment.strip().lower()
    m = re.match(r"(\d{1,2})(?::(\d{2}))?\s*([ap]m?)?", frag)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = m.group(3)
    if ampm:
        if ampm.startswith("p") and hour != 12:
            hour += 12
        if ampm.startswith("a") and hour == 12:
            hour = 0
    return hour + minute / 60.0


def parse_hours_from_text(text: str):
    """Try to pull a numeric hours value from free text."""
    if not text:
        return None
    # Time ranges like "7a-7p", "19:00-07:00", "19:00 Sun - 07:00 Mon"
    m = re.search(
        r"(\d{1,2}(?::\d{2})?\s*(?:[ap]m?)?)(?:\s+[A-Za-z]{3,9})?\s*-\s*(\d{1,2}(?::\d{2})?\s*(?:[ap]m?)?)(?:\s+[A-Za-z]{3,9})?",
        text,
        re.IGNORECASE,
    )
    if m:
        start = parse_time_fragment(m.group(1))
        end = parse_time_fragment(m.group(2))
        if start is not None and end is not None:
            duration = end - start
            if duration <= 0:
                duration += 24.0
            return round(duration, 2)
    # Explicit number of hours e.g., "12 hrs", "12.5h" (require unit to avoid "Phy2")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)\b", text, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return None


def strip_hours_from_text(text: str):
    """Remove hour hints and time ranges to leave the name portion."""
    if not text:
        return ""
    no_hours = re.sub(r"\(\s*\d+(?:\.\d+)?\s*(?:h|hr|hrs|hour|hours)?\s*\)", "", text, flags=re.IGNORECASE)
    no_range = re.sub(r"\d{1,2}(?::\d{2})?\s*[ap]m?\s*-\s*\d{1,2}(?::\d{2})?\s*[ap]m?", "", no_hours, flags=re.IGNORECASE)
    no_units = re.sub(r"\d+(?:\.\d+)?\s*(?:h|hr|hrs|hour|hours)", "", no_range, flags=re.IGNORECASE)
    return " ".join(no_units.split())


def parse_mercy_cell(cell_value: str):
    """Extract one doctor + hours and shift text from a Mercy cell."""
    if pd.isna(cell_value):
        return []
    text = str(cell_value).strip()
    if not text:
        return []
    lines = [ln.strip() for ln in re.split(r"[\r\n;/]+", text) if ln.strip()]
    hours = None
    name_candidate = ""
    shift_text = None
    # Find hours from any line, prioritizing time ranges
    for ln in lines:
        h = parse_hours_from_text(ln)
        if h is not None:
            hours = h
            shift_text = ln
            break
    # Choose a name line (prefer one with a comma, otherwise the longest non-numeric line)
    comma_lines = [ln for ln in lines if "," in ln and not re.search(r"\d", ln)]
    if comma_lines:
        name_candidate = comma_lines[0]
    else:
        alpha_lines = [ln for ln in lines if not re.search(r"\d", ln)]
        if alpha_lines:
            name_candidate = max(alpha_lines, key=len)
    if not name_candidate and lines:
        name_candidate = lines[-1]  # fallback
    entries = [{"name": name_candidate, "hours": hours, "shift_text": shift_text}]
    return entries


def parse_mercy_calendar(
    file,
    target_month: date,
    alias_lookup: dict,
    use_offsets: bool = True,
    use_weekday_snap: bool = True,
    strict: bool = True,
):
    """Parse Mercy calendar (grid) into normalized rows using explicit calendar rules from the sheet layout."""
    df = pd.read_excel(file, header=None, dtype=str)

    month_start = target_month.replace(day=1)
    target_year = month_start.year
    target_month_num = month_start.month
    last_day_target = monthrange(target_year, target_month_num)[1]

    # Initial month context: previous month of target
    prev_year, prev_month = (target_year - 1, 12) if target_month_num == 1 else (target_year, target_month_num - 1)
    current_year, current_month = prev_year, prev_month
    last_day_seen = 0
    month_set = False

    seen_days = set()
    rows = []
    current_date_map = {}
    first_day_col = None

    def parse_cell(cell_value: str):
        """Extract doctor and hours from a Mercy cell."""
        if pd.isna(cell_value):
            return []
        text = str(cell_value).strip()
        if not text:
            return []
        lines = [ln.strip() for ln in re.split(r"[\r\n]+", text) if ln.strip()]

        hours = None
        shift_text = None
        # Find hours/time range from any line (supports day tokens)
        for ln in lines:
            h = parse_hours_from_text(ln)
            if h is not None:
                hours = h
                shift_text = ln
                break
        # If still none, try whole cell
        if hours is None:
            h = parse_hours_from_text(text)
            if h is not None:
                hours = h
                shift_text = text

        # Pick doctor name: prefer line with comma; else longest non-time line
        name_line = ""
        for ln in lines:
            if re.search(r"\d{1,2}:\d{2}", ln):
                continue
            if "," in ln:
                name_line = ln
                break
        if not name_line:
            non_time = [ln for ln in lines if not re.search(r"\d{1,2}:\d{2}", ln)]
            if non_time:
                name_line = max(non_time, key=len)
        if not name_line and lines:
            name_line = lines[0]

        return [{"name": name_line, "hours": hours, "shift_text": shift_text}]

    for r_idx in range(df.shape[0]):
        row = df.iloc[r_idx]
        day_cells = []
        for c_idx, val in enumerate(row):
            day = extract_day(val)
            if day:
                day_cells.append((c_idx, day))

        # Date row: row with day numbers
        if day_cells:
            # Anchor first row at first "1" to skip prior-month cells to its left
            if first_day_col is None:
                ones = [(c_idx, day) for c_idx, day in day_cells if day == 1]
                if ones:
                    first_day_col = min(c for c, _ in ones)

            effective_day_cells = (
                [(c_idx, day) for c_idx, day in day_cells if c_idx >= (first_day_col or 0)]
                if first_day_col is not None and not seen_days
                else day_cells
            )

            date_map = {}
            for c_idx, day in effective_day_cells:
                if day < 1 or day > last_day_target:
                    continue  # spillover prev/next month
                if day in seen_days:
                    continue  # already had this day
                seen_days.add(day)
                dval = date(target_year, target_month_num, day)
                date_map[c_idx] = dval
            current_date_map = date_map
            continue

        # Shift rows: inherit current_date_map
        if not current_date_map:
            continue
        for c_idx, dval in current_date_map.items():
            if c_idx >= len(row):
                continue
            cell = row.iloc[c_idx]
            if pd.isna(cell) or str(cell).strip() == "":
                continue
            for entry in parse_cell(cell):
                raw_name = entry["name"]
                hours = entry["hours"]
                shift_text = entry.get("shift_text")
                doctor_norm, doctor_key = normalize_name(raw_name, "Mercy", alias_lookup)
                rows.append(
                    {
                        "date": pd.to_datetime(dval),
                        "doctor_norm": doctor_norm,
                        "doctor_key": doctor_key,
                        "raw_doctor_name": raw_name,
                        "source": "Mercy",
                        "hours": hours,
                        "shift_text": shift_text,
                    }
                )

    if not rows:
        raise ValueError("No shifts found in Mercy calendar for the selected month.")
    return pd.DataFrame(rows)


def detect_remote_columns(columns):
    """Heuristically guess Remote ICU column names."""
    cols_lower = {c.lower(): c for c in columns}

    def find_col(keywords):
        for key, original in cols_lower.items():
            if any(k in key for k in keywords):
                return original
        return None

    return {
        "date": find_col(["date"]),
        "provider": find_col(["provider", "physician", "doctor", "practitioner", "name"]),
        "hours": find_col(["hour", "duration"]),
        "start": find_col(["start"]),
        "end": find_col(["end", "stop", "finish"]),
    }


def resolve_column(val, df: pd.DataFrame):
    """Resolve a column name, letter (A,B,C), or numeric index to an existing column."""
    if val is None:
        return None
    if val in df.columns:
        return val
    val_str = str(val).strip()
    # Column letter like A, B, D
    if re.fullmatch(r"[A-Za-z]+", val_str):
        # Convert letters to index (A=1)
        idx = 0
        for ch in val_str.upper():
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
        idx -= 1
        if 0 <= idx < len(df.columns):
            return df.columns[idx]
    # Numeric index (1-based or 0-based)
    if val_str.isdigit():
        idx = int(val_str)
        if idx >= 1 and idx <= len(df.columns):
            return df.columns[idx - 1]
        if idx >= 0 and idx < len(df.columns):
            return df.columns[idx]
    return None


def parse_remote_icu(file, alias_lookup: dict, mapping: dict | None = None):
    """Parse Remote ICU exported report into normalized rows."""
    raw_df = pd.read_excel(file, header=None)
    if raw_df.empty:
        raise ValueError("Remote ICU file is empty.")

    # Find header row (the row that contains "Date" and "Doctor")
    header_row_idx = None
    for idx in range(len(raw_df)):
        row_vals = raw_df.iloc[idx].astype(str).str.lower()
        if any("date" in v for v in row_vals) and any(
            any(k in v for k in ["doctor", "provider", "physician", "practitioner", "name"]) for v in row_vals
        ):
            header_row_idx = idx
            break
    if header_row_idx is None:
        raise ValueError("Could not find header row (no Date/Doctor columns detected) in Remote ICU file.")

    df = pd.read_excel(file, header=header_row_idx)
    df = df.dropna(how="all")

    guesses = detect_remote_columns(df.columns)
    date_col = resolve_column(mapping.get("date"), df) if mapping else guesses["date"]
    provider_col = resolve_column(mapping.get("provider"), df) if mapping else guesses["provider"]
    hours_col = resolve_column(mapping.get("hours"), df) if mapping else guesses["hours"]
    start_col = resolve_column(mapping.get("start"), df) if mapping else guesses["start"]
    end_col = resolve_column(mapping.get("end"), df) if mapping else guesses["end"]

    if not date_col or not provider_col:
        raise ValueError(
            "Could not find date/provider columns in Remote ICU file. Please pick them in the column selector."
        )

    def compute_hours(row):
        if hours_col and not pd.isna(row.get(hours_col)):
            try:
                return float(row.get(hours_col))
            except ValueError:
                pass
        if start_col and end_col and not (pd.isna(row.get(start_col)) or pd.isna(row.get(end_col))):
            start = parse_time_fragment(str(row.get(start_col)))
            end = parse_time_fragment(str(row.get(end_col)))
            if start is not None and end is not None:
                duration = end - start
                if duration <= 0:
                    duration += 24.0
                return round(duration, 2)
        return None

    rows = []
    for _, row in df.iterrows():
        raw_date = row.get(date_col)
        if pd.isna(raw_date):
            continue
        try:
            dt = pd.to_datetime(raw_date).date()
        except Exception:
            continue
        raw_name = row.get(provider_col)
        if pd.isna(raw_name):
            continue
        hours = compute_hours(row)
        shift_text = None
        if start_col and end_col and not (pd.isna(row.get(start_col)) or pd.isna(row.get(end_col))):
            shift_text = f"{row.get(start_col)} - {row.get(end_col)}"
        doctor_norm, doctor_key = normalize_name(raw_name, "Remote ICU", alias_lookup)
        rows.append(
            {
                "date": pd.to_datetime(dt),
                "doctor_norm": doctor_norm,
                "doctor_key": doctor_key,
                "raw_doctor_name": raw_name,
                "source": "Remote ICU",
                "hours": hours,
                "shift_text": shift_text,
            }
        )

    if not rows:
        raise ValueError("No shifts found in Remote ICU file.")
    return pd.DataFrame(rows)


# ---------- Comparison + validation ----------
def validate_full_month(df: pd.DataFrame, month_start: date, label: str):
    """Ensure all days for the month exist at least once."""
    month_end = (month_start + pd.offsets.MonthEnd(1)).date()
    expected_days = pd.date_range(month_start, month_end, freq="D").date
    present_days = set(pd.to_datetime(df["date"]).dt.date.tolist())
    missing = [d for d in expected_days if d not in present_days]
    if missing:
        missing_str = ", ".join(d.strftime("%Y-%m-%d") for d in missing)
        raise ValueError(f"{label} file is missing dates: {missing_str}")


def find_discrepancies(mercy_df: pd.DataFrame, remote_df: pd.DataFrame):
    combined = pd.concat([mercy_df, remote_df], ignore_index=True)
    combined["date_only"] = pd.to_datetime(combined["date"]).dt.date
    output_rows = []

    for (dt, doctor_key), group in combined.groupby(["date_only", "doctor_key"]):
        sources = set(group["source"])
        mercy_hours = group[group["source"] == "Mercy"]["hours"]
        remote_hours = group[group["source"] == "Remote ICU"]["hours"]
        display_name = group["doctor_norm"].iloc[0] if len(group["doctor_norm"]) else ""
        if len(sources) == 1:
            # Only present on one side
            src = list(sources)[0]
            for _, row in group.iterrows():
                output_rows.append(
                    {
                        "date": dt,
                        "doctor_norm": display_name,
                        "doctor_key": doctor_key,
                        "raw_doctor_name": row["raw_doctor_name"],
                        "source": src,
                        "hours": row["hours"],
                        "shift_text": row.get("shift_text"),
                        "issue": f"{src} only",
                    }
                )
        else:
            # Present on both; check hour mismatch
            mercy_h = mercy_hours.iloc[0] if len(mercy_hours) else None
            remote_h = remote_hours.iloc[0] if len(remote_hours) else None
            if mercy_h != remote_h:
                for _, row in group.iterrows():
                    output_rows.append(
                        {
                            "date": dt,
                            "doctor_norm": display_name,
                            "doctor_key": doctor_key,
                            "raw_doctor_name": row["raw_doctor_name"],
                            "source": row["source"],
                            "hours": row["hours"],
                            "shift_text": row.get("shift_text"),
                            "issue": "Hours mismatch",
                        }
                    )

    if not output_rows:
        return pd.DataFrame(
            columns=["date", "doctor_norm", "doctor_key", "raw_doctor_name", "source", "hours", "shift_text", "issue"]
        )
    return pd.DataFrame(output_rows).sort_values(["date", "doctor_norm", "source"])


def to_excel_bytes(df: pd.DataFrame) -> bytes:
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False)
    return buffer.getvalue()


# ---------- Streamlit UI ----------
st.set_page_config(page_title="Mercy vs Remote ICU Schedule Checker", layout="wide")

st.title("Mercy vs Remote ICU Schedule Checker")
st.caption("Upload Mercy calendar + Remote ICU report, compare shifts, and export discrepancies.")


def init_state():
    if "alias_data" not in st.session_state:
        st.session_state.alias_data = load_mappings()
    if "alias_lookup" not in st.session_state:
        st.session_state.alias_lookup = build_alias_lookups(st.session_state.alias_data)
    if "mercy_df" not in st.session_state:
        st.session_state.mercy_df = None
    if "remote_df" not in st.session_state:
        st.session_state.remote_df = None
    if "alias_form" not in st.session_state:
        st.session_state.alias_form = {
            "normalized": "",
            "mercy": "",
            "remote": "",
            "aliases": "",
        }
    if "upload_meta" not in st.session_state:
        st.session_state.upload_meta = load_upload_meta()


init_state()

tabs = st.tabs(["Compare schedules", "Hours grouping", "Admin (doctor names)"])

# --- Compare tab ---
with tabs[0]:
    st.subheader("Monthly comparison")
    schedule_type = st.selectbox("Schedule type", ["ICU", "vHospitalist", "Tele Neurology"], index=1)
    sched_slug = schedule_slug(schedule_type)

    # Always normalize to first day of month before rendering the widget
    st.session_state.target_month = st.session_state.target_month.replace(day=1)

    st.markdown("**Target month (first day of month)**")
    col_prev, col_date, col_next = st.columns([1, 3, 1])

    with col_prev:
        if st.button("◀", key="prev_target_month"):
            shift_target_month(-1)

    with col_next:
        if st.button("▶", key="next_target_month"):
            shift_target_month(1)

    with col_date:
        st.date_input(
            label="Target month",
            label_visibility="collapsed",
            key="target_month",  # bound directly to this state
            value=st.session_state.target_month,
            format="YYYY/MM/DD",
        )

    # Use this everywhere else in the page
    target_month = st.session_state.target_month

    upload_meta = load_upload_meta()
    mercy_info = format_uploaded_at(upload_meta, "mercy", sched_slug, st.session_state.target_month)
    remote_info = format_uploaded_at(upload_meta, "remote", sched_slug, st.session_state.target_month)

    mercy_label = f"Upload Mercy calendar (Excel) — Last upload: {mercy_info}"
    remote_label = f"Upload Remote ICU report (Excel) — Last upload: {remote_info}"

    mercy_file = st.file_uploader(mercy_label, type=["xls", "xlsx"])
    remote_file = st.file_uploader(remote_label, type=["xls", "xlsx"])

    # Show last upload timestamps for selected month (using the same helper as the labels)
    meta = load_upload_meta()
    mercy_info_text = format_uploaded_at(meta, "mercy", sched_slug, st.session_state.target_month)
    remote_info_text = format_uploaded_at(meta, "remote", sched_slug, st.session_state.target_month)

    st.caption(
        f"Last Mercy upload for {st.session_state.target_month.strftime('%B %Y')}: {mercy_info_text}; "
        f"Last Remote ICU upload: {remote_info_text}"
    )

    remote_cols = []
    remote_guess = {}
    remote_mapping = {"date": None, "provider": None, "hours": None, "start": None, "end": None}
    manual_letters = {"date": "", "provider": "", "hours": "", "start": "", "end": ""}

    if remote_file:
        st.session_state.remote_bytes = remote_file.getvalue()
        # Peek columns for selection
        preview_df = pd.read_excel(BytesIO(st.session_state.remote_bytes), nrows=1)
        remote_cols = list(preview_df.columns)
        remote_guess = detect_remote_columns(remote_cols)

    with st.expander("Remote ICU column mapping (use if auto-detect fails)", expanded=False):
            st.markdown("Pick from headers or type a column letter (e.g., A, B, D, F). Letters override picks.")
            remote_mapping["date"] = st.selectbox(
                "Date column",
                options=["(auto)"] + remote_cols,
                index=(remote_cols.index(remote_guess["date"]) + 1) if remote_guess.get("date") in remote_cols else 0,
            )
            remote_mapping["provider"] = st.selectbox(
                "Provider/doctor column",
                options=["(auto)"] + remote_cols,
                index=(remote_cols.index(remote_guess["provider"]) + 1)
                if remote_guess.get("provider") in remote_cols
                else 0,
            )
            remote_mapping["hours"] = st.selectbox(
                "Hours column (optional)",
                options=["(auto)"] + remote_cols,
                index=(remote_cols.index(remote_guess["hours"]) + 1) if remote_guess.get("hours") in remote_cols else 0,
            )
            remote_mapping["start"] = st.selectbox(
                "Start time column (optional)",
                options=["(auto)"] + remote_cols,
                index=(remote_cols.index(remote_guess["start"]) + 1) if remote_guess.get("start") in remote_cols else 0,
            )
            remote_mapping["end"] = st.selectbox(
                "End time column (optional)",
                options=["(auto)"] + remote_cols,
                index=(remote_cols.index(remote_guess["end"]) + 1) if remote_guess.get("end") in remote_cols else 0,
            )
            manual_letters["date"] = st.text_input("Date column letter (e.g., A)", value="A")
            manual_letters["start"] = st.text_input("Start time column letter (e.g., B)", value="B")
            manual_letters["hours"] = st.text_input("Hours/length column letter (e.g., D)", value="D")
            manual_letters["provider"] = st.text_input("Provider/doctor column letter (e.g., F)", value="F")
            manual_letters["end"] = st.text_input("End time column letter (optional)", value="")
            # Convert "(auto)" back to None
            for key, val in remote_mapping.items():
                if val == "(auto)":
                    remote_mapping[key] = None
            # If letter provided, override
            for key, val in manual_letters.items():
                if val.strip():
                    remote_mapping[key] = val.strip()

    if st.button("Compare schedules", type="primary"):
        try:
            alias_lookup = st.session_state.alias_lookup
            # Resolve Mercy bytes: upload or saved for selected month
            target_month = st.session_state.target_month

            mercy_bytes = mercy_file.getvalue() if mercy_file else None
            if mercy_bytes is None:
                mercy_bytes = load_saved_upload("mercy", target_month, schedule=sched_slug)
            # Resolve Remote bytes: upload or saved for selected month
            remote_bytes = remote_file.getvalue() if remote_file else None
            if remote_bytes is None:
                remote_bytes = load_saved_upload("remote", target_month, schedule=sched_slug)
            if mercy_bytes is None or remote_bytes is None:
                missing = []
                if mercy_bytes is None:
                    missing.append("Mercy")
                if remote_bytes is None:
                    missing.append("Remote ICU")
                st.error(f"Please upload the {', '.join(missing)} file(s) or ensure they are saved for this month.")
                st.stop()

            # Persist uploads (if new) using current selected month for now; may update after remote month detection
            current_month = target_month
            if mercy_file:
                st.session_state.upload_meta = record_upload("mercy", mercy_bytes, current_month, schedule=sched_slug)
            if remote_file:
                st.session_state.upload_meta = record_upload("remote", remote_bytes, current_month, schedule=sched_slug)

            remote_df = parse_remote_icu(BytesIO(remote_bytes), alias_lookup, mapping=remote_mapping)
            # Derive month from Remote ICU file
            remote_month = pd.to_datetime(remote_df["date"]).dt.to_period("M").mode()[0]
            target_month = date(remote_month.year, remote_month.month, 1)

            # Optional: let the header month update on the *next* run
            st.session_state["pending_target_month"] = target_month
            # IMPORTANT: no st.rerun() here

            # If month shifted, re-save uploads with derived month (so per-month files follow actual month)
            if mercy_file and current_month != target_month:
                st.session_state.upload_meta = record_upload("mercy", mercy_bytes, target_month, schedule=sched_slug)
            if remote_file and current_month != target_month:
                st.session_state.upload_meta = record_upload("remote", remote_bytes, target_month, schedule=sched_slug)

            st.markdown("**Mercy parsing mode**")
            mercy_strict = st.checkbox("Strict (no spillover/weekday inference)", value=True)
            mercy_use_offsets = st.checkbox("Use header offsets (spillover detection)", value=False, disabled=mercy_strict)
            mercy_use_weekday_snap = st.checkbox("Snap to weekday from shift text", value=False, disabled=mercy_strict)

            mercy_df = parse_mercy_calendar(
                BytesIO(mercy_bytes),
                target_month,
                alias_lookup,
                use_offsets=mercy_use_offsets,
                use_weekday_snap=mercy_use_weekday_snap,
                strict=mercy_strict,
            )

            # Validate full month coverage
            validate_full_month(remote_df, target_month, "Remote ICU")
            validate_full_month(mercy_df, target_month, "Mercy")

            st.session_state.mercy_df = mercy_df
            st.session_state.remote_df = remote_df

            discrepancies = find_discrepancies(mercy_df, remote_df)
            total_mercy_hours = pd.to_numeric(mercy_df["hours"], errors="coerce").sum(skipna=True)
            total_remote_hours = pd.to_numeric(remote_df["hours"], errors="coerce").sum(skipna=True)
            total_diff_hours = (total_mercy_hours or 0) - (total_remote_hours or 0)

            st.success(f"Parsed month: {target_month.strftime('%B %Y')}")

            if discrepancies.empty:
                st.info("No discrepancies found — schedules match for this month.")
            else:
                st.markdown("**Discrepancies**")
                st.dataframe(discrepancies, use_container_width=True)
                st.download_button(
                    "Download discrepancies (Excel)",
                    data=to_excel_bytes(discrepancies),
                    file_name=f"discrepancies_{target_month.strftime('%Y_%m')}.xlsx",
                )
            st.markdown(
                f"**Total hours** — Mercy: {total_mercy_hours:.2f} | Remote ICU: {total_remote_hours:.2f} | Diff (Mercy-Remote): {total_diff_hours:.2f}"
            )
            mercy_cols = ["date", "doctor_norm", "doctor_key", "raw_doctor_name", "hours", "shift_text", "source"]
            remote_cols = ["date", "doctor_norm", "doctor_key", "raw_doctor_name", "hours", "shift_text", "source"]
            with st.expander("See parsed Mercy schedule (normalized)"):
                st.dataframe(st.session_state.mercy_df[mercy_cols], use_container_width=True)
                mercy_sum = pd.to_numeric(st.session_state.mercy_df["hours"], errors="coerce").sum(skipna=True)
                st.markdown(f"**Mercy total hours:** {mercy_sum:.2f}")
            with st.expander("See parsed Remote ICU schedule (normalized)"):
                st.dataframe(st.session_state.remote_df[remote_cols], use_container_width=True)
                remote_sum = pd.to_numeric(st.session_state.remote_df["hours"], errors="coerce").sum(skipna=True)
                st.markdown(f"**Remote ICU total hours:** {remote_sum:.2f}")

        except Exception as exc:
            st.error(f"Error: {exc}")

# --- Hours grouping tab ---
with tabs[1]:
    st.subheader("Group shifts by hours")
    source = st.selectbox("Choose source", ["Mercy", "Remote ICU"])
    current_df = st.session_state.mercy_df if source == "Mercy" else st.session_state.remote_df
    if current_df is None:
        st.info("Upload and parse files in the comparison tab first.")
    else:
        min_hours = float(pd.to_numeric(current_df["hours"], errors="coerce").min(skipna=True) or 0)
        max_hours = float(pd.to_numeric(current_df["hours"], errors="coerce").max(skipna=True) or 24)
        hour_range = st.slider(
            "Filter by hours range",
            min_value=0.0,
            max_value=24.0,
            value=(max(0.0, min_hours), min(24.0, max_hours)),
            step=0.5,
        )
        filtered = current_df.copy()
        filtered["hours"] = pd.to_numeric(filtered["hours"], errors="coerce")
        filtered = filtered[(filtered["hours"] >= hour_range[0]) & (filtered["hours"] <= hour_range[1])]
        grouped = filtered.groupby("hours").apply(
            lambda g: g[["date", "doctor_norm", "raw_doctor_name", "shift_text", "source"]]
        )

        st.markdown("**Shifts grouped by hours**")
        st.dataframe(grouped, use_container_width=True)
        total_filtered = filtered["hours"].sum(skipna=True)
        st.markdown(f"**Total hours in current view:** {total_filtered:.2f}")

        # Summary counts by duration
        summary = (
            filtered.groupby("hours")
            .size()
            .reset_index(name="shift_count")
            .sort_values("hours")
        )
        st.markdown("**Summary by shift duration**")
        st.dataframe(summary, use_container_width=True)

        st.download_button(
            "Download grouped shifts (Excel)",
            data=to_excel_bytes(filtered.sort_values("hours")),
            file_name=f"{source.lower().replace(' ', '_')}_hours_grouped.xlsx",
        )

# --- Admin tab ---
with tabs[2]:
    st.subheader("Doctor name mappings")
    st.caption("Map Mercy and Remote ICU names to a single canonical name. Aliases persist in doctor_mappings.json.")
    alias_data = st.session_state.alias_data
    alias_lookup = st.session_state.alias_lookup

    def derive_canonical(raw: str) -> tuple[str, str]:
        """Return (canonical_display, last_key) using last name, and add first name if duplicates."""
        cleaned = " ".join(str(raw).replace(",", " ").split())
        parts = cleaned.split()
        if not parts:
            return "", ""
        last = parts[0]
        first = parts[1] if len(parts) > 1 else ""
        return last.title(), (last.lower(), first.title())

    def build_suggestions():
        mercy_df = st.session_state.mercy_df
        remote_df = st.session_state.remote_df
        if mercy_df is None or remote_df is None:
            return []
        names = []
        for nm in mercy_df["raw_doctor_name"].dropna().unique().tolist():
            names.append(("Mercy", nm))
        for nm in remote_df["raw_doctor_name"].dropna().unique().tolist():
            names.append(("Remote ICU", nm))
        # Count last names
        last_counts = {}
        for _, raw in names:
            cleaned = " ".join(str(raw).replace(",", " ").split())
            parts = cleaned.split()
            if parts:
                last = parts[0].lower()
                last_counts[last] = last_counts.get(last, 0) + 1

        suggestions = {}
        for source, raw in names:
            cleaned = " ".join(str(raw).replace(",", " ").split())
            parts = cleaned.split()
            if not parts:
                continue
            last = parts[0]
            first = parts[1] if len(parts) > 1 else ""
            last_key = last.lower()
            if last_counts.get(last_key, 0) > 1 and first:
                canonical = f"{last.title()} {first.title()}"
            else:
                canonical = last.title()
            entry = suggestions.setdefault(
                canonical,
                {"normalized": canonical, "mercy_raw": "", "remote_raw": "", "aliases": []},
            )
            if source == "Mercy" and not entry["mercy_raw"]:
                entry["mercy_raw"] = raw
            if source == "Remote ICU" and not entry["remote_raw"]:
                entry["remote_raw"] = raw
        return list(suggestions.values())

    st.markdown("**Saved mappings**")
    if alias_data.get("aliases"):
        for idx, entry in enumerate(alias_data["aliases"]):
            with st.expander(f"{entry.get('normalized','(no name)')}"):
                st.write(
                    {
                        "canonical": entry.get("normalized", ""),
                        "mercy_name": entry.get("mercy_raw", ""),
                        "remote_name": entry.get("remote_raw", ""),
                        "aliases": ", ".join(entry.get("aliases", [])),
                    }
                )
                col1, col2 = st.columns(2)
                if col1.button("Edit", key=f"edit_{idx}"):
                    st.session_state.alias_form = {
                        "normalized": entry.get("normalized", ""),
                        "mercy": entry.get("mercy_raw", ""),
                        "remote": entry.get("remote_raw", ""),
                        "aliases": ", ".join(entry.get("aliases", [])),
                    }
                    st.session_state.edit_idx = idx
                if col2.button("Delete", key=f"del_{idx}"):
                    alias_data["aliases"].pop(idx)
                    save_mappings(alias_data)
                    st.session_state.alias_data = alias_data
                    st.session_state.alias_lookup = build_alias_lookups(alias_data)
                    st.rerun()
    else:
        st.info("No mappings yet. Add one below.")

    # Build suggestions from currently parsed schedules
    sugg_disabled = st.session_state.mercy_df is None or st.session_state.remote_df is None
    if st.button("Suggest mappings from parsed schedules", disabled=sugg_disabled):
        suggestions = build_suggestions()
        # merge suggestions, don't overwrite existing canonical names
        existing = {e.get("normalized", ""): e for e in alias_data.get("aliases", [])}
        for s in suggestions:
            canon = s.get("normalized", "")
            if canon and canon not in existing:
                alias_data.setdefault("aliases", []).append(s)
        save_mappings(alias_data)
        st.session_state.alias_data = alias_data
        st.session_state.alias_lookup = build_alias_lookups(alias_data)
        st.success("Suggestions added. Review/edit below, then re-run comparison.")

    with st.form("add_alias"):
        normalized_name = st.text_input(
            "Canonical name (e.g., Bonda Sri Lakshmi)", value=st.session_state.alias_form["normalized"]
        )
        mercy_name = st.text_input("Mercy name (optional)", value=st.session_state.alias_form["mercy"])
        remote_name = st.text_input("Remote ICU name (optional)", value=st.session_state.alias_form["remote"])
        extra_aliases = st.text_input(
            "Other aliases (comma-separated, optional)", value=st.session_state.alias_form["aliases"]
        )
        submitted = st.form_submit_button("Save mapping")
        if submitted:
            if not normalized_name:
                st.error("Canonical name is required.")
            else:
                entry = {
                    "normalized": normalized_name.strip(),
                    "mercy_raw": mercy_name.strip() if mercy_name else "",
                    "remote_raw": remote_name.strip() if remote_name else "",
                }
                if extra_aliases.strip():
                    entry["aliases"] = [a.strip() for a in extra_aliases.split(",") if a.strip()]
                if "edit_idx" in st.session_state:
                    # Update existing
                    alias_data["aliases"][st.session_state.edit_idx] = entry
                    st.session_state.edit_idx = None
                else:
                    alias_data.setdefault("aliases", []).append(entry)
                save_mappings(alias_data)
                st.session_state.alias_data = alias_data
                st.session_state.alias_lookup = build_alias_lookups(alias_data)
                # clear form
                st.session_state.alias_form = {"normalized": "", "mercy": "", "remote": "", "aliases": ""}
                st.success("Mapping saved. Re-run comparison to apply.")


