import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ask, getStatus, searchPassages, type AnswerStats, type Passage, type Status } from "./api";
import { AnswerText } from "./AnswerText";

type Mode = "ask" | "search";
type Phase = "idle" | "searching" | "queued" | "writing" | "done" | "error";

const EXAMPLES = [
  "Why did the Library of Alexandria decline?",
  "How do tardigrades survive in space?",
  "What caused the Tunguska event?",
];

function excerpt(text: string, words = 42): string {
  const w = text.split(/\s+/);
  return w.length <= words ? text : w.slice(0, words).join(" ") + "…";
}

function SourceNote({
  n,
  p,
  active,
  expandedByDefault = false,
  onHover,
}: {
  n: number;
  p: Passage;
  active: boolean;
  expandedByDefault?: boolean;
  onHover: (n: number | null) => void;
}) {
  const [open, setOpen] = useState(expandedByDefault);
  const long = p.text.split(/\s+/).length > 42;
  return (
    <li
      id={`source-${n}`}
      tabIndex={-1}
      className={`note${active ? " is-active" : ""}`}
      onMouseEnter={() => onHover(n)}
      onMouseLeave={() => onHover(null)}
    >
      <span className="note-num" aria-hidden="true">{n}</span>
      <div className="note-body">
        <a className="note-title" href={p.url} target="_blank" rel="noopener noreferrer">
          {p.title}
        </a>
        {p.section && <span className="note-section">{p.section}</span>}
        <p className="note-text">{open ? p.text : excerpt(p.text)}</p>
        {long && (
          <button type="button" className="text-button" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open ? "Show less" : "Show full passage"}
          </button>
        )}
      </div>
    </li>
  );
}

function progressText(phase: Phase, queuePos: number, seconds: number): string {
  switch (phase) {
    case "searching":
      return "Searching Wikipedia…";
    case "queued":
      return queuePos === 1
        ? "Waiting for the model: 1 question ahead of yours."
        : `Waiting for the model: ${queuePos} questions ahead of yours.`;
    case "writing":
      return `Reading the passages and writing an answer… ${seconds}s`;
    default:
      return "";
  }
}

