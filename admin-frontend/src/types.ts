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
