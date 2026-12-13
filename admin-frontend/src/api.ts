import type {
  AdminOverview,
  AdminSessionResponse,
  EntityProposalItem,
  GeminiParseResponse,
  GeminiPromptResponse,
  LabCorrectionInput,
  LabEntityAnswersResponse,
  LabEntitySummary,
  LabHistoryItem,
  LabQualityReport,
  QuestionProposalItem,
  WeightProposalItem,
} from "./types";

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || "";
const API_BASE = RAW_BASE.trim().replace(/\/+$/, "");

let inMemoryCsrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token;
}

export class AdminApiError extends Error {
  status: number;
  isUnauthorized: boolean;

  constructor(status: number, message: string) {
    super(message);
    this.name = "AdminApiError";
    this.status = status;
    this.isUnauthorized = status === 401;
  }
}

async function adminRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 15000);
  const method = (init?.method || "GET").toUpperCase();

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      credentials: "include",
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...(method !== "GET" && inMemoryCsrfToken ? { "X-CSRF-Token": inMemoryCsrfToken } : {}),
        ...(init?.headers || {}),
      },
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new AdminApiError(0, "انتهت مهلة الاتصال بالخادم.");
    }
    throw new AdminApiError(0, "تعذّر الاتصال بخادم الإدارة.");
  } finally {
    window.clearTimeout(timeoutId);
  }

  let data: unknown = null;
  let parseFailed = false;
  try {
    data = await response.json();
  } catch {
    parseFailed = true;
    data = null;
  }

  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data && typeof (data as { detail: unknown }).detail === "string"
        ? (data as { detail: string }).detail
        : `خطأ من الخادم (${response.status})`;
    if (response.status === 401) {
      setCsrfToken(null);
    }
    throw new AdminApiError(response.status, detail);
  }

  if (parseFailed || data === null) {
    throw new AdminApiError(response.status, "استجابة غير صالحة من الخادم.");
  }

  return data as T;
}

export async function loginAdmin(password: string): Promise<AdminSessionResponse> {
  const res = await adminRequest<AdminSessionResponse>("/api/admin/auth/login", {
    method: "POST",
    body: JSON.stringify({ password }),
  });
  setCsrfToken(res.csrf_token);
  return res;
}

export async function getAdminSession(): Promise<AdminSessionResponse> {
  const res = await adminRequest<AdminSessionResponse>("/api/admin/auth/session");
  setCsrfToken(res.csrf_token);
  return res;
}

export async function logoutAdmin(): Promise<void> {
  try {
    await adminRequest<{ authenticated: boolean }>("/api/admin/auth/logout", {
      method: "POST",
    });
  } finally {
    setCsrfToken(null);
  }
}

export function fetchAdminOverview(): Promise<AdminOverview> {
  return adminRequest<AdminOverview>("/api/admin/overview");
}

export function fetchEntityProposals(status = "pending"): Promise<{ items: EntityProposalItem[]; count: number }> {
  return adminRequest<{ items: EntityProposalItem[]; count: number }>(
    `/api/admin/proposals/entities?status=${encodeURIComponent(status)}`,
  );
}

export function reviewEntityProposal(
  proposalId: number,
  payload: {
    decision: "approve" | "merge_existing" | "reject";
    target_entity_id?: number;
    name_override?: string;
    description_override?: string;
    note?: string;
  },
): Promise<{ status: string; approved_entity_id: number | null }> {
  return adminRequest(`/api/admin/proposals/entities/${proposalId}/review`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchQuestionProposals(status = "pending"): Promise<{ items: QuestionProposalItem[]; count: number }> {
  return adminRequest<{ items: QuestionProposalItem[]; count: number }>(
    `/api/admin/proposals/questions?status=${encodeURIComponent(status)}`,
  );
}

export function reviewQuestionProposal(
  proposalId: number,
  payload: {
    decision: "approve" | "merge_existing" | "reject";
    target_question_id?: number;
    text_override?: string;
    note?: string;
  },
): Promise<{ status: string; approved_question_id: number | null }> {
  return adminRequest(`/api/admin/proposals/questions/${proposalId}/review`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchWeightProposals(): Promise<{ items: WeightProposalItem[]; count: number }> {
  return adminRequest<{ items: WeightProposalItem[]; count: number }>("/api/admin/proposals/weights");
}

export function reviewWeightProposal(
  proposalId: number,
  payload: {
    decision: "approve" | "reject" | "defer";
    corrected_weight?: number;
    note?: string;
    apply_mode?: "merge" | "set";
    mark_not_applicable?: boolean;
  },
): Promise<{ status: string; proposal_id: number }> {
  return adminRequest(`/api/admin/proposals/weights/${proposalId}/review`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function searchLabEntities(
  query = "",
  limit = 30,
): Promise<{ items: LabEntitySummary[]; count: number }> {
  return adminRequest<{ items: LabEntitySummary[]; count: number }>(
    `/api/admin/lab/entities?q=${encodeURIComponent(query)}&limit=${encodeURIComponent(String(limit))}`,
  );
}

export function fetchLabEntityAnswers(
  entityId: number,
  filter: "all" | "missing" | "suspicious" | "known" = "all",
  query = "",
): Promise<LabEntityAnswersResponse> {
  return adminRequest<LabEntityAnswersResponse>(
    `/api/admin/lab/entities/${entityId}/answers?filter=${encodeURIComponent(filter)}&q=${encodeURIComponent(query)}`,
  );
}

export function buildGeminiPrompt(payload: {
  mode: "entity" | "selected_questions" | "batch_entities";
  entity_id?: number;
  entity_ids?: number[];
  question_ids?: number[];
  include_existing?: boolean;
  max_questions?: number;
}): Promise<GeminiPromptResponse> {
  return adminRequest<GeminiPromptResponse>("/api/admin/lab/gemini/prompt", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function parseGeminiResponse(rawText: string): Promise<GeminiParseResponse> {
  return adminRequest<GeminiParseResponse>("/api/admin/lab/gemini/parse", {
    method: "POST",
    body: JSON.stringify({ raw_text: rawText }),
  });
}

export function applyLabCorrections(
  corrections: LabCorrectionInput[],
  reviewerNote = "",
): Promise<{ applied_count: number; kb_version: number }> {
  return adminRequest<{ applied_count: number; kb_version: number }>("/api/admin/lab/corrections/apply", {
    method: "POST",
    body: JSON.stringify({ corrections, reviewer_note: reviewerNote }),
  });
}

export function fetchLabQualityReport(): Promise<LabQualityReport> {
  return adminRequest<LabQualityReport>("/api/admin/lab/quality");
}

export function fetchLabHistory(
  limit = 100,
  entityId?: number,
): Promise<{ items: LabHistoryItem[]; count: number }> {
  const entPart = entityId !== undefined ? `&entity_id=${encodeURIComponent(String(entityId))}` : "";
  return adminRequest<{ items: LabHistoryItem[]; count: number }>(
    `/api/admin/lab/history?limit=${encodeURIComponent(String(limit))}${entPart}`,
  );
}

export function rollbackLabChange(
  auditId: number,
  note = "",
): Promise<{ status: string; audit_id: number; kb_version: number }> {
  return adminRequest<{ status: string; audit_id: number; kb_version: number }>(
    `/api/admin/lab/history/${auditId}/rollback`,
    {
      method: "POST",
      body: JSON.stringify({ note }),
    },
  );
}
