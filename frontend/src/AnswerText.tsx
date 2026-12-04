import { Fragment, type ReactNode } from "react";

type Props = {
  text: string;
  sourceCount: number;
  activeSource: number | null;
  onCite: (n: number | null, scroll?: boolean) => void;
};

const INLINE = /\[(\d+(?:\s*[,–-]\s*\d+)*)\]|\*\*(.+?)\*\*/g;

function citationNumbers(group: string): number[] {
  const nums: number[] = [];
  for (const part of group.split(",")) {
    const [a, b] = part.split(/[–-]/).map((s) => parseInt(s.trim(), 10));
    if (b && b >= a && b - a < 10) for (let i = a; i <= b; i++) nums.push(i);
    else if (a) nums.push(a);
  }
  return nums;
}

function inline(text: string, props: Props, keyBase: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  INLINE.lastIndex = 0;
  while ((m = INLINE.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const key = `${keyBase}-${m.index}`;
    if (m[2] !== undefined) {
      out.push(<strong key={key}>{m[2]}</strong>);
    } else {
      const nums = citationNumbers(m[1]).filter((n) => n >= 1 && n <= props.sourceCount);
      if (nums.length === 0) {
        out.push(m[0]);
      } else {
        out.push(
          <span key={key} className="cites">
            {nums.map((n) => (
              <a
                key={n}
                href={`#source-${n}`}
                className={`cite${props.activeSource === n ? " is-active" : ""}`}
                aria-label={`Source ${n}`}
                onMouseEnter={() => props.onCite(n)}
                onMouseLeave={() => props.onCite(null)}
                onFocus={() => props.onCite(n)}
                onBlur={() => props.onCite(null)}
                onClick={(e) => {
                  e.preventDefault();
                  props.onCite(n, true);
                }}
              >
                {n}
              </a>
            ))}
          </span>,
        );
      }
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const LIST_ITEM = /^\s*(?:[-*•]|\d+[.)])\s+/;

/** Renders the model's plain-text/markdown-ish answer as paragraphs and lists. */
export function AnswerText(props: Props) {
  const blocks = props.text.trim().split(/\n\s*\n/);
  return (
    <>
      {blocks.map((block, bi) => {
        const lines = block.split("\n").filter((l) => l.trim());
        if (lines.length > 0 && lines.every((l) => LIST_ITEM.test(l))) {
          return (
            <ul key={bi}>
              {lines.map((l, li) => (
                <li key={li}>{inline(l.replace(LIST_ITEM, ""), props, `${bi}-${li}`)}</li>
              ))}
            </ul>
          );
        }
        return (
          <p key={bi}>
            {lines.map((l, li) => (
              <Fragment key={li}>
                {li > 0 && <br />}
                {inline(l.replace(/^#+\s*/, ""), props, `${bi}-${li}`)}
              </Fragment>
            ))}
          </p>
        );
      })}
    </>
  );
}
