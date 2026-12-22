"use client";

import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ApiError, call, loggedOut, message, type User } from "./api";
import { Memory, type Proposal, ProposalCard } from "./memory";
import { Mic, Speaker, VoiceChoice, voices } from "./voice";

type Conversation = { id: string; title: string | null; project_id: string | null };
type Project = { id: string; name: string };
type Source = { id: string; position: number; url: string; title: string; published_on: string | null; query: string };
type Message = {
  id: number;
  role: "user" | "assistant";
  text: string;
  complete: boolean;
  model: string | null;
  route_reason: string | null;
  cost_microusd: number | null;
  sources: Source[] | null;
  memories: { id: string; title: string }[] | null;
};
type Model = { id: string; label: string; state: string };
type Usage = { spent_microusd: number; daily_limit_microusd: number };
type Live = { taskId: string; text: string; model?: string; reason?: string; queries?: string[]; drafting?: boolean };

const NO_MODEL =
  "Żaden model nie jest podłączony. Wklej klucz do pliku secrets/anthropic_api_key albo secrets/openai_api_key " +
  "i uruchom scripts/start.sh. Możesz też włączyć serwer w LM Studio i wybrać model lokalny.";

const FAILED: Record<string, string> = {
  budget_exceeded_daily: "Dzienny limit wydatków nie pozwala na to wywołanie. Możesz go podnieść w menu.",
  budget_exceeded_task: "Ta odpowiedź przekroczyłaby limit kosztu jednego zadania.",
  provider_auth: "Dostawca odrzucił klucz API. Sprawdź plik z kluczem i uruchom scripts/start.sh.",
  provider_rate_limited: "Dostawca modelu ogranicza liczbę zapytań. Spróbuj za chwilę.",
  provider_unavailable: "Model nie odpowiada. Spróbuj za chwilę albo wybierz inny.",
  provider_bad_request: "Dostawca nie przyjął tego zapytania. Wybierz inny model albo zacznij nową rozmowę.",
  provider_interrupted: "Połączenie z modelem zerwało się w trakcie odpowiedzi.",
  no_model: NO_MODEL,
  search_not_configured:
    "Wyszukiwanie nie ma klucza. Wklej klucz Perplexity do pliku secrets/perplexity_api_key i uruchom scripts/start.sh.",
  search_auth: "Perplexity odrzuciło klucz albo skończyły się środki na koncie.",
  search_rate_limited: "Perplexity ogranicza liczbę zapytań. Spróbuj za chwilę.",
  search_unavailable: "Wyszukiwarka nie odpowiada, więc nie ma odpowiedzi. Spróbuj za chwilę.",
  search_bad_request: "Wyszukiwarka nie przyjęła zapytania. Napisz pytanie inaczej.",
  search_empty: "Wyszukiwarka nic nie znalazła. Napisz pytanie inaczej.",
  nothing_to_remember: "Model nie znalazł tu niczego do zapamiętania.",
  secret_in_note:
    "Notatka wyglądała na hasło, klucz albo numer karty, więc nie powstała. Trzymaj takie rzeczy w menedżerze haseł.",
  hermes_off: "Hermes jest wyłączony. Włączysz go poleceniem JARVIS_HERMES=1 scripts/start.sh.",
  hermes_unavailable: "Hermes nie odpowiada. Spróbuj za chwilę albo uruchom scripts/start.sh.",
  hermes_busy: "Hermes ma teraz za dużo zadań. Spróbuj za chwilę.",
  hermes_lost: "Hermes zrestartował się w trakcie i zgubił to zadanie. Wyślij je jeszcze raz.",
  hermes_no_model:
    "Hermes nie ma klucza do tego modelu. Wklej go do pliku secrets/hermes_anthropic_api_key albo " +
    "secrets/hermes_openai_api_key i uruchom scripts/start.sh, albo wybierz model lokalny.",
  hermes_failed: "Hermes nie dokończył zadania. Sprawdź jego klucz i środki na koncie dostawcy.",
  hermes_local_failed:
    "Model lokalny nie poradził sobie z zadaniem Hermesa. W LM Studio ustaw mu kontekst co najmniej 64 000 tokenów.",
  hermes_no_search:
    "Hermes niczego nie znalazł w sieci, więc odrzuciłem jego odpowiedź: byłaby z głowy modelu. Spróbuj jeszcze raz.",
  hermes_asked: "Hermes chciał zgody albo dodatkowej odpowiedzi, więc został zatrzymany. Napisz zadanie dokładniej.",
  hermes_tool: "Hermes sięgnął po niedozwolone narzędzie, więc został zatrzymany.",
  refused: "Model odmówił odpowiedzi.",
  empty_answer: "Model zwrócił pustą odpowiedź.",
  timeout: "Odpowiedź trwała za długo i została przerwana.",
};

