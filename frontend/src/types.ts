export type AnswerValue = 1.0 | 0.75 | 0.5 | 0.25 | 0.0;
export type KnownAnswerValue = 1.0 | 0.75 | 0.25 | 0.0;

export interface QuestionOut {
  id: number;
  text: string;
}

export interface GuessOut {
  attempt_no: number;
  entity_id: number | null;
  entity_name: string;
  entity_description: string;
  confidence_score: number;
  questions_asked_so_far: number;
  outcome: string;
}

export interface CandidateOut {
  entity_id: number;
  name: string;
  description: string;
  confidence: number;
}

export interface GameStateResponse {
  session_id: string;
  status: "in_progress" | "won" | "lost" | "abandoned";
  mode: "question" | "guess" | "won" | "lost" | "abandoned";
  questions_count: number;
  max_questions: number;
  guesses_count: number;
  max_guesses: number;
  wrong_guesses_count: number;
  can_undo: boolean;
  current_question: QuestionOut | null;
  pending_guess: GuessOut | null;
  final_guessed_entity_id: number | null;
  final_guessed_entity_name: string | null;
  correct_entity_id: number | null;
  correct_entity_name: string | null;
  submission_mode: "none" | "confirmed_guess" | "selected_existing" | "suggested_new";
  top_candidates: CandidateOut[];
  started_at: string;
  last_activity_at: string;
  ended_at: string | null;
}

export interface EntitySearchItem {
  id: number;
  name: string;
  description: string;
}

export interface EntitySearchResponse {
  query: string;
  limit: number;
  count: number;
  items: EntitySearchItem[];
}

export interface FailedGuessRequest {
  submission_type: "existing_entity" | "new_entity";
  existing_entity_id?: number;
  proposed_name?: string;
  proposed_description?: string;
  distinguishing_question?: string;
  target_answer?: KnownAnswerValue;
  wrong_answer?: KnownAnswerValue;
}
