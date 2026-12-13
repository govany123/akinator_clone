export interface AdminSessionResponse {
  authenticated: boolean;
  expires_at: number;
  csrf_token: string;
}

export interface AdminOverview {
  entities_count: number;
  questions_count: number;
  kb_version: number;
  pending_entity_proposals: number;
  pending_question_proposals: number;
  pending_weight_proposals: number;
}

export interface EntityProposalItem {
  id: number;
  name: string;
  normalized_name: string;
  description: string;
  status: string;
  approved_entity_id: number | null;
  first_game_id: string | null;
  submission_id: number | null;
  reviewer_note: string | null;
  created_at: string;
  reviewed_at: string | null;
}

export interface QuestionProposalItem {
  id: number;
  text: string;
  normalized_text: string;
  status: string;
  approved_question_id: number | null;
  first_game_id: string | null;
  submission_id: number | null;
  reviewer_note: string | null;
  created_at: string;
  reviewed_at: string | null;
}

export interface WeightProposalItem {
  proposal_id: number;
  entity: string;
  description: string;
  question: string;
  proposed_answer: string;
  proposed_weight: number;
  source: string;
  created_at: string;
  ai_review: {
    verdict: string;
    confidence: string;
    evidence: string | null;
  } | null;
}

export type LabAnswerValue = "yes" | "probably_yes" | "probably_no" | "no" | "unknown";

export interface LabEntitySummary {
  id: number;
  name: string;
  description: string;
  known_count: number;
  total_questions: number;
  coverage_pct: number;
  is_real_person: boolean | null;
  category: string;
}

export interface LabEntityAnswerRow {
  question_id: number;
  question_text: string;
  state: string;
  weight: number | null;
  count: number;
  answer_label: string;
  answer_label_ar: string;
  issue_type: "none" | "missing" | "contradiction" | "suspicious" | "non_discrete";
  issue_reason: string | null;
  confidence: number | null;
  suggested_weight: number | null;
  suggested_answer: LabAnswerValue | null;
}

export interface LabEntityAnswersResponse {
  entity: {
    id: number;
    name: string;
    description: string;
    category: string;
    is_real_person: boolean | null;
    known_count: number;
    missing_count: number;
    suspicious_count: number;
    total_questions: number;
    coverage_pct: number;
  };
  summary: {
    total: number;
    known: number;
    missing: number;
    suspicious: number;
  };
  items: LabEntityAnswerRow[];
}

export interface GeminiPromptResponse {
  mode: "entity" | "selected_questions" | "batch_entities";
  entity_count: number;
  question_count: number;
  prompt: string;
}

export interface GeminiParsedItem {
  index: number;
  status: "new_fill" | "changed" | "conflict" | "unchanged" | "invalid";
  entity_id: number | null;
  entity_name: string;
  question_id: number | null;
  question_text: string;
  current_answer: string | null;
  current_answer_ar: string;
  current_weight: number | null;
  current_state: string | null;
  proposed_answer: LabAnswerValue | null;
  proposed_answer_ar: string;
  proposed_weight: number | null;
  proposed_state: string | null;
  confidence: number | null;
  evidence: string;
  source_urls: string[];
  warnings: string[];
  errors: string[];
}

export interface GeminiParseResponse {
  summary: {
    total: number;
    valid: number;
    new_fill: number;
    changed: number;
    conflict: number;
    unchanged: number;
    invalid: number;
  };
  items: GeminiParsedItem[];
  parse_errors: string[];
}

export interface LabCorrectionInput {
  entity_id: number;
  question_id: number;
  answer: LabAnswerValue | number;
  source: "manual_edit" | "gemini_import" | "quality_suggestion";
  evidence?: string;
  source_urls?: string[];
  confidence?: number;
  note?: string;
}

export interface LabQualityReport {
  overview: {
    entities: number;
    real_person_entities: number;
    questions: number;
    weight_rows: number;
    missing_pairs: number;
    weight_states: Record<string, number>;
    avg_known_per_entity: number;
    avg_known_per_real_entity: number;
  };
  duplicate_entities: Array<{
    priority: string;
    confidence: number;
    keep_entity_id: number;
    keep_entity_name: string;
    merge_entity_id: number;
    merge_entity_name: string;
    reason: string;
    stats: Record<string, number>;
  }>;
  duplicate_questions: Array<{
    priority: string;
    confidence: number;
    keep_question_id: number;
    keep_question_text: string;
    retire_question_id: number;
    retire_question_text: string;
    reason: string;
    stats: Record<string, number>;
  }>;
  poor_coverage_questions: {
    summary: Record<string, number>;
    items: Record<string, Array<{
      question_id: number;
      text: string;
      reason: string;
      stats: { known_count: number; coverage_pct: number; pos_ge_075: number; neg_le_025: number };
    }>>;
  };
  hard_to_distinguish_entities: {
    total_hard_pairs: number;
    real_person_hard_pairs: number;
    confusion_clusters: Array<{
      priority: string;
      member_count: number;
      members: Array<{ id: number; name: string; known_count: number }>;
      reason: string;
    }>;
    top_pairs: Array<{
      priority: string;
      entity_a_id: number;
      entity_a_name: string;
      entity_b_id: number;
      entity_b_name: string;
      reason: string;
      stats: Record<string, number>;
    }>;
    sparse_entities_lt_25: Array<{
      entity_id: number;
      name: string;
      known_count: number;
      is_real_person: boolean;
    }>;
  };
  inconsistent_patterns: Array<{
    priority: string;
    confidence: number;
    entity_id: number;
    entity_name: string;
    question_ids: number[];
    summary: string;
    reason: string;
  }>;
  suggested_corrections: {
    weight_normalizations: Array<{
      priority: string;
      confidence: number;
      entity_id: number;
      entity_name: string;
      question_id: number;
      question_text: string;
      current_weight: number;
      suggested_weight: number;
      reason: string;
    }>;
    missing_knowledge_backfill_queue: Array<{
      priority: string;
      confidence: number;
      entity_id: number;
      entity_name: string;
      question_id: number;
      question_text: string;
      suggested_weight_for_review: number | null;
      reason: string;
    }>;
    cluster_splitting_questions: Array<{
      priority: string;
      cluster_label: string;
      member_count: number;
      sample_members: string[];
      suggested_distinguishing_questions: string[];
      reason: string;
    }>;
  };
}

export interface LabHistoryItem {
  id: number;
  action: string;
  target_type: string;
  entity_id: number | null;
  question_id: number | null;
  target_label: string;
  old_value: Record<string, unknown> | null;
  new_value: Record<string, unknown> | null;
  source: string;
  evidence: string;
  source_urls: string[];
  reviewer_action: string;
  note: string;
  created_at: string;
  can_rollback: boolean;
  is_rolled_back: boolean;
}
