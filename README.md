# Akinator Clone

A desktop character-guessing game built with Python, Tkinter, NumPy, and SQLite.

## Run

```bash
python main.py
```

Install the dependency if needed:

```bash
pip install -r requirements.txt
```

## Tests

```bash
python -m py_compile *.py tests/*.py
python -m unittest discover -s tests -v
python simulate_test.py --trials 50 --seed 42
```

The benchmark simulates answers from the stored dataset. It is useful for regression comparisons, but it is not a measure of real-player accuracy.

## Knowledge review

Successful sessions create pending knowledge proposals. Open **🧠 المراجعة** in the app to export proposals for Gemini, import its review JSON, and approve/reject them manually. No AI result is automatically trusted.

See `PROJECT_CONTEXT.md`, `GEMINI_DEV_GUIDE.md`, and `GEMINI_REVIEW_GUIDE.md` before development.

## Data audit

Run a read-only quality report:

```bash
python data_audit.py
python data_audit.py --json data_audit_report.json
```
