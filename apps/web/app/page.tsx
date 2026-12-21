"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { call, loggedOut, message, type User } from "./api";
import { Chat } from "./chat";

export default function Home() {
  const [user, setUser] = useState<User | null>();
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      setUser(await call<User>("/session"));
    } catch (e) {
      if (loggedOut(e)) setUser(null);
      else setError(message(e));
    }
  }, []);

  useEffect(() => void load(), [load]);

  if (user) return <Chat user={user} onLogout={() => setUser(null)} />;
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
      const body = { login: form.get("login"), password: form.get("password") };
      onLogin(await call<User>("/session", { method: "POST", body }));
    } catch (e) {
      setError(loggedOut(e) ? "Zły login albo hasło." : message(e));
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
