## Mercy vs Remote ICU Schedule Checker

### How to run
```powershell
cd "C:\Users\baruc\Documents\Mercy calendar comparison"
streamlit run app.py
```
Then open the browser link shown (e.g., http://localhost:8501).

### Usage
- Compare tab: choose Schedule type (ICU, vHospitalist, Tele Neurology). Keep Strict on. Upload Mercy calendar and Remote ICU report. Remote ICU overrides: Date A, Start B, Hours D, Provider F (End blank). Click Compare.
- Hours grouping tab: filter by hours, view grouped shifts and the summary counts, download if needed.
- Admin tab: add mappings (canonical + Mercy name + Remote name). Saved in `doctor_mappings.json`.

### What the app does
- Parses Mercy calendar grid into rows: date | doctor_norm/key | raw_doctor_name | source | hours | shift_text.
- Parses Remote ICU export similarly; flags discrepancies: Mercy only, Remote only, or Hours mismatch.
- Hours grouping with a summary of shift counts per duration; export available.

### Mercy parsing notes (Strict mode)
- Anchors on the first date row; ignores columns left of the first “1” only on that first row.
- Keeps days 1..last day of the target month; spillover before/after is ignored.
- Date rows set the date per column; following shift rows inherit that date.
- Extracts doctor name (comma line preferred) and time ranges (HH:MM - HH:MM, supports day tokens). Overnight handled by adding 24h when end <= start.

### Remote ICU parsing notes
- Column overrides recommended: A (Date), B (Start), D (Hours), F (Provider), End blank.
- Hours from Hours col if present; otherwise from Start/End range.

### Name matching
- doctor_norm/doctor_key built from cleaned names plus admin mappings.
- Mappings persist in `doctor_mappings.json`.

### If something looks off
- Open “See parsed Mercy/Remote schedule (normalized)” to inspect dates/hours/keys.
- Mismatches often come from hours parsing or name differences; add a mapping or confirm Remote column letters.