export default function App() {
  const initialQ = new URLSearchParams(window.location.search).get("q") ?? "";
  const [input, setInput] = useState(initialQ);
  const [question, setQuestion] = useState("");
  const [mode, setMode] = useState<Mode>("ask");
  const [phase, setPhase] = useState<Phase>("idle");
  const [passages, setPassages] = useState<Passage[]>([]);
  const [answer, setAnswer] = useState("");
  const [stats, setStats] = useState<AnswerStats | null>(null);
  const [error, setError] = useState("");
  const [queuePos, setQueuePos] = useState(0);
  const [seconds, setSeconds] = useState(0);
  const [active, setActive] = useState<number | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    getStatus().then(setStatus).catch(() => setStatus(null));
  }, []);

  useEffect(() => {
    if (phase !== "writing" && phase !== "queued" && phase !== "searching") return;
    const started = Date.now();
    setSeconds(0);
    const t = window.setInterval(() => setSeconds(Math.round((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(t);
  }, [phase]);

  const run = useCallback(async (q: string, m: Mode) => {
    q = q.trim();
    if (!q) return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setQuestion(q);
    setMode(m);
    setPhase("searching");
    setPassages([]);
    setAnswer("");
    setStats(null);
    setError("");
    setActive(null);
    const url = new URL(window.location.href);
    url.searchParams.set("q", q);
    window.history.replaceState(null, "", url);

    try {
      if (m === "search") {
        setPassages(await searchPassages(q, ctrl.signal));
        setPhase("done");
        return;
      }
      let finished = false;
      await ask(
        q,
        (e) => {
          if (e.type === "sources") setPassages(e.passages);
          else if (e.type === "queue") {
            setQueuePos(e.position);
            setPhase(e.position > 0 ? "queued" : "writing");
          } else if (e.type === "token") {
            setPhase("writing");
            setAnswer((a) => a + e.text);
          } else if (e.type === "done") {
            finished = true;
            setStats(e.stats);
            setPhase("done");
          } else if (e.type === "error") {
            finished = true;
            setError(e.message);
            setPhase("error");
          }
        },
        ctrl.signal,
      );
      if (!finished && !ctrl.signal.aborted) {
        setError("The connection closed before the answer finished. Ask again to retry.");
        setPhase("error");
      }
    } catch (err) {
      if (ctrl.signal.aborted) return;
      setError(err instanceof Error ? err.message : String(err));
      setPhase("error");
    }
  }, []);

  useEffect(() => {
    if (initialQ) run(initialQ, "ask");
    // Run once for a shared ?q= link.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const submit = (e: FormEvent, m: Mode = "ask") => {
    e.preventDefault();
    run(input, m);
  };

  const showCite = (n: number | null, scroll = false) => {
    setActive(n);
    if (scroll && n) {
      const el = document.getElementById(`source-${n}`);
      el?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      el?.focus({ preventScroll: true });
    }
  };

  const busy = phase === "searching" || phase === "queued" || phase === "writing";
  const articles = status?.index?.articles;

  return (
    <div className="page">
      <header className="masthead">
        <a className="wordmark" href="/" onClick={(e) => {
          e.preventDefault();
          abortRef.current?.abort();
          setPhase("idle");
          setQuestion("");
          setInput("");
          window.history.replaceState(null, "", "/");
          inputRef.current?.focus();
        }}>
          Sidenote
        </a>
        <p className="masthead-meta">
          {status?.index_ready
            ? `Answers from ${articles ? articles.toLocaleString("en-US") : "all"} English Wikipedia articles`
            : status
              ? "The Wikipedia index is still being built."
              : ""}
        </p>
      </header>

      <form className="ask-form" onSubmit={(e) => submit(e)}>
        <label htmlFor="q" className="visually-hidden">Your question</label>
        <textarea
          id="q"
          ref={inputRef}
          className="ask-input"
          value={input}
          rows={2}
          maxLength={400}
          placeholder="Ask anything Wikipedia might know"
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              run(input, "ask");
            }
          }}
        />
        <div className="ask-actions">
          <button type="submit" className="button primary" disabled={!input.trim()}>
            Ask
          </button>
          <button type="button" className="button" disabled={!input.trim()} onClick={(e) => submit(e, "search")}>
            Find passages only
          </button>
          {busy && (
            <button type="button" className="text-button" onClick={() => {
              abortRef.current?.abort();
              setPhase(answer ? "done" : "idle");
            }}>
              Stop
            </button>
          )}
        </div>
      </form>

      {phase === "idle" && (
        <section className="intro" aria-label="About">
          <p>
            Answers are written by a small language model on a home server, using only passages it
            finds in Wikipedia. Each claim links to the passage it came from. An answer takes up to
            a minute; <em>Find passages only</em> is instant.
          </p>
          <ul className="examples">
            {EXAMPLES.map((q) => (
              <li key={q}>
                <button type="button" className="example" onClick={() => { setInput(q); run(q, "ask"); }}>
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {phase !== "idle" && (
        <main className={`result${mode === "search" ? " is-search" : ""}`}>
          <h1 className="question">{question}</h1>

          {mode === "ask" && (
            <article className="answer" aria-live="polite" aria-busy={busy}>
              {answer && (
                <AnswerText text={answer} sourceCount={passages.length} activeSource={active} onCite={showCite} />
              )}
              {busy && <p className="progress">{progressText(phase, queuePos, seconds)}</p>}
              {phase === "error" && <p className="error" role="alert">{error}</p>}
              {phase === "done" && stats?.total_seconds !== undefined && (
                <p className="answer-meta">
                  Written by {stats.model} in {stats.total_seconds}s from the {passages.length} passages
                  {passages.length > 0 ? " beside this answer." : "."} Check important facts in the sources.
                </p>
              )}
            </article>
          )}

          {mode === "search" && phase === "error" && <p className="error" role="alert">{error}</p>}
          {mode === "search" && busy && <p className="progress">Searching Wikipedia…</p>}
          {mode === "search" && phase === "done" && passages.length === 0 && (
            <p className="progress">No passages matched. Try other words, or name the subject directly.</p>
          )}

          {passages.length > 0 && (
            <aside className="sources" aria-label="Sources">
              <h2 className="sources-heading">{mode === "ask" ? "Sources" : "Best matching passages"}</h2>
              <ol className="notes">
                {passages.map((p, i) => (
                  <SourceNote
                    key={`${p.article_id}-${p.passage}`}
                    n={i + 1}
                    p={p}
                    active={active === i + 1}
                    expandedByDefault={mode === "search"}
                    onHover={setActive}
                  />
                ))}
              </ol>
            </aside>
          )}
        </main>
      )}

      <footer className="footer">
        <p>
          Text from <a href="https://en.wikipedia.org/" target="_blank" rel="noopener noreferrer">Wikipedia</a>,
          available under <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a>.
          {status?.index?.source ? ` Dump: ${status.index.source.replace(/-pages-articles.*$/, "")}.` : ""}
          {" "}Not affiliated with the Wikimedia Foundation.
        </p>
      </footer>
    </div>
  );
}
