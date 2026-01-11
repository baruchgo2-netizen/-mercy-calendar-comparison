import json
import re
from datetime import date, datetime
from pathlib import Path
from io import BytesIO
from calendar import monthrange

import pandas as pd
import streamlit as st

MAPPINGS_PATH = Path("doctor_mappings.json")

# ---------- Mapping helpers ----------
def load_mappings() -> dict:
    if not MAPPINGS_PATH.exists():
        return {"aliases": []}
    try:
        return json.loads(MAPPINGS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"aliases": []}


def build_alias_lookups(data: dict) -> dict:
    mercy = {}
    remote = {}
    general = {}

    def add(val, norm, target):
        if not val:
            return
        cleaned = " ".join(str(val).replace("\u00a0", " ").replace(",", " ").split()).lower()
        target[cleaned] = norm

    for entry in data.get("aliases", []):
        norm = str(entry.get("normalized", "")).strip()
        if not norm:
            continue
        add(entry.get("mercy_raw"), norm, mercy)
        add(entry.get("remote_raw"), norm, remote)
        add(entry.get("raw"), norm, general)
        for alias in entry.get("aliases", []):
            add(alias, norm, general)
    return {"mercy": mercy, "remote": remote, "general": general}


def normalize_name(raw_name: str, source: str, lookups: dict) -> tuple[str, str]:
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
    key = re.sub(r"[^a-z0-9]+", " ", mapped.lower()).strip()
    key = " ".join(key.split())
    return display, key


# ---------- Time helpers ----------
def parse_time_fragment(fragment: str):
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
    if not text:
        return None
    m = re.search(
        r"(\d{1,2}(?::\d{2})?\s*(?:[ap]m)?)\s*(?:[A-Za-z]{3})?\s*-\s*(\d{1,2}(?::\d{2})?\s*(?:[ap]m)?)",
        text,
        re.IGNORECASE,
    )
    if m:
        start = parse_time_fragment(m.group(1))
        end = parse_time_fragment(m.group(2))
        if start is not None and end is not None:
            dur = end - start
            if dur <= 0:
                dur += 24.0
            return round(dur, 2)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)\b", text, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


