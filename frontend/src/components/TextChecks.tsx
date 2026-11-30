import { useEffect, useState } from "react";
import {
  classifyText,
  fetchClassifyStatus,
  type ClassifiedLine,
  type ClassifierInfo,
  type ClassifyStatus,
} from "../services/api";

// The four small text classifiers (sensix-zo/zo-classifiers), to try: each reads one line and gives it a
// label. They are tables of letter-runs, not neural networks, so they answer at once. Every line of the
// visitor's text is checked on its own, because that is how they were trained.
// Lines to try with one click. All are real text of known origin, not written for this page, and all are ones
// the four models label correctly: Bible verses and a newspaper sentence from our corpus, and one line that our
// own translation model wrote (so "machine-made" is the right answer for it).
const EXAMPLES: { what: string; text: string }[] = [
  {
    what: "Paite, Bible",
    text: "Na thu a kiang uah ka peta hi; khovel in amau a hua a, khovel a a hihlouh ziak un, kei khovel a ka hihlouh mah bang in.",
  },
  { what: "Tedim, Bible", text: "Judah in a tapa masa Er-a' dingin zi khat la a, tuanu' min Tamar ahi hi." },
  {
    what: "Hmar, Bible",
    text: "A lu le a sam chu berâm hmul vâr angin a vâr a, vûr ang elin; a mithai chu meichawk ang a nih.",
  },
  {
    what: "Mizo, news",
    text: "Aizawl district-ah kuminah January 1 aṭanga February 7 thlengin thubuai 182 ziah luh a ni tawh.",
  },
  { what: "Paite, written by a model", text: "Heutupa, ka thei kei, na gen dan… muh ding ka ngaihtuah kei." },
];

const percent = (x: number) => `${Math.round(x * 100)}%`;

function Answer({ info, labels }: { info: ClassifierInfo; labels: ClassifiedLine["labels"][string] | undefined }) {
  if (!labels || labels.length === 0) return <td className="px-3 py-2 align-top text-zomi-muted">no answer</td>;
  const [best, ...rest] = labels;
  const unsure = best.sure < 0.5;
  return (
    <td className="px-3 py-2 align-top" data-label={info.title}>
      <div className={`font-medium ${unsure ? "text-zomi-muted" : "text-zomi-ink"}`}>
        {best.label}
        <span className="ml-1.5 font-normal tabular-nums text-zomi-muted">{percent(best.sure)}</span>
      </div>
      {/* how sure it is, as a bar: the eye compares four of these across a row faster than four numbers */}
      <div className="mt-1 h-1.5 w-full max-w-[9rem] overflow-hidden rounded-full bg-stone-300/40" aria-hidden>
        <div
          className={`h-full rounded-full ${unsure ? "bg-stone-400" : "bg-zomi-red/70"}`}
          style={{ width: percent(best.sure) }}
        />
      </div>
      <div className="mt-1 text-xs text-zomi-muted">
        {rest
          .filter((r) => r.sure >= 0.03)
          .map((r) => `${r.label} ${percent(r.sure)}`)
          .join(", ") || (unsure ? "not sure" : "")}
      </div>
    </td>
  );
}

