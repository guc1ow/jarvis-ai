"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";

type User = { login: string; role: string; csrf_token: string };
type Ready = { database: boolean; worker: boolean };

const MESSAGES: Record<string, string> = {
  not_authenticated: "Zły login albo hasło.",
  rate_limited: "Za dużo nieudanych prób. Spróbuj za 5 minut.",
  forbidden: "Zły adres strony. Otwórz JARVIS-a dokładnie pod adresem, który podał start.sh.",
};
const OFFLINE = "Serwer nie odpowiada. Sprawdź, czy kontenery działają.";

async function failure(r: Response) {
  const code = (await r.json().catch(() => null))?.error?.code;
  return MESSAGES[code] ?? OFFLINE;
}

export default function Home() {
  const [user, setUser] = useState<User | null>();
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const r = await fetch("/api/v1/session");
      if (r.ok) setUser(await r.json());
      else if (r.status === 401) setUser(null);
      else setError(OFFLINE);
    } catch {
      setError(OFFLINE);
    }
  }, []);

  useEffect(() => void load(), [load]);

  if (user) return <Shell user={user} onLogout={() => setUser(null)} />;
  if (user === null) return <Login onLogin={setUser} />;
  return (
    <main className="center" aria-busy={!error}>
      {error ? (
        <div role="alert">
          <p>{error}</p>
          <button onClick={load}>Spróbuj ponownie</button>
        </div>
      ) : (
        <p>Łączenie…</p>
      )}
    </main>
  );
}

function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      const r = await fetch("/api/v1/session", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ login: form.get("login"), password: form.get("password") }),
      });
      if (r.ok) return onLogin(await r.json());
      setError(await failure(r));
    } catch {
      setError(OFFLINE);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="center">
      <form className="panel" onSubmit={submit}>
        <h1>JARVIS</h1>
        <label>
          Login
          <input name="login" autoComplete="username" autoCapitalize="none" required autoFocus />
        </label>
        <label>
          Hasło
          <input name="password" type="password" autoComplete="current-password" required />
        </label>
        <p role="alert" className="error">
          {error}
        </p>
        <button disabled={busy}>{busy ? "Logowanie…" : "Zaloguj"}</button>
      </form>
    </main>
  );
}

function Shell({ user, onLogout }: { user: User; onLogout: () => void }) {
  const [ready, setReady] = useState<Ready | null>();
  const [error, setError] = useState("");

  useEffect(() => {
    const check = async () => {
      try {
        // 503 also carries the details
        const body = await (await fetch("/api/v1/health/ready")).json();
        setReady("database" in body ? body : null);
      } catch {
        setReady(null);
      }
    };
    void check();
    const timer = setInterval(check, 10_000);
    return () => clearInterval(timer);
  }, []);

  async function logOut() {
    setError("");
    try {
      const r = await fetch("/api/v1/session", { method: "DELETE", headers: { "x-csrf-token": user.csrf_token } });
      // 401: the session is already over
      if (r.ok || r.status === 401) return onLogout();
    } catch {}
    setError("Nie udało się wylogować. Sesja nadal działa, spróbuj jeszcze raz.");
  }

  return (
    <>
      <header>
        <h1>JARVIS</h1>
        <span>{user.login}</span>
        <button className="quiet" onClick={logOut}>
          Wyloguj
        </button>
      </header>
      <main className="content">
        <p role="alert" className="error">
          {error}
        </p>
        <section className="panel" aria-labelledby="status">
          <h2 id="status">Stan systemu</h2>
          <dl>
            <Row name="API" ok={ready === undefined ? undefined : ready !== null} />
            <Row name="Baza danych" ok={ready === undefined ? undefined : ready?.database === true} />
            <Row name="Worker" ok={ready === undefined ? undefined : ready?.worker === true} />
          </dl>
        </section>
      </main>
    </>
  );
}

function Row({ name, ok }: { name: string; ok?: boolean }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd data-ok={ok}>{ok === undefined ? "Sprawdzam…" : ok ? "Działa" : "Nie działa"}</dd>
    </div>
  );
}
