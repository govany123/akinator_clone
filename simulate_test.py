"""Deterministic benchmark using stored character answers as simulated ground truth."""
import argparse
import random
import statistics

from engine import AkinatorEngine, ANSWER_VALUES


def run_simulation(trials=50, seed=42, max_questions=35, threshold=0.78):
    engine = AkinatorEngine()
    total = len(engine.entities)
    if not total:
        print("No entities available.")
        engine.close()
        return

    rng = random.Random(seed)
    target_indices = rng.sample(range(total), min(trials, total))
    top1 = top3 = early_wrong = 0
    confidence_stops = no_question_stops = 0
    steps_taken = []
    for target_idx in target_indices:
        target_id = engine.entities[target_idx][0]
        target_weights = engine.weight_matrix[target_idx]
        target_known = engine.known_mask[target_idx]
        engine.reset_session()
        asked = 0
        stopped = False

        while asked < max_questions:
            guess = engine.get_top_guess()
            decision = engine.get_guess_decision(min_probability=threshold)
            if guess and decision["ready"]:
                stopped = True
                confidence_stops += 1
                if guess[0] != target_id:
                    early_wrong += 1
                break
            next_question = engine.get_best_next_question()
            if not next_question:
                stopped = True
                no_question_stops += 1
                break
            q_id, _ = next_question
            q_idx = engine.q_index[q_id]
            if target_known[q_idx]:
                stored = float(target_weights[q_idx])
                answer = min(ANSWER_VALUES, key=lambda value: abs(value - stored))
            else:
                answer = 0.5
            engine.update_probabilities(q_id, answer)
            asked += 1

        guess = engine.get_top_guess()
        candidates = engine.get_top_candidates(3)
        top1 += int(bool(guess and guess[0] == target_id))
        top3 += int(any(candidate[0] == target_id for candidate in candidates))
        steps_taken.append(asked)

    n = len(target_indices)
    print(f"Benchmark: {n}/{total} sampled entities | seed={seed}")
    print(f"Top-1 accuracy: {top1 / n * 100:.1f}%")
    print(f"Top-3 accuracy: {top3 / n * 100:.1f}%")
    print(f"Average questions: {statistics.mean(steps_taken):.2f}")
    print(f"Median questions: {statistics.median(steps_taken):.1f}")
    print(f"Stops by guess-readiness rule: {confidence_stops}")
    print(f"Stops because no informative question remains: {no_question_stops}")
    print(f"Wrong stops by guess-readiness rule: {early_wrong}")
    print("Note: this is a database-consistency simulation, not real-player accuracy.")
    engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-questions", type=int, default=35)
    parser.add_argument("--threshold", type=float, default=0.78)
    args = parser.parse_args()
    run_simulation(args.trials, args.seed, args.max_questions, args.threshold)