# ---------- Mercy parsing (copied from main app, strict logic) ----------
def extract_day(cell_value):
    if pd.isna(cell_value):
        return None
    text = str(cell_value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{1,2}(?:\.0)?", text):
        day = int(float(text))
        if 1 <= day <= 31:
            return day
    m = re.match(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(\d{1,2})", text, re.IGNORECASE)
    if m:
        day = int(m.group(2))
        if 1 <= day <= 31:
            return day
    m = re.match(r"(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*", text, re.IGNORECASE)
    if m:
        day = int(m.group(1))
        if 1 <= day <= 31:
            return day
    m = re.match(r"(\d{1,2})[/-](\d{1,2})", text)
    if m:
        day = int(m.group(2))
        if 1 <= day <= 31:
            return day
    return None


def parse_mercy_cell(cell_value: str):
    if pd.isna(cell_value):
        return []
    text = str(cell_value).strip()
    if not text:
        return []
    lines = [ln.strip() for ln in re.split(r"[\r\n;/]+", text) if ln.strip()]
    hours = None
    name_candidate = ""
    shift_text = None
    for ln in lines:
        h = parse_hours_from_text(ln)
        if h is not None:
            hours = h
            shift_text = ln
            break
    if hours is None:
        h = parse_hours_from_text(text)
        if h is not None:
            hours = h
            shift_text = text
    comma_lines = [ln for ln in lines if "," in ln and not re.search(r"\d", ln)]
    if comma_lines:
        name_candidate = comma_lines[0]
    else:
        alpha_lines = [ln for ln in lines if not re.search(r"\d", ln)]
        if alpha_lines:
            name_candidate = max(alpha_lines, key=len)
    if not name_candidate and lines:
        name_candidate = lines[-1]
    return [{"name": name_candidate, "hours": hours, "shift_text": shift_text}]


def parse_mercy_calendar(
    file,
    target_month: date,
    alias_lookup: dict,
):
    df = pd.read_excel(file, header=None, dtype=str)
    month_start = target_month.replace(day=1)
    target_year = month_start.year
    target_month_num = month_start.month
    last_day_target = monthrange(target_year, target_month_num)[1]

    seen_days = set()
    rows = []
    current_date_map = {}
    first_day_col = None

    for r_idx in range(df.shape[0]):
        row = df.iloc[r_idx]
        day_cells = []
        for c_idx, val in enumerate(row):
            day = extract_day(val)
            if day:
                day_cells.append((c_idx, day))

        # Date row
        if day_cells:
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
                    continue
                if day in seen_days:
                    continue
                seen_days.add(day)
                dval = date(target_year, target_month_num, day)
                date_map[c_idx] = dval
            current_date_map = date_map
            continue

        # Shift rows inherit current_date_map
        if not current_date_map:
            continue
        for c_idx, dval in current_date_map.items():
            if c_idx >= len(row):
                continue
            cell = row.iloc[c_idx]
            if pd.isna(cell) or str(cell).strip() == "":
                continue
            for entry in parse_mercy_cell(cell):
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


# ---------- Invoice parsing ----------
def parse_invoice(file, target_month: date, alias_lookup: dict, filename: str | None = None):
    df = pd.read_excel(file, header=None, dtype=str)

    # detect month/year: start with user target_month; optionally override with filename or header text
    target_year = target_month.year
    target_mon = target_month.month
    inferred_from_header = False
    inferred_from_filename = False
    inferred_from_dates = False
    month_map = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "sept": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }
    if filename:
        m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)", filename, re.IGNORECASE)
        y = re.search(r"(20\d{2})", filename)
        if m:
            target_mon = month_map[m.group(1).lower()]
            inferred_from_filename = True
        if y:
            target_year = int(y.group(1))
            inferred_from_filename = True

    for _, row in df.iterrows():
        for idx, val in enumerate(row):
            if pd.isna(val):
                continue
            txt = str(val)
            if "for services provided in" in txt.lower():
                for nxt in row.iloc[idx + 1 :]:
                    if pd.isna(nxt):
                        continue
                    m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)", str(nxt), re.IGNORECASE)
                    y = re.search(r"(20\d{2})", str(nxt))
                    if m:
                        target_mon = month_map[m.group(1).lower()]
                    if y:
                        target_year = int(y.group(1))
                    inferred_from_header = True
                    break
                break

    # If still not inferred, try first valid date in the date column (col B)
    if not inferred_from_header and not inferred_from_filename:
        for _, row in df.iterrows():
            date_val = row.iloc[1] if len(row) > 1 else None  # column B
            if pd.isna(date_val) or str(date_val).strip() == "":
                continue
            dt = pd.to_datetime(date_val, errors="coerce", dayfirst=False)
            if pd.isna(dt):
                dt = pd.to_datetime(date_val, errors="coerce", dayfirst=True)
            if pd.isna(dt):
                continue
            dt = dt.date()
            target_year, target_mon = dt.year, dt.month
            break

    # Find header row: first try explicit "description/date/hours", else fallback to first row with a valid date
    START_ROW = 20  # skip top banner rows
    header_idx = None
    doctor_col_idx = 0
    date_col_idx = 3  # per user: Date is column D (0-based index 3)
    hours_col_idx = 4  # per user: Hours is column E (0-based index 4)
    for i, row in df.iloc[START_ROW:].iterrows():
        vals = [str(v).lower().strip() for v in row if not pd.isna(v)]
        if ("description" in vals) and ("date" in vals) and ("hours" in vals):
            header_idx = i
            for j, v in enumerate(row):
                if pd.isna(v):
                    continue
                s = str(v).lower().strip()
                if s == "description":
                    doctor_col_idx = j
                elif s == "date":
                    date_col_idx = j
                elif "hour" in s:
                    hours_col_idx = j
            break
    if header_idx is None:
        header_idx = START_ROW

    # If month still not inferred, try first valid date below header in the detected date column
    if not inferred_from_header and not inferred_from_filename and not inferred_from_dates:
        for _, row in df.iloc[header_idx + 1 :].iterrows():
            if date_col_idx >= len(row):
                continue
            date_val = row.iloc[date_col_idx]
            if pd.isna(date_val) or str(date_val).strip() == "":
                continue
            dt_probe = pd.to_datetime(date_val, errors="coerce", dayfirst=False)
            if pd.isna(dt_probe):
                dt_probe = pd.to_datetime(date_val, errors="coerce", dayfirst=True)
            if pd.isna(dt_probe):
                continue
            dt_probe = dt_probe.date()
            target_year, target_mon = dt_probe.year, dt_probe.month
            break

    current_doctor = None
    rows = []
    for i, row in df.iterrows():
        if i <= header_idx:
            continue  # skip everything until header is found

        name_val = row.iloc[doctor_col_idx] if len(row) > doctor_col_idx else None
        date_val = row.iloc[date_col_idx] if len(row) > date_col_idx else None
        hours_val = row.iloc[hours_col_idx] if len(row) > hours_col_idx else None

        desc_text = str(name_val).lower().strip() if name_val else ""
        dt = pd.to_datetime(date_val, errors="coerce", dayfirst=False)
        if pd.isna(dt):
            dt = pd.to_datetime(date_val, errors="coerce", dayfirst=True)

        is_heading = any(k in desc_text for k in ["total", "mercy virtual", "invoice", "remote icu llc", "pay this amount"])
        hours_num = None
        try:
            hours_num = float(hours_val)
        except Exception:
            hours_num = None

        # Doctor header row: name-like, date invalid, hours non-numeric, not heading
        name_like = ("," in desc_text) or ("shift" not in desc_text and len(desc_text.split()) >= 2)
        if desc_text and name_like and pd.isna(dt) and hours_num is None and not is_heading:
            current_doctor = str(name_val).strip()
            continue

        # Shift row: valid date, numeric hours > 0, not heading
        if not pd.isna(dt) and hours_num is not None and hours_num > 0 and not is_heading:
            dt = dt.date()
            if dt.year != target_year or dt.month != target_mon:
                continue
            # If no current doctor yet and this row looks like a name, set it
            if current_doctor is None and name_like:
                current_doctor = str(name_val).strip()
            if current_doctor is None:
                continue
            doctor_norm, doctor_key = normalize_name(current_doctor, "Remote ICU", alias_lookup)
            rows.append(
                {
                    "date": pd.to_datetime(dt),
                    "doctor_norm": doctor_norm,
                    "doctor_key": doctor_key,
                    "raw_doctor_name": current_doctor,
                    "source": "Invoice",
                    "hours": hours_num,
                    "shift_text": None,
                }
            )

    if not rows:
        # surface a small sample to help debug
        sample = df.head(15)
        raise ValueError(f"No shifts found in Invoice file for the selected month. Parsed month/year: {target_year}-{target_mon}. Sample:\n{sample}")
    return pd.DataFrame(rows)


