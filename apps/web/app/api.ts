export type User = { login: string; role: string; csrf_token: string };

const OFFLINE = "Serwer nie odpowiada. Sprawdź, czy kontenery działają.";
const MESSAGES: Record<string, string> = {
  rate_limited: "Za dużo nieudanych prób. Spróbuj za 5 minut.",
  forbidden: "Zły adres strony. Otwórz JARVIS-a dokładnie pod adresem, który podał start.sh.",
  conflict: "JARVIS jeszcze odpowiada w tej rozmowie. Poczekaj albo go zatrzymaj.",
  not_found: "Tego już nie ma.",
  project_exists: "Projekt o tej nazwie już istnieje.",
  approval_expired: "Ta propozycja wygasła. Poproś o notatkę jeszcze raz.",
  approval_changed: "To nie jest treść, którą widzisz. Odśwież stronę.",
  already_decided: "Ta propozycja jest już rozstrzygnięta.",
  voice_unavailable: "Rozpoznawanie mowy nie działa. Uruchom scripts/start.sh i sprawdź, co wypisze na końcu.",
  recording_too_long: "Nagranie jest za długie. Limit to 60 sekund.",
  invalid_request: "Serwer nie przyjął tych danych. Mogą być za długie.",
};

export class ApiError extends Error {
  constructor(
    public status: number,
    code?: string,
  ) {
    super(MESSAGES[code ?? ""] ?? OFFLINE);
  }
}

/** Calls the API. Throws ApiError with a message for the user; status 0 means no connection. */
export async function call<T = void>(
  path: string,
  { method = "GET", body, user, headers }: { method?: string; body?: unknown; user?: User; headers?: HeadersInit } = {},
): Promise<T> {
  const clip = body instanceof Blob;
  const r = await fetch(`/api/v1${path}`, {
    method,
    headers: { "content-type": clip ? body.type : "application/json", ...(user && { "x-csrf-token": user.csrf_token }), ...headers },
    body: clip || body === undefined ? body : JSON.stringify(body),
  }).catch(() => {
    throw new ApiError(0);
  });
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, data?.error?.code);
  return data;
}

export const message = (e: unknown) => (e instanceof ApiError ? e.message : OFFLINE);
export const loggedOut = (e: unknown) => e instanceof ApiError && e.status === 401;
