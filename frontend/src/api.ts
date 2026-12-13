import type {
  AnswerValue,
  EntitySearchResponse,
  FailedGuessRequest,
  GameStateResponse,
} from "./types";

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || "";
const API_BASE = RAW_BASE.trim().replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  isNetwork: boolean;

  constructor(status: number, message: string, isNetwork = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isNetwork = isNetwork;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${API_BASE}${path}`;
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...(init?.headers || {}),
      },
    });
  } catch {
    throw new ApiError(0, "تعذّر الاتصال بالخادم. تحقق من الإنترنت وحاول مرة أخرى.", true);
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
    throw new ApiError(response.status, detail);
  }

  if (parseFailed || data === null) {
    throw new ApiError(
      response.status,
      "استجابة غير صالحة من الخادم. تأكد من إعداد رابط الـ API وحاول مرة أخرى.",
    );
  }

  return data as T;
}

export function startGame(): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>("/api/game/start", { method: "POST" });
}

export function getSession(sessionId: string): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}`);
}

export function submitAnswer(
  sessionId: string,
  questionId: number,
  answerValue: AnswerValue,
): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}/answer`, {
    method: "POST",
    body: JSON.stringify({ question_id: questionId, answer_value: answerValue }),
  });
}

export function respondToGuess(
  sessionId: string,
  isCorrect: boolean,
  endNowOnWrong = false,
): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}/guess`, {
    method: "POST",
    body: JSON.stringify({ is_correct: isCorrect, end_now_on_wrong: endNowOnWrong }),
  });
}

export function undoLastStep(sessionId: string): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}/undo`, {
    method: "POST",
  });
}

export function abandonSession(sessionId: string): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}/abandon`, {
    method: "POST",
  });
}

export function submitFailedGuess(
  sessionId: string,
  payload: FailedGuessRequest,
): Promise<GameStateResponse> {
  return requestJson<GameStateResponse>(`/api/game/${encodeURIComponent(sessionId)}/failed-guess`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function searchEntities(query: string, limit = 15): Promise<EntitySearchResponse> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return requestJson<EntitySearchResponse>(`/api/entities/search?${params.toString()}`);
}
