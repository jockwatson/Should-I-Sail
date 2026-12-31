import type {
  AgentChatResponse,
  AssessmentBatchResponse,
  LocaleSearchResult,
  SailingLocation,
  UnitSystem,
  UserProfile,
} from "../types";

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  token?: string,
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 204) {
    return undefined as T;
  }
  const data = await resp.json();
  if (!resp.ok) {
    const msg = data?.error?.message ?? data?.detail ?? `Request failed (${resp.status})`;
    throw new Error(String(msg));
  }
  return data as T;
}

export async function fetchDemoAssessment(
  unitSystem: UnitSystem,
  durationHours: number,
  startOffsetHours: number,
): Promise<AssessmentBatchResponse> {
  const qs = new URLSearchParams({
    unit_system: unitSystem,
    duration_hours: String(durationHours),
    start_offset_hours: String(startOffsetHours),
  });
  return apiFetch<AssessmentBatchResponse>(`/api/v1/demo/assess?${qs.toString()}`);
}

export async function fetchProfile(token: string): Promise<UserProfile> {
  return apiFetch<UserProfile>("/api/v1/profile", {}, token);
}

export async function updateProfile(
  token: string,
  patch: Partial<UserProfile>,
): Promise<UserProfile> {
  return apiFetch<UserProfile>(
    "/api/v1/profile",
    { method: "PUT", body: JSON.stringify(patch) },
    token,
  );
}

export async function listLocations(token: string): Promise<SailingLocation[]> {
  return apiFetch<SailingLocation[]>("/api/v1/locations", {}, token);
}

export async function searchUkLocations(query: string): Promise<LocaleSearchResult[]> {
  const qs = new URLSearchParams({ q: query, limit: "8" });
  return apiFetch<LocaleSearchResult[]>(`/api/v1/locations/search?${qs.toString()}`);
}

export async function createLocation(
  token: string,
  loc: { name: string; latitude: number; longitude: number; is_coastal?: boolean },
): Promise<SailingLocation> {
  return apiFetch<SailingLocation>(
    "/api/v1/locations",
    { method: "POST", body: JSON.stringify(loc) },
    token,
  );
}

export async function deleteLocation(token: string, locationId: string): Promise<void> {
  await apiFetch<void>(`/api/v1/locations/${locationId}`, { method: "DELETE" }, token);
}

export async function assessLocations(
  token: string,
  payload: {
    duration_hours: number;
    unit_system: UnitSystem;
    start_iso_utc?: string;
    force_refresh?: boolean;
  },
): Promise<AssessmentBatchResponse> {
  return apiFetch<AssessmentBatchResponse>(
    "/api/v1/assess",
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}

export async function sendChatMessage(
  token: string,
  payload: {
    session_id?: string | null;
    message: string;
    unit_system: UnitSystem;
    duration_hours: number;
  },
): Promise<AgentChatResponse> {
  return apiFetch<AgentChatResponse>(
    "/api/v1/chat",
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}

export async function confirmHitlAction(
  token: string,
  payload: { session_id: string; confirmation_id: string; approved: boolean },
): Promise<AgentChatResponse> {
  return apiFetch<AgentChatResponse>(
    "/api/v1/chat/confirm",
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}