const STATES: Record<string, string> = {
  not_configured: "brak klucza",
  auth: "zły klucz",
  rate_limited: "limit zapytań",
  unavailable: "nie działa",
};

const REASONS: Record<string, string> = {
  user_override: "Twój wybór",
  short_chat: "krótka rozmowa",
  long_message: "długa wiadomość",
  hard_work: "trudniejsze zadanie",
  research: "szukanie w sieci",
  no_cheap_model: "tani model niedostępny",
  no_strong_model: "mocny model niedostępny",
};

function reasonText(reason: string) {
  const [kind, why] = reason.split(":");
  if (kind === "fallback") return `zapasowy: ${STATES[why] ?? "błąd pierwszego modelu"}`;
  return REASONS[why ?? kind] ?? reason;
}

function usd(micro: number) {
  const digits = micro > 0 && micro < 10_000 ? 4 : 2;
  return (micro / 1e6).toLocaleString("pl-PL", { style: "currency", currency: "USD", minimumFractionDigits: digits });
}

const CITE = "#cite-";
const hostOf = (url: string) => (URL.canParse(url) ? new URL(url).host : "");

function showSource(id: string) {
  const el = document.getElementById(`source-${id}`) as HTMLDetailsElement | null;
  if (!el) return;
  el.closest<HTMLDetailsElement>("details.sources")!.open = true;
  el.open = true;
  el.scrollIntoView({ block: "nearest" });
  el.querySelector("summary")?.focus({ preventScroll: true });
}

