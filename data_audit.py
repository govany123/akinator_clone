"""Read-only quality report for the character/question knowledge base."""
import argparse
import json
import os
import sqlite3

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")


def build_report(db_path=DB_NAME):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    questions = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    weights = conn.execute("SELECT COUNT(*) FROM weights").fetchone()[0]
    weight_columns = {row[1] for row in conn.execute("PRAGMA table_info(weights)")}
    state_expr = "COALESCE(w.state, 'unknown')" if "state" in weight_columns else "CASE WHEN w.weight=0.5 OR w.weight IS NULL THEN 'unknown' ELSE 'known' END"
    states = {row[0]: row[1] for row in conn.execute(f"SELECT {state_expr}, COUNT(*) FROM weights w GROUP BY {state_expr}")}
    missing_pairs = max(0, entities * questions - weights)
    empty_descriptions = conn.execute("SELECT COUNT(*) FROM entities WHERE description IS NULL OR trim(description)=''").fetchone()[0]
    duplicate_names = conn.execute("""SELECT COUNT(*) FROM (SELECT lower(trim(name)) FROM entities GROUP BY lower(trim(name)) HAVING COUNT(*)>1)""").fetchone()[0]
    duplicate_questions = conn.execute("""SELECT COUNT(*) FROM (SELECT lower(trim(text)) FROM questions GROUP BY lower(trim(text)) HAVING COUNT(*)>1)""").fetchone()[0]
    orphan_weights = conn.execute("""SELECT COUNT(*) FROM weights w LEFT JOIN entities e ON e.id=w.entity_id LEFT JOIN questions q ON q.id=w.question_id WHERE e.id IS NULL OR q.id IS NULL""").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM knowledge_proposals WHERE status='pending'").fetchone()[0] if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_proposals'").fetchone() else 0

    lowest_coverage = []
    for row in conn.execute("""
        SELECT e.id, e.name,
               SUM(CASE WHEN {state_expr}='known' THEN 1 ELSE 0 END) AS known_count,
               SUM(CASE WHEN {state_expr}='not_applicable' THEN 1 ELSE 0 END) AS na_count
        FROM entities e LEFT JOIN weights w ON w.entity_id=e.id
        GROUP BY e.id, e.name ORDER BY known_count ASC, e.name LIMIT 10
    """.format(state_expr=state_expr)):
        known_count = row[2] or 0
        lowest_coverage.append({"entity_id": row[0], "name": row[1], "known_answers": known_count,
                                "not_applicable": row[3] or 0,
                                "coverage_pct": round(known_count / questions * 100, 2) if questions else 0})

    lowest_question_coverage = []
    for row in conn.execute("""
        SELECT q.id, q.text, SUM(CASE WHEN {state_expr}='known' THEN 1 ELSE 0 END) AS known_count
        FROM questions q LEFT JOIN weights w ON w.question_id=q.id
        GROUP BY q.id, q.text ORDER BY known_count ASC, q.id LIMIT 10
    """.format(state_expr=state_expr)):
        lowest_question_coverage.append({"question_id": row[0], "question": row[1],
                                         "known_entities": row[2] or 0,
                                         "coverage_pct": round((row[2] or 0) / entities * 100, 2) if entities else 0})

    conn.close()
    return {
        "database": os.path.abspath(db_path),
        "counts": {"entities": entities, "questions": questions, "weight_rows": weights,
                   "possible_entity_question_pairs": entities * questions, "missing_rows": missing_pairs,
                   "weight_states": states, "pending_proposals": pending},
        "quality_checks": {"empty_descriptions": empty_descriptions,
                           "normalized_duplicate_names": duplicate_names,
                           "normalized_duplicate_questions": duplicate_questions,
                           "orphan_weight_rows": orphan_weights},
        "lowest_entity_coverage": lowest_coverage,
        "lowest_question_coverage": lowest_question_coverage,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=DB_NAME)
    parser.add_argument("--json", dest="json_path")
    args = parser.parse_args()
    report = build_report(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"\nSaved: {args.json_path}")


if __name__ == "__main__":
    main()
