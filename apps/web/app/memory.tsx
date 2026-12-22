"use client";

import { useEffect, useState } from "react";
import { call, message } from "./api";

export type Proposal = {
  id: string;
  conversation_id: string | null;
  status: "pending" | "approved";
  title: string;
  body: string;
  tags: string[];
  project: string | null;
  folder: string;
  similar: string[];
  payload_sha256: string;
};

type Item = {
  id: string;
  title: string;
  body: string;
  tags: string[];
  project: string | null;
  origin: string;
  version: number;
  vault_path: string;
  missing: boolean;
};

type Decide = (item: Proposal, decision: "approve" | "reject") => Promise<void>;

/** The note as plain text, because rendering could hide a part of what gets saved. */
export function ProposalCard({ item, onDecide }: { item: Proposal; onDecide: Decide }) {
  const [busy, setBusy] = useState(false);

  async function decide(decision: "approve" | "reject") {
    setBusy(true);
    await onDecide(item, decision);
    setBusy(false);
  }

  return (
    <section className="panel proposal" aria-label={`Notatka do zatwierdzenia: ${item.title}`}>
      <h2>{item.title}</h2>
      <p className="note" tabIndex={0}>
        {item.body}
      </p>
      <p className="muted">
        Folder w Obsidianie: {item.folder}
        {item.tags.length > 0 && ` · Tagi: ${item.tags.join(", ")}`}
      </p>
      {item.similar.length > 0 && (
        <p className="muted">Podobne notatki, które już masz: {item.similar.join(" · ")}. Ta nowa ich nie zmieni.</p>
      )}
      {item.status === "approved" ? (
        <p role="status">Zatwierdzone. Czeka na zapis w Obsidianie…</p>
      ) : (
        <div>
          <button disabled={busy} onClick={() => decide("approve")}>
            Zatwierdź
          </button>
          <button className="quiet" disabled={busy} onClick={() => decide("reject")}>
            Odrzuć
          </button>
        </div>
      )}
    </section>
  );
}

export function Memory(props: {
  proposals: Proposal[];
  error: string;
  onDecide: Decide;
  onDelete: (id: string) => Promise<boolean>;
}) {
  const { proposals, error, onDecide, onDelete } = props;
  const [items, setItems] = useState<Item[]>();
  const [failed, setFailed] = useState("");

  useEffect(() => {
    const load = () =>
      call<{ items: Item[] }>("/memories").then(
        (r) => {
          setItems(r.items);
          setFailed("");
        },
        (e) => setFailed(message(e)),
      );
    void load();
    // Edits made in Obsidian show up here too.
    const timer = setInterval(load, 15_000);
    return () => clearInterval(timer);
  }, [proposals]);

  async function remove(item: Item) {
    if (!confirm(`Zapomnieć „${item.title}”? Plik trafi do folderu .trash w vaulcie.`)) return;
    if (await onDelete(item.id)) setItems((all) => all?.filter((i) => i.id !== item.id));
  }

  return (
    <main className="messages memory">
      <h2>Pamięć</h2>
      <p role="alert" className="error">
        {error || failed}
      </p>
      {proposals.map((p) => (
        <ProposalCard key={p.id} item={p} onDecide={onDecide} />
      ))}
      {items?.length === 0 && !proposals.length && (
        <p className="muted">
          Nic tu jeszcze nie ma. Kliknij „Zapamiętaj” pod odpowiedzią albo zacznij wiadomość od „Zapamiętaj”.
        </p>
      )}
      {items?.map((item) => (
        <details key={item.id}>
          <summary>
            {item.project && <span className="tag">{item.project}</span>}
            {item.title}
            {item.missing && <span className="error"> · brak pliku, notatka nie jest używana</span>}
          </summary>
          <p className="note">{item.body}</p>
          <p className="muted">
            {item.vault_path}
            {item.version > 1 && ` · wersja ${item.version}`}
            {item.origin === "vault_edit" && " · zmieniona w Obsidianie"}
          </p>
          <button className="quiet" onClick={() => remove(item)}>
            Zapomnij
          </button>
        </details>
      ))}
    </main>
  );
}