// Turns [1] into a link to its source, but not inside code.
function withLinks(text: string, sources: Source[]) {
  return text.replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`|\[(\d{1,3})\](?!\()/g, (all, n) => {
    const source = n && sources.find((s) => s.position === Number(n));
    return source ? `[${n}](${CITE}${source.id})` : all;
  });
}

// Always shows where a link really goes: its text comes from a model and could say anything.
function Link({ href = "", children }: { href?: string; children?: React.ReactNode }) {
  if (href.startsWith(CITE)) {
    const id = href.slice(CITE.length);
    return (
      <button className="cite" aria-label={`Źródło ${children}`} onClick={() => showSource(id)}>
        {children}
      </button>
    );
  }
  const host = hostOf(href);
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
      {host && !String(children).includes(host) && ` (${host})`}
    </a>
  );
}

// react-markdown shows raw HTML as text. Images become links: loading one could carry data out of the chat.
const markdown: Components = {
  a: ({ href, children }) => <Link href={href}>{children}</Link>,
  img: ({ src, alt }) => <Link href={typeof src === "string" ? src : ""}>{alt || "obraz"}</Link>,
  table: ({ children }) => (
    <div className="scroll" tabIndex={0}>
      <table>{children}</table>
    </div>
  ),
};

function Answer({ text, sources = [] }: { text: string; sources?: Source[] | null }) {
  return (
    <div className="answer">
      <Markdown remarkPlugins={[remarkGfm]} components={markdown}>
        {withLinks(text, sources ?? [])}
      </Markdown>
    </div>
  );
}

function Sources({ items }: { items: Source[] }) {
  return (
    <details className="sources">
      <summary>Źródła ({items.length})</summary>
      <p className="muted">Zapytania wysłane do Perplexity: {items[0].query.split("\n").join(" · ")}</p>
      <ol>
        {items.map((s) => (
          <SourceItem key={s.id} source={s} />
        ))}
      </ol>
    </details>
  );
}

function SourceItem({ source }: { source: Source }) {
  const [excerpt, setExcerpt] = useState<string>();

  async function load(open: boolean) {
    if (!open || excerpt) return;
    try {
      setExcerpt((await call<{ excerpt: string }>(`/sources/${source.id}`)).excerpt);
    } catch (e) {
      setExcerpt(message(e));
    }
  }

  return (
    <li value={source.position}>
      <details id={`source-${source.id}`} onToggle={(e) => load(e.currentTarget.open)}>
        <summary>
          {source.title}
          <span className="muted">
            {" "}
            {hostOf(source.url)} · {source.published_on ?? "data nieznana"}
          </span>
        </summary>
        <p>
          <a href={source.url} target="_blank" rel="noopener noreferrer">
            Otwórz stronę
          </a>
        </p>
        <blockquote>{excerpt ?? "Wczytuję…"}</blockquote>
      </details>
    </li>
  );
}

export function Chat({ user, onLogout }: { user: User; onLogout: () => void }) {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [older, setOlder] = useState<string | null>(null);
  const [current, setCurrent] = useState(() => location.hash.slice(1) || null); // survives a page reload
  const [items, setItems] = useState<Message[]>([]);
  const [live, setLive] = useState<Live | null>(null);
  const [failed, setFailed] = useState("");
  const [error, setError] = useState("");
  const [models, setModels] = useState<Model[]>([]);
  const [model, setModel] = useState("");
  const [search, setSearch] = useState("unknown");
  const [research, setResearch] = useState(false);
  const [hermes, setHermes] = useState("off");
  const [delegate, setDelegate] = useState(false); // hand the message to Hermes
  const [usage, setUsage] = useState<Usage>();
  const [system, setSystem] = useState<string>();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [menu, setMenu] = useState(false);
  const [sent, setSent] = useState(0);
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState(""); // of the next new conversation
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [showMemory, setShowMemory] = useState(false);
  const [heard, setHeard] = useState(""); // a spoken message that waits until the interrupted answer has stopped
  const [hint, setHint] = useState("");
  const [speaking, setSpeaking] = useState(false);
  const [speaker] = useState(() => new Speaker(setSpeaking));
  const unsent = useRef({ body: "", key: "" });
  const list = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);

  const fail = useCallback((e: unknown) => (loggedOut(e) ? onLogout() : setError(message(e))), [onLogout]);

  const loadConversations = useCallback(async () => {
    try {
      const page = await call<{ items: Conversation[]; next_cursor: string | null }>("/conversations");
      setConversations(page.items);
      setOlder(page.next_cursor);
    } catch (e) {
      fail(e);
    }
  }, [fail]);

  const loadUsage = useCallback(() => call<Usage>("/usage").then(setUsage, () => {}), []);

  const loadProposals = useCallback(
    () => call<{ items: Proposal[] }>("/approvals").then((r) => setProposals(r.items), () => {}),
    [],
  );

  useEffect(() => void loadConversations(), [loadConversations]);

  useEffect(() => {
    void loadProposals();
    call<{ items: Project[] }>("/projects").then((r) => setProjects(r.items), fail);
  }, [loadProposals, fail]);

  // An approved note leaves the list once the worker has written it.
  useEffect(() => {
    if (!proposals.some((p) => p.status === "approved")) return;
    const timer = setTimeout(loadProposals, 1500);
    return () => clearTimeout(timer);
  }, [proposals, loadProposals]);

  useEffect(() => {
    const check = async () => {
      void loadUsage();
      call<{ items: Model[]; search: string; hermes: string }>("/models").then(
        (r) => {
          setModels(r.items);
          setSearch(r.search);
          setHermes(r.hermes);
        },
        () => {},
      );
      try {
        // 503 also carries the details
        const ready = await (await fetch("/api/v1/health/ready")).json();
        setSystem(ready.database && ready.worker ? "" : ready.database === false ? "baza danych" : "worker");
      } catch {
        setSystem("API");
      }
    };
    void check();
    const timer = setInterval(check, 15_000);
    return () => clearInterval(timer);
  }, [loadUsage]);

  // Shows the open conversation and follows its running answer, also after a page reload or a lost connection.
  useEffect(() => {
    history.replaceState(null, "", current ? `#${current}` : location.pathname);
    if (!current) return;
    let closed = false;
    let source: EventSource | undefined;
    let timer: ReturnType<typeof setTimeout>;
    let finished = "";

    async function load() {
      try {
        const r = await call<{ items: Message[]; active_task_id: string | null }>(`/conversations/${current}/messages`);
        if (closed) return;
        setError("");
        setItems(r.items);
        const answer = r.items.at(-1);
        if (finished && answer?.role === "assistant") speaker.say(finished, answer.text, true);
        setLive(r.active_task_id ? { taskId: r.active_task_id, text: "" } : null);
        if (r.active_task_id) follow(r.active_task_id);
      } catch (e) {
        if (closed) return;
        fail(e);
        if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) timer = setTimeout(load, 3000);
        else if (!loggedOut(e)) setCurrent(null); // deleted in another tab
      }
    }

    function follow(taskId: string) {
      const change = (f: (l: Live) => Live) => setLive((l) => (l?.taskId === taskId ? f(l) : l));
      // The browser reconnects by itself and sends the last event id.
      source = new EventSource(`/api/v1/tasks/${taskId}/events`);
      let written = "";
      source.addEventListener("text.reset", () => {
        written = "";
        change((l) => ({ ...l, text: "" }));
      });
      source.addEventListener("search.started", (e) => {
        const { queries } = JSON.parse(e.data);
        change((l) => ({ ...l, queries }));
      });
      source.addEventListener("search.finished", () => change((l) => ({ ...l, queries: undefined })));
      source.addEventListener("route.selected", (e) => {
        const { model, reason } = JSON.parse(e.data);
        change((l) => ({ ...l, model, reason }));
      });
      source.addEventListener("memory.drafting", () => change((l) => ({ ...l, drafting: true })));
      source.addEventListener("text.delta", (e) => {
        written += JSON.parse(e.data).text;
        change((l) => ({ ...l, text: written }));
        speaker.say(taskId, written, false);
      });
      source.addEventListener("task.status", (e) => {
        const { status, error } = JSON.parse(e.data);
        if (status === "running" || status === "queued") return;
        source?.close();
        finished = taskId;
        if (error) setFailed(FAILED[error] ?? "Coś poszło nie tak po stronie serwera. Szczegóły są w logach.");
        void load();
        void loadUsage();
        void loadProposals();
      });
      source.onerror = () => {
        // Closed for good, for example because the server was restarting: start over.
        if (source?.readyState === EventSource.CLOSED) timer = setTimeout(load, 2000);
      };
    }

    void load();
    return () => {
      closed = true;
      source?.close();
      clearTimeout(timer);
    };
  }, [current, sent, fail, loadUsage, loadProposals, speaker]);

  useEffect(() => () => speaker.stop(), [speaker]);

  useLayoutEffect(() => {
    if (atBottom.current && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [items, live, failed, proposals]);

  function open(id: string | null) {
    setMenu(false);
    setShowMemory(false);
    if (id === current) return;
    speaker.stop();
    setHeard("");
    setHint("");
    setCurrent(id);
    setItems([]);
    setLive(null);
    setFailed("");
    setError("");
    atBottom.current = true;
  }

  const toHermes = delegate && hermes === "ok";

  async function send(body: string, voice = false) {
    if (!body.trim() || busy || live) return;
    setBusy(true);
    speaker.stop();
    setError("");
    try {
      let id = current;
      if (!id) {
        id = (await call<Conversation>("/conversations", { method: "POST", user, body: { project_id: project || null } }))
          .id;
        setCurrent(id);
      }
      const payload = {
        text: body,
        model: model || null,
        research: !toHermes && research && search !== "not_configured",
        agent: toHermes ? "hermes" : "main",
        input_mode: voice ? "voice" : "text",
      };
      // The same key on a retry: if only the reply got lost, the message is not sent twice.
      const fingerprint = JSON.stringify([id, payload]);
      if (unsent.current.body !== fingerprint) unsent.current = { body: fingerprint, key: crypto.randomUUID() };
      const { task_id } = await call<{ task_id: string }>(`/conversations/${id}/messages`, {
        method: "POST",
        user,
        body: payload,
        headers: { "idempotency-key": unsent.current.key },
      });
      unsent.current = { body: "", key: "" };
      if (voice) speaker.start(task_id);
      else setText("");
      setFailed("");
      atBottom.current = true;
      setSent((n) => n + 1);
      if (!items.length) void loadConversations();
    } catch (e) {
      if (voice) setText((t) => [t, body].filter(Boolean).join("\n")); // so the words are not lost
      fail(e);
    } finally {
      setBusy(false);
    }
  }

  function interrupt() {
    speaker.stop();
    if (live) void act(`/tasks/${live.taskId}/cancel`, "POST");
  }

  useEffect(() => {
    if (!heard || live || busy) return;
    setHeard("");
    void send(heard, true);
  });

  async function act(path: string, method: string, body?: unknown) {
    setError("");
    try {
      await call(path, { method, user, body });
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  }

  async function remember(m: Message) {
    setFailed("");
    if (await act(`/messages/${m.id}/remember`, "POST")) setSent((n) => n + 1);
  }

  async function decide(p: Proposal, decision: "approve" | "reject") {
    await act(`/approvals/${p.id}/decision`, "POST", { decision, payload_sha256: p.payload_sha256 });
    await loadProposals();
  }

  async function addProject() {
    const name = prompt("Nazwa nowego projektu")?.trim();
    if (!name) return;
    setError("");
    try {
      const added = await call<Project>("/projects", { method: "POST", user, body: { name } });
      setProjects((all) => [...all, added]);
      setProject(added.id);
    } catch (e) {
      fail(e);
    }
  }

  async function remove(c: Conversation) {
    if (!confirm(`Usunąć rozmowę „${c.title ?? "Bez tytułu"}”? Tego nie da się cofnąć.`)) return;
    if (!(await act(`/conversations/${c.id}`, "DELETE"))) return;
    void loadProposals();
    if (c.id === current) open(null);
    await loadConversations();
  }

  async function showOlder() {
    try {
      const page = await call<{ items: Conversation[]; next_cursor: string | null }>(`/conversations?cursor=${older}`);
      setConversations((c) => [...c, ...page.items]);
      setOlder(page.next_cursor);
    } catch (e) {
      fail(e);
    }
  }

  async function logOut() {
    if (await act("/session", "DELETE")) onLogout();
  }

  async function saveLimit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const dollars = Number(new FormData(e.currentTarget).get("limit"));
    if (await act("/settings", "PUT", { daily_limit_microusd: Math.round(dollars * 1e6) })) await loadUsage();
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    // On a touch keyboard Enter starts a new line.
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || matchMedia("(pointer: coarse)").matches) return;
    e.preventDefault();
    void send(text);
  }

  const projectName = (id: string | null) => projects.find((p) => p.id === id)?.name;
  const last = items.at(-1);
  const unanswered = !live && last?.role === "user" ? last.text : null;
  const noModel = models.length > 0 && !models.some((m) => m.state === "ok" || m.state === "unknown");

  return (
    <div className="app">
      <header>
        <button className="quiet menu" aria-expanded={menu} aria-controls="side" onClick={() => setMenu(!menu)}>
          Menu
        </button>
        <h1>JARVIS</h1>
        <span role="status" data-ok={system === undefined ? undefined : !system}>
          {system === undefined ? "" : system ? `Nie działa: ${system}` : "Online"}
        </span>
      </header>

      <aside id="side" data-open={menu} aria-label="Rozmowy i ustawienia">
        <button onClick={() => open(null)}>Nowa rozmowa</button>
        <button
          className="quiet"
          aria-current={showMemory || undefined}
          aria-label={proposals.length ? `Pamięć, do zatwierdzenia: ${proposals.length}` : undefined}
          onClick={() => {
            setMenu(false);
            setShowMemory(true);
          }}
        >
          Pamięć{proposals.length > 0 && ` (${proposals.length})`}
        </button>
        <nav aria-label="Rozmowy">
          <ul>
            {conversations.map((c) => (
              <li key={c.id}>
                <button className="link" aria-current={(c.id === current && !showMemory) || undefined} onClick={() => open(c.id)}>
                  {c.project_id && <span className="tag">{projectName(c.project_id) ?? "projekt"}</span>}
                  {c.title ?? "Bez tytułu"}
                </button>
                <button className="link" aria-label={`Usuń: ${c.title ?? "Bez tytułu"}`} onClick={() => remove(c)}>
                  ×
                </button>
              </li>
            ))}
          </ul>
          {older && (
            <button className="link" onClick={showOlder}>
              Pokaż starsze
            </button>
          )}
        </nav>
        {usage && (
          <form className="limit" onSubmit={saveLimit}>
            <p>
              Dziś wydane: <strong>{usd(usage.spent_microusd)}</strong>
            </p>
            <label>
              Limit na dzień (USD)
              <span>
                <input
                  key={usage.daily_limit_microusd}
                  name="limit"
                  type="number"
                  min="0"
                  max="100"
                  step="0.01"
                  required
                  defaultValue={usage.daily_limit_microusd / 1e6}
                />
                <button className="quiet">Zapisz</button>
              </span>
            </label>
          </form>
        )}
        <VoiceChoice />
        <button className="quiet" onClick={logOut}>
          Wyloguj ({user.login})
        </button>
      </aside>

      {showMemory && (
        <Memory proposals={proposals} error={error} onDecide={decide} onDelete={(id) => act(`/memories/${id}`, "DELETE")} />
      )}

      <main className="chat" hidden={showMemory}>
        <div
          className="messages"
          ref={list}
          tabIndex={0}
          aria-label="Wiadomości"
          onScroll={(e) => {
            const el = e.currentTarget;
            atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
          }}
        >
          {!items.length && !live && (
            <div className="empty">
              <p>{noModel ? NO_MODEL : "W czym pomóc?"}</p>
              {!current && (
                <div>
                  <label>
                    Projekt tej rozmowy
                    <select value={project} onChange={(e) => setProject(e.target.value)}>
                      <option value="">Bez projektu</option>
                      {projects.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button className="quiet" onClick={addProject}>
                    Nowy projekt
                  </button>
                </div>
              )}
            </div>
          )}
          {items.map((m) =>
            m.role === "user" ? (
              <p key={m.id} className="mine">
                {m.text}
              </p>
            ) : (
              <article key={m.id}>
                <Answer text={m.text} sources={m.sources} />
                {m.sources && <Sources items={m.sources} />}
                <Meta model={m.model} reason={m.route_reason} cost={m.cost_microusd} incomplete={!m.complete} />
                {m.memories && (
                  <p className="muted">Notatki wzięte pod uwagę: {m.memories.map((n) => n.title).join(" · ")}</p>
                )}
                {m.complete && !live && (
                  <button className="link remember" onClick={() => remember(m)}>
                    Zapamiętaj
                  </button>
                )}
              </article>
            ),
          )}
          {live && (
            <article aria-busy="true">
              {live.text && <Answer text={live.text} />}
              <Meta model={live.model} reason={live.reason} />
            </article>
          )}
          {current &&
            proposals
              .filter((p) => p.conversation_id === current)
              .map((p) => <ProposalCard key={p.id} item={p} onDecide={decide} />)}
          <p role="status" className="muted">
            {!live
              ? ""
              : live.drafting
                ? "Przygotowuję notatkę…"
                : live.queries
                  ? `Szukam: ${live.queries.join(" · ")}`
                  : live.model?.startsWith("Hermes")
                    ? "Hermes pracuje. To może potrwać do 10 minut…"
                    : "JARVIS odpowiada…"}
          </p>
          <p role="alert" className="error">
            {failed || (unanswered && !busy ? "Ta wiadomość nie ma odpowiedzi." : "")}
          </p>
          {unanswered && !busy && (
            <button className="quiet" onClick={() => send(unanswered)}>
              Wyślij jeszcze raz
            </button>
          )}
        </div>

        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            void send(text);
          }}
        >
          <p role="alert" className="error">
            {error}
          </p>
          <p role="status" className="muted">
            {hint}
          </p>
          <textarea
            aria-label="Wiadomość"
            placeholder="Napisz wiadomość"
            rows={2}
            maxLength={20_000}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
          />
          <div>
            <select aria-label="Model" value={model} onChange={(e) => setModel(e.target.value)}>
              <option value="">Model: auto</option>
              {models.map((m) => (
                <option key={m.id} value={m.id} disabled={m.state in STATES && m.id !== model}>
                  {m.label}
                  {m.state in STATES ? ` (${m.id === "local" ? "wyłączony" : STATES[m.state]})` : ""}
                </option>
              ))}
            </select>
            <label className="check">
              <input
                type="checkbox"
                checked={!toHermes && research && search !== "not_configured"}
                disabled={toHermes || search === "not_configured"}
                onChange={(e) => setResearch(e.target.checked)}
              />
              Szukaj w sieci{search === "not_configured" && " (brak klucza)"}
            </label>
            {hermes !== "off" && (
              <label className="check">
                <input
                  type="checkbox"
                  checked={toHermes}
                  disabled={hermes !== "ok"}
                  onChange={(e) => {
                    setDelegate(e.target.checked);
                    setHint(e.target.checked ? "Hermes sam szuka w sieci i widzi tylko tę jedną wiadomość." : "");
                  }}
                />
                Zleć Hermesowi{hermes !== "ok" && ` (${STATES[hermes] ?? "sprawdzam"})`}
              </label>
            )}
            <Mic
              user={user}
              onPress={() => {
                interrupt();
                speaker.unlock();
              }}
              onText={(words) => {
                setHeard(words);
                if (!voices().length)
                  setHint("To urządzenie nie ma polskiego głosu, więc odpowiedź będzie tylko na piśmie. Dodasz go w ustawieniach systemu.");
              }}
              onHint={setHint}
            />
            {live || speaking ? (
              <button type="button" onClick={interrupt}>
                Zatrzymaj
              </button>
            ) : (
              <button disabled={busy || !text.trim()}>Wyślij</button>
            )}
          </div>
        </form>
      </main>
    </div>
  );
}

function Meta(props: { model?: string | null; reason?: string | null; cost?: number | null; incomplete?: boolean }) {
  const { model, reason, cost, incomplete } = props;
  if (!model) return null;
  return (
    <p className="muted">
      {[
        model,
        reason && reasonText(reason),
        cost === undefined ? null : cost === null ? "koszt nieznany" : usd(cost),
        incomplete && "odpowiedź urwana",
      ]
        .filter(Boolean)
        .join(" · ")}
    </p>
  );
}