export function TextChecks() {
  const [status, setStatus] = useState<ClassifyStatus | null>(null);
  const [text, setText] = useState("");
  const [lines, setLines] = useState<ClassifiedLine[]>([]);
  const [dropped, setDropped] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const s = await fetchClassifyStatus();
        if (stop) return;
        setStatus(s);
        if (!s.ready && !s.error) setTimeout(load, 4000);
      } catch {
        if (!stop) setTimeout(load, 5000);
      }
    };
    void load();
    return () => {
      stop = true;
    };
  }, []);

  const run = async (value = text) => {
    if (!value.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await classifyText(value);
      setLines(r.lines);
      setDropped(r.dropped);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The check failed. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const models = status?.models ?? [];
  const ready = !!status?.ready;
  const stateLine = !status
    ? "Checking…"
    : status.error
      ? "The text checks are not available on the server right now."
      : !ready
        ? "Loading…"
        : "One answer for every line";

  return (
    <div className="mt-3 overflow-hidden rounded-2xl border border-stone-300/60 bg-zomi-paper shadow-[0_1px_0_rgb(28_25_23/0.04),0_12px_32px_-16px_rgb(28_25_23/0.18)]">
      <div className="border-b border-stone-300/50 px-4 py-3">
        <h2 className="font-serif text-lg font-semibold text-zomi-ink">Four small models that label a line of text</h2>
        <p className="mt-1 max-w-3xl text-sm leading-relaxed text-zomi-muted">
          Put each sentence on its own line. Every line gets four answers: its language, whether a person or a
          machine wrote it, whether it is a real sentence, and what kind of text it is. They are tiny and can be
          wrong, most of all on lines of a few words. The last three were trained on Zo text, so their answers
          for an English line mean little.
        </p>
      </div>

      {error && (
        <div role="alert" className="border-b border-zomi-red/20 bg-zomi-red/5 px-4 py-3 text-sm text-zomi-red-dark">
          {error}
        </div>
      )}

      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void run();
        }}
        placeholder="Type or paste text here, one sentence on each line."
        aria-label="Text to check"
        className="block min-h-[140px] w-full resize-y bg-transparent px-4 py-3 text-[1.05rem] leading-relaxed text-zomi-ink outline-none placeholder:text-zomi-muted/70"
      />
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-300/50 px-4 pb-3">
        <span className="text-xs text-zomi-muted">{stateLine}</span>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => void run()}
            disabled={!ready || busy || !text.trim()}
            className="rounded-full bg-zomi-red px-5 py-2 text-sm font-semibold text-white transition hover:bg-zomi-red-dark disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "Checking…" : "Check the lines"}
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2 border-b border-stone-300/50 px-4 py-3" aria-label="Examples to try">
        <span className="text-sm text-zomi-muted">Try:</span>
        {EXAMPLES.map((ex) => (
          <button
            key={ex.what}
            type="button"
            onClick={() => {
              setText(ex.text);
              void run(ex.text);
            }}
            disabled={!ready || busy}
            title={ex.text}
            className="rounded-full border border-stone-300/60 bg-white/60 px-3.5 py-1.5 text-sm text-zomi-ink transition hover:border-zomi-red/40 hover:bg-white disabled:cursor-not-allowed disabled:opacity-50"
          >
            {ex.what}
          </button>
        ))}
      </div>

      {lines.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] border-collapse text-sm">
            <thead>
              <tr className="border-b border-stone-300/50 text-left text-xs text-zomi-muted">
                <th scope="col" className="w-[34%] px-4 py-2 font-semibold">Line</th>
                {models.map((m) => (
                  <th key={m.id} scope="col" className="px-3 py-2 font-semibold" title={m.question}>
                    {m.title}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {lines.map((line, i) => (
                <tr key={i} className="border-b border-stone-300/30 last:border-b-0">
                  <th scope="row" className="px-4 py-2 text-left align-top font-normal leading-relaxed text-zomi-ink">
                    {line.text}
                    {line.words <= 3 && (
                      <span className="mt-0.5 block text-xs text-zomi-muted">very short: a guess at best</span>
                    )}
                  </th>
                  {models.map((m) => (
                    <Answer key={m.id} info={m} labels={line.labels[m.id]} />
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {dropped > 0 && (
            <p className="border-t border-stone-300/50 px-4 py-2 text-xs text-zomi-muted">
              Only the first {lines.length} lines were checked; {dropped} more were left out.
            </p>
          )}
        </div>
      )}

      {models.length > 0 && (
        <dl className="grid gap-x-6 gap-y-3 border-t border-stone-300/50 px-4 py-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
          {models.map((m) => (
            <div key={m.id}>
              <dt className="font-semibold text-zomi-ink">{m.title}</dt>
              <dd className="mt-0.5 leading-snug text-zomi-muted">
                {m.question} Answers: {m.labels.map((l) => l.label).join(", ")}.
                {m.accuracy != null && m.test_rows != null && (
                  <> Right on {percent(m.accuracy)} of {m.test_rows.toLocaleString()} test lines it never saw.</>
                )}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}