# ---------- Discrepancies ----------
def find_discrepancies(mercy_df: pd.DataFrame, invoice_df: pd.DataFrame):
    combined = pd.concat([mercy_df, invoice_df], ignore_index=True)
    combined["date_only"] = pd.to_datetime(combined["date"]).dt.date
    output = []
    for (dt, doctor_key), group in combined.groupby(["date_only", "doctor_key"]):
        sources = set(group["source"])
        mercy_hours = group[group["source"] == "Mercy"]["hours"]
        invoice_hours = group[group["source"] == "Invoice"]["hours"]
        display_name = group["doctor_norm"].iloc[0] if len(group["doctor_norm"]) else ""
        if len(sources) == 1:
            src = list(sources)[0]
            for _, row in group.iterrows():
                output.append(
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
            mh = mercy_hours.iloc[0] if len(mercy_hours) else None
            ih = invoice_hours.iloc[0] if len(invoice_hours) else None
            if mh != ih:
                for _, row in group.iterrows():
                    output.append(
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
    if not output:
        return pd.DataFrame(columns=["date", "doctor_norm", "doctor_key", "raw_doctor_name", "source", "hours", "shift_text", "issue"])
    return pd.DataFrame(output).sort_values(["date", "doctor_norm", "source"])


def total_differences(mercy_df: pd.DataFrame, invoice_df: pd.DataFrame):
    by_doc = (
        pd.concat([mercy_df, invoice_df])
        .groupby(["doctor_key", "doctor_norm", "source"])["hours"]
        .sum()
        .reset_index()
    )
    pivot = by_doc.pivot(index=["doctor_key", "doctor_norm"], columns="source", values="hours").fillna(0)
    pivot["diff_hours"] = pivot.get("Mercy", 0) - pivot.get("Invoice", 0)
    pivot = pivot.reset_index()
    overall_diff = pivot["diff_hours"].sum()
    return pivot, overall_diff


# ---------- Streamlit UI ----------
st.set_page_config(page_title="Mercy vs Invoice Hours Checker", layout="wide")
st.title("Mercy vs Invoice Hours Checker")
st.caption("Compare Mercy calendar hours to invoice hours for the month.")

# Simple persistence for Mercy uploads (per month), invoices not persisted
UPLOAD_DIR = Path("uploads")
UPLOAD_META_PATH = UPLOAD_DIR / "uploads_meta.json"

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

def record_mercy_upload(content: bytes, target_month: date, ext: str = "xlsx"):
    UPLOAD_DIR.mkdir(exist_ok=True)
    key = month_key(target_month)
    fname = f"mercy_{key}.{ext}"
    (UPLOAD_DIR / fname).write_bytes(content)
    meta = load_upload_meta()
    ts = datetime.now().isoformat(timespec="seconds")
    meta.setdefault("mercy", {})[key] = {"file": fname, "uploaded_at": ts}
    meta["mercy_latest"] = {"file": fname, "uploaded_at": ts}
    save_upload_meta(meta)
    return meta

def load_saved_mercy(target_month: date, ext: str = "xlsx") -> bytes | None:
    key = month_key(target_month)
    path = UPLOAD_DIR / f"mercy_{key}.{ext}"
    if path.exists():
        return path.read_bytes()
    return None

today = date.today()
default_month = date(today.year, today.month, 1)
month_input = st.date_input("Target month (first day of month)", value=default_month)

mercy_file = st.file_uploader("Upload Mercy calendar (Excel)", type=["xls", "xlsx"])
invoice_file = st.file_uploader("Upload Invoice (Excel)", type=["xls", "xlsx"])

alias_data = load_mappings()
alias_lookup = build_alias_lookups(alias_data)
upload_meta = load_upload_meta()

if st.button("Compare hours", type="primary"):
    # load mercy bytes from upload or saved per month
    mercy_bytes = mercy_file.getvalue() if mercy_file else load_saved_mercy(month_input)
    if mercy_bytes is None or not invoice_file:
        st.error("Please upload both Mercy calendar and Invoice files.")
    else:
        try:
            # persist mercy if freshly uploaded
            if mercy_file:
                record_mercy_upload(mercy_bytes, month_input, ext=mercy_file.name.split(".")[-1])

            mercy_df = parse_mercy_calendar(BytesIO(mercy_bytes), month_input, alias_lookup)
            invoice_df = parse_invoice(invoice_file, month_input, alias_lookup, filename=invoice_file.name)

            discrepancies = find_discrepancies(mercy_df, invoice_df)
            per_doc, overall_diff = total_differences(mercy_df, invoice_df)

            st.success(f"Parsed month: {month_input.strftime('%B %Y')}")

            if discrepancies.empty:
                st.info("No discrepancies found — hours match for this month.")
            else:
                st.markdown("**Discrepancies**")
                st.dataframe(discrepancies, use_container_width=True)

                def to_excel_bytes(df: pd.DataFrame) -> bytes:
                    buf = BytesIO()
                    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                        df.to_excel(writer, index=False)
                    return buf.getvalue()

                st.download_button(
                    "Download discrepancies (Excel)",
                    data=to_excel_bytes(discrepancies),
                    file_name=f"discrepancies_{month_input.strftime('%Y_%m')}.xlsx",
                )

            st.markdown("**Total hours differences (Mercy - Invoice)**")
            st.dataframe(per_doc, use_container_width=True)
            st.write(f"**Overall hours difference:** {overall_diff:.2f}")

            with st.expander("Debug: parsed Mercy schedule (normalized)"):
                st.dataframe(
                    mercy_df[["date", "doctor_norm", "doctor_key", "raw_doctor_name", "hours", "shift_text", "source"]],
                    use_container_width=True,
                )
            with st.expander("Debug: parsed Invoice (normalized)"):
                st.dataframe(
                    invoice_df[["date", "doctor_norm", "doctor_key", "raw_doctor_name", "hours", "shift_text", "source"]],
                    use_container_width=True,
                )

        except Exception as exc:
            st.error(f"Error: {exc}")


