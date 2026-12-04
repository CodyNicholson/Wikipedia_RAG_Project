export type Passage = {
  article_id: number;
  title: string;
  section: string;
  text: string;
  passage: number;
  url: string;
  bm25: number;
  score: number;
};

export type AnswerStats = {
  model?: string;
  prompt_tokens?: number;
  answer_tokens?: number;
  total_seconds?: number;
};

export type Status = {
  index_ready: boolean;
  index: { articles?: number; passages?: number; source?: string };
  model: string;
  model_ready: boolean;
  generating: boolean;
  queued: number;
};

export type AskEvent =
  | { type: "sources"; passages: Passage[] }
  | { type: "queue"; position: number }
  | { type: "token"; text: string }
  | { type: "done"; stats: AnswerStats }
  | { type: "error"; message: string };

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail) && body.detail[0]?.msg) {
      return String(body.detail[0].msg).replace(/^Value error, /, "");
    }
  } catch {
    /* not JSON */
  }
  return `The server answered ${res.status}.`;
}

export async function getStatus(): Promise<Status> {
  const res = await fetch("/api/status");
  if (!res.ok) throw new Error(await errorMessage(res));
  return res.json();
}

export async function searchPassages(question: string, signal?: AbortSignal): Promise<Passage[]> {
  const res = await fetch("/api/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
    signal,
  });
  if (!res.ok) throw new Error(await errorMessage(res));
  return (await res.json()).passages;
}

/** Parses one "event: x\ndata: {...}" block of a Server-Sent Events stream. */
export function parseEvent(block: string): AskEvent | null {
  let event = "";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!event || data.length === 0) return null;
  return { type: event, ...JSON.parse(data.join("\n")) } as AskEvent;
}

/** POSTs the question and calls onEvent for each streamed event (EventSource can't POST). */
export async function ask(
  question: string,
  onEvent: (e: AskEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch("/api/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ question }),
    signal,
  });
  if (!res.ok || !res.body) throw new Error(await errorMessage(res));
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const evt = parseEvent(buffer.slice(0, sep));
      buffer = buffer.slice(sep + 2);
      if (evt) onEvent(evt);
    }
  }
}
