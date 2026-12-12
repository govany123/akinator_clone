# Gemini / Anti-Gravity Development Guide

You are implementing focused changes in an existing Python Tkinter + SQLite Akinator project.

## Mandatory rules
- Read `PROJECT_CONTEXT.md` before changing code.
- Inspect the relevant files before editing. Do not rewrite the entire project.
- Preserve existing UI behavior unless the task explicitly changes it.
- Preserve the user's local changes. Work in small, reviewable steps.
- Never directly trust player answers or Gemini results as canonical knowledge.
- Never bypass the `knowledge_proposals` review workflow.
- Keep the SQLite database beside the Python files; use the path constants already defined in modules.
- Avoid adding dependencies unless necessary. The core dependency is NumPy; Tkinter is part of standard Python installations.

## Before finishing a task
1. Explain which files changed and why.
2. Run `python -m py_compile *.py tests/*.py`.
3. Run `python -m unittest discover -s tests -v`.
4. If database behavior changed, test against a temporary copy of `database.db`.
5. Report any test that could not be run, especially GUI tests requiring a desktop.
6. Update `PROJECT_CONTEXT.md` if architecture, schema, commands, or limitations changed.

## Current priority backlog
1. Run a Windows desktop smoke test of the game, admin panel, and Knowledge Review window.
2. Review and improve the Gemini batch review UX, including corrected-answer handling.
3. Add data-quality reports for duplicate/ambiguous questions and incomplete descriptions.
4. Calibrate guess thresholds using controlled and real-player sessions.
5. Add automated tests for admin edits and data refresh behavior.

## Do not do
- Do not introduce a large language model into the live guessing loop.
- Do not add an automatic Gemini API call that writes to the database.
- Do not replace the current dataset with scraped data without provenance and review.
- Do not report synthetic benchmark scores as actual player accuracy.
