# Akinator Clone - Project Context

## Current baseline
- Desktop application: Python + Tkinter.
- Database: SQLite (`database.db`, located beside the Python files).
- Current bundled data: 304 entities, 420 questions, 127,286 weight rows.
- Legacy weight convention: `0.5` means unknown. It is not a known neutral answer.
- User answer scale in the game: `0.0`, `0.25`, `0.5`, `0.75`, `1.0`.

## Architecture
- `main.py`: Tkinter game UI and game flow.
- `engine.py`: probability updates, entropy-based question selection, guess readiness, session history.
- `admin_panel.py`: manual completion of missing entity/question knowledge.
- `knowledge_review.py`: proposal queue, Gemini JSON export/import, human approval.
- `seed_data.py`: initial schema and seed data (only used when database is absent).
- `simulate_test.py`: deterministic sample benchmark using stored DB answers as simulated ground truth.
- `tests/test_engine.py`: regression tests using a temporary copy of the database.

## Knowledge states
- `known`: usable answer; weight must be a value other than 0.5.
- `unknown`: no reliable answer; not used as evidence by the engine.
- `not_applicable`: question does not apply to this entity; not used as evidence, but is distinct from unknown.
- Legacy rows with `weight=0.5` are migrated to `state='unknown'`.

## Learning safety
- A successful game never writes answers directly into trusted `weights`.
- Session answers are written to `knowledge_proposals` with status `pending`.
- Gemini can annotate proposals with verdict, confidence, explanation, and sources.
- Gemini results do not auto-approve anything.
- A human must approve a proposal in the Knowledge Review window before it changes trusted weights.
- Approving a proposal merges it with existing known data using a count-weighted average.

## Engine behavior
- Question selection uses a hybrid score: expected entropy reduction over the five answer outcomes plus a coverage-aware split heuristic.
- Unknown and not-applicable data are never treated as a guessed yes/no answer; their likelihood is marginalized using the current population-level answer distribution for that question.
- The answer `0.5` means the player is unsure and does not update probabilities.
- Guess readiness checks question count, top score, top-two margin, and known evidence count.
- The displayed score is a model ranking score, not a calibrated real-world probability.

## Safe development rules
1. Never edit the only copy of `database.db`.
2. Make one focused change at a time.
3. Run `python -m unittest discover -s tests -v` after engine/database changes.
4. Run `python -m py_compile *.py tests/*.py` after Python changes.
5. Run `python simulate_test.py --trials 50 --seed 42` to compare behavior. Record the seed and settings.
6. Do not claim simulation accuracy represents real-player accuracy.
7. Do not let AI review results write directly into `weights`.
8. Keep `PROJECT_CONTEXT.md` updated when architecture or behavior changes.

## Current known limitations
- Tkinter visual behavior must still be smoke-tested on a Windows desktop; headless environments can only compile/import the UI code.
- Gemini evidence and source URLs require human scrutiny; AI verdicts are advisory.
- The existing character/question dataset has not been independently fact-checked in full.
- The score threshold is a heuristic and still needs calibration with real play sessions.
