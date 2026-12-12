# Version 2 preparation changes

## Core engine
- Replaced the old question score with a hybrid question selector combining expected entropy reduction and a coverage-aware split heuristic.
- Added a consistent likelihood model for the five player answers.
- Missing knowledge is handled through a population-level marginal baseline rather than inventing a yes/no answer or silently penalizing every unknown entity.
- Added a conservative guess-readiness gate using top score, top-two margin, known evidence, and minimum question count.
- Added validation for answer values and duplicate questions within one session.
- Undo now restores rejected guesses as well as the previous answer state.
- Empty entity lists and invalid entity IDs are handled safely in engine methods.

## Database and learning
- Added `weights.state`: `known`, `unknown`, or `not_applicable`.
- Legacy `0.5` values are migrated to `unknown`.
- Added `knowledge_proposals` for session-derived suggestions.
- Successful guesses no longer write directly into trusted weights.
- Approved proposals are merged with existing known weights using a count-weighted average.
- Duplicate entity names are rejected instead of silently reusing and modifying an existing entity.
- Added exact pre-upgrade snapshot `database_before_v2.db`.

## Review workflow
- Added Knowledge Review window to the main UI.
- Added Gemini JSON batch export/import.
- Gemini verdicts, explanations, and sources are stored as advisory review metadata.
- Uncertain/ambiguous AI results cannot be approved directly; incorrect results require a corrected value.
- Human approval remains mandatory.

## Data and maintenance
- Admin panel now distinguishes unknown from not-applicable.
- Database paths are resolved relative to the project files, not the current working directory.
- Added `data_audit.py` read-only quality report.
- Reworked `simulate_test.py` to use a seeded sample and report Top-1/Top-3, question count, and stop reasons.
- Added regression tests and Gemini development instructions.

## Validation completed
- Python compilation passed.
- 9 automated tests passed.
- SQLite integrity check passed.
- No orphan weight rows, normalized duplicate names, normalized duplicate questions, or empty descriptions were found in the bundled current database.
- A seeded 25-entity synthetic benchmark reached 92% Top-1 and 100% Top-3. This is a database-consistency simulation, not real-player accuracy.

## Not yet verified
- Full interactive Tkinter smoke test on Windows (requires a desktop session).
- Full 304-entity benchmark and threshold calibration with real player sessions.
- Independent fact-check of every existing character/question/weight.
