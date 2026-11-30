import { useEffect, useState } from "react";
import { LanguagePicker, type PickerOption } from "./LanguagePicker";
import {
  fetchZoStatus,
  preferZo,
  translateZo,
  type ZoModelAnswer,
  type ZoModelInfo,
  type ZoStatus,
} from "../services/api";
import { saveTranslationLog } from "../services/translationLog";
import { FeedbackPanel } from "./FeedbackPanel";

// How the first model's translations are marked in the translation log and the admin panel. Each model
// carries its own mark (route) in the server's answer; this one is the fallback for an older server.
export const ZO_ROUTE = "own-125m";

// Our own models for English and the Zo languages. The visitor picks the language the text is in and one
// language to translate into; every model the server has loaded answers, side by side, and the visitor can
// say which translation they prefer (and still rate or correct each one on its own).
// The server also checks the text itself, in case the source was left on English.
const MAIN = new Set(["en", "pck", "lus", "ctd", "hmr", "tcz", "vap", "zom", "smt", "gnb", "cnh", "cfm", "csy"]);
const NEIGHBOURS = /^(hi|my|mni)(_|$)/;
const FIRST_MODEL: ZoModelInfo = {
  id: "small",
  label: "Zo small",
  note: "Trained from scratch on Zo text.",
  route: ZO_ROUTE,
  ready: true,
  error: null,
};
// Sentences to try with one click. Chosen because both models get them right: the Paite ones are wordings the
// owner confirmed, the Mizo ones were accepted in review, and each comes back as the same English.
const EXAMPLES: { text: string; source: string; target: string }[] = [
  { text: "Good morning, how are you?", source: "en", target: "pck" },
  { text: "Who is this?", source: "en", target: "lus" },
  { text: "Python a website bawl ding ka zil hi.", source: "pck", target: "en" },
  { text: "Chibai, i dam em?", source: "lus", target: "en" },
];
const same = (a: string, b: string) => a.replace(/\s+/g, " ").trim() === b.replace(/\s+/g, " ").trim();

type VoteState = "idle" | "sending" | "saved" | "failed";

export function ZoTranslator() {
  const [status, setStatus] = useState<ZoStatus | null>(null);
  const [text, setText] = useState("");
  const [source, setSource] = useState("en");
  const [target, setTarget] = useState("pck");
  const [answers, setAnswers] = useState<ZoModelAnswer[]>([]);
  const [logIds, setLogIds] = useState<Record<string, string | null>>({});
  const [picked, setPicked] = useState<Record<string, string>>({});   // a candidate the visitor chose instead
  // When the models' first answers are word for word the same, one of them shows its next-best wording instead
  // (owner, 30 Nov: "on exact same result why not use suggestion as main answer"), so there are two lines to
  // compare. model id -> the wording shown in place of its first answer.
  const [second, setSecond] = useState<Record<string, string>>({});
  const [vote, setVote] = useState<string | null>(null);              // a model id, "same" or "neither"
  const [voteState, setVoteState] = useState<VoteState>("idle");
  const [lastSource, setLastSource] = useState("");
  const [lastSourceLang, setLastSourceLang] = useState("en");
  const [notEnglish, setNotEnglish] = useState(false);   // source was English, but the text was not
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const s = await fetchZoStatus();
        if (stop) return;
        setStatus((prev) => {
          if (!prev && s.languages.some((l) => l.code === s.default_target)) setTarget(s.default_target);
          return s;
        });
        // keep asking while any model is still loading, so its column comes alive by itself
        const waiting = s.models ? s.models.some((m) => !m.ready && !m.error) : !s.ready && !s.error;
        if (waiting) setTimeout(load, 5000);
      } catch {
        if (!stop) setTimeout(load, 5000);
      }
    };
    void load();
    return () => {
      stop = true;
    };
  }, []);

  const languages = status?.languages ?? [];
  const models: ZoModelInfo[] = status?.models?.length ? status.models : [FIRST_MODEL];
  const label = (code: string) => {
    const l = languages.find((x) => x.code === code);
    return l ? l.label + (l.little_data ? " (little data, unreliable)" : "") : code;
  };
  // The picker's list: the languages with the most data first, then Hindi, Burmese and Meitei, then the rest.
  const options: PickerOption[] = languages.map((l) => ({
    code: l.code,
    label: l.label,
    note: l.little_data ? "little data" : undefined,
    group: MAIN.has(l.code) ? "Main languages" : NEIGHBOURS.test(l.code) ? "Hindi, Burmese, Meitei" : "More Zo languages",
  }));
  const rank = (g?: string) => (g === "Main languages" ? 0 : g === "More Zo languages" ? 1 : 2);
  options.sort((a, b) => rank(a.group) - rank(b.group));
  const fromEnglish = source === "en";
  const short = (code: string) => label(code).split(" (")[0];

  const answered = answers.filter((a) => a.results.length > 0);
  const base = (a: ZoModelAnswer) => second[a.id] ?? a.results[0].translation;   // what the column shows by itself
  const shown = (a: ZoModelAnswer) => picked[a.id] ?? base(a);
  const identical = answered.length > 1 && answered.every((a) => same(base(a), base(answered[0])));

  const clearAnswers = () => {
    setAnswers([]);
    setLogIds({});
    setPicked({});
    setSecond({});
    setVote(null);
    setVoteState("idle");
    setNotEnglish(false);
    setError(null);
  };

  // The language the text is in is never an answer: picking it as the source moves the answer elsewhere.
  const changeSource = (code: string) => {
    setSource(code);
    if (target === code) setTarget(code === "en" ? (status?.default_target ?? "pck") : "en");
  };

  // Swap the two languages; the translation the visitor preferred (else the first one) becomes the text to
  // translate back.
  const swap = () => {
    if (busy) return;
    const from = answered.find((a) => a.id === vote) ?? answered[0];
    const back = from ? shown(from) : "";
    setSource(target);
    setTarget(source);
    if (back) setText(back);
    clearAnswers();
  };

  // with: an example's own text and languages (the state has not caught up yet when an example is clicked)
  const run = async (use?: { text: string; source: string; target: string }) => {
    const { text: runText, source: runSource, target: runTarget } = use ?? { text, source, target };
    if (!runText.trim() || busy || runTarget === runSource) return;
    setBusy(true);
    setError(null);
    try {
      const r = await translateZo(runText, runSource, [runTarget]);
      // a server from before the side-by-side page answers with the first model only
      const got: ZoModelAnswer[] = r.models?.length
        ? r.models
        : [{ ...FIRST_MODEL, results: r.results, seconds: r.seconds }];
      // The same first answer from every model: the last model that has another wording shows that one.
      const withText = got.filter((a) => a.results.length > 0);
      const swap: Record<string, string> = {};
      if (withText.length > 1 && withText.every((a) => same(a.results[0].translation, withText[0].results[0].translation))) {
        for (const a of [...withText].reverse()) {
          const other = (a.results[0].alternatives ?? []).find((alt) => !same(alt, a.results[0].translation));
          if (other) {
            swap[a.id] = other;
            break;
          }
        }
      }
      const first = (a: ZoModelAnswer) => swap[a.id] ?? a.results[0].translation;
      // the other candidates of a model: everything it offered except the line its column shows
      const others = (a: ZoModelAnswer) =>
        [a.results[0].translation, ...(a.results[0].alternatives ?? [])].filter((t) => !same(t, first(a)));
      setAnswers(got);
      setSecond(swap);
      setNotEnglish(runSource === "en" && r.source_english === false);
      setLastSource(runText);
      setLastSourceLang(runSource);
      setLogIds({});
      setPicked({});
      setVote(null);
      setVoteState("idle");
      // each model's translation is logged on its own, so it can be rated and corrected on its own in the
      // admin panel; the line logged is the one its column shows
      const ids = await Promise.all(
        withText.map((a) =>
          saveTranslationLog({
            srcLang: runSource,
            tgtLang: a.results[0].code,
            srcText: runText.slice(0, 1000),
            tgtText: first(a).slice(0, 1500),
            route: a.route || ZO_ROUTE,
            source: "text",
            alternatives: others(a),
          }),
        ),
      );
      setLogIds(Object.fromEntries(withText.map((a, i) => [a.id, ids[i]])));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Translation failed. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const tryExample = (ex: (typeof EXAMPLES)[number]) => {
    if (busy) return;
    setSource(ex.source);
    setTarget(ex.target);
    setText(ex.text);
    void run(ex);
  };

  const prefer = async (choice: string) => {
    if (voteState === "sending" || answered.length < 2) return;
    setVote(choice);
    setVoteState("sending");
    try {
      await preferZo({
        srcLang: lastSourceLang,
        tgtLang: answered[0].results[0].code,
        srcText: lastSource,
        outputs: answered.map((a) => ({ model: a.id, label: a.label, text: base(a) })),
        preferred: choice,
      });
      setVoteState("saved");
    } catch {
      setVoteState("failed");
    }
  };

  const ready = !!status?.ready;
  const stateLine = !status
    ? "Checking the models…"
    : status.error
      ? "The Zo models could not be loaded on the server."
      : !ready
        ? "Loading the models…"
        : `${languages.length} languages`;
  const otherChoice =
    "rounded-full border px-3 py-1 text-xs transition disabled:opacity-60 " +
    "border-stone-300/60 bg-zomi-cream text-zomi-ink hover:border-zomi-red/40 hover:bg-white";
  const chosen = "border-emerald-600/50 bg-emerald-50 text-emerald-900";

  return (
    <>
    <div className="mt-3 overflow-hidden rounded-2xl border border-stone-300/60 bg-zomi-paper shadow-[0_1px_0_rgb(28_25_23/0.04),0_12px_32px_-16px_rgb(28_25_23/0.18)]">
      {/* The two languages side by side with the swap button between them. */}
      <div className="flex min-w-0 items-center gap-1 border-b border-stone-300/50 px-3 py-2.5 sm:px-4">
        <LanguagePicker
          value={source}
          onChange={changeSource}
          options={options}
          disabled={!ready || busy}
          ariaLabel="The language your text is in"
          className="flex-1"
        />
        <button
          type="button"
          onClick={swap}
          disabled={!ready || busy}
          className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-zomi-red transition hover:bg-white disabled:opacity-50"
          aria-label="Swap languages"
          title="Swap languages"
        >
          <svg viewBox="0 0 20 20" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8">
            <path d="M3 7h12m0 0-3-3m3 3-3 3M17 13H5m0 0 3 3m-3-3 3-3" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
        <LanguagePicker
          value={target}
          onChange={setTarget}
          options={options.filter((o) => o.code !== source)}
          disabled={!ready || busy}
          ariaLabel="The language to translate into"
          align="right"
          className="flex-1"
        />
      </div>

      {error && (
        <div role="alert" className="border-b border-zomi-red/20 bg-zomi-red/5 px-4 py-3 text-sm text-zomi-red-dark">
          {error}
        </div>
      )}
      {notEnglish && answered.length > 0 && (
        <p className="border-b border-stone-300/50 bg-amber-50 px-4 py-2 text-sm text-stone-700">
          This does not look like English, so it was translated into English. Set the first language to the one
          your text is in to try another.
        </p>
      )}

      {/* Your text, then one column for each model. Narrow screens stack them. */}
      <div className={`grid ${models.length > 1 ? "md:grid-cols-2 lg:grid-cols-3" : "md:grid-cols-2"}`}>
        <div
          className={`flex flex-col border-b border-stone-300/50 ${
            models.length > 1 ? "md:col-span-2 lg:col-span-1 lg:border-b-0 lg:border-r" : "md:border-b-0 md:border-r"
          }`}
        >
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void run();
            }}
            placeholder={fromEnglish ? "Type English text here." : `Type ${short(source)} text here.`}
            aria-label="Text to translate"
            className="block min-h-[160px] w-full flex-1 resize-y bg-transparent px-4 py-3 text-[1.05rem] leading-relaxed text-zomi-ink outline-none placeholder:text-zomi-muted/70 lg:min-h-[240px]"
          />
          <div className="flex items-center justify-between gap-2 px-4 pb-3">
            <span className="text-xs text-zomi-muted">{stateLine}</span>
            <button
              type="button"
              onClick={() => void run()}
              disabled={!ready || busy || !text.trim() || target === source}
              className="rounded-full bg-zomi-red px-5 py-2 text-sm font-semibold text-white transition hover:bg-zomi-red-dark disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? "Translating…" : "Translate"}
            </button>
          </div>
        </div>

        {models.map((m, i) => {
          const a = answers.find((x) => x.id === m.id);
          const res = a && a.results.length > 0 ? a.results[0] : null;
          const failed = a?.error || (!a && m.error);
          return (
            <section
              key={m.id}
              aria-label={m.label}
              className={`flex min-h-[200px] flex-col border-stone-300/50 lg:min-h-[240px] ${
                i < models.length - 1 ? "border-b md:border-b-0 md:border-r" : ""
              } ${vote === m.id ? "bg-emerald-50/50" : ""}`}
            >
              <div className="px-4 pt-3">
                <div className="flex items-baseline justify-between gap-2">
                  <h3 className="text-sm font-semibold text-zomi-ink">{m.label}</h3>
                  {a && res && <span className="shrink-0 text-xs text-zomi-muted">{a.seconds.toFixed(1)} s</span>}
                </div>
                <p className="text-xs leading-snug text-zomi-muted">{m.note}</p>
              </div>
              <div className="flex-1 px-4 py-3">
                {res && a ? (
                  <>
                    <p className="text-xs text-zomi-muted">{label(res.code)}</p>
                    <p className="whitespace-pre-wrap text-[1.05rem] leading-relaxed text-zomi-ink">{shown(a)}</p>
                    {second[m.id] && (
                      <p className="mt-1.5 text-xs leading-snug text-zomi-muted">
                        Its second choice. Its first was the same as the other model's.
                      </p>
                    )}
                  </>
                ) : failed ? (
                  <p className="text-sm text-zomi-red-dark">This model did not answer. The other one still works.</p>
                ) : !m.ready ? (
                  <p className="text-sm text-zomi-muted">This model is still loading on the server…</p>
                ) : (
                  <p className="text-sm text-zomi-muted">
                    {busy ? "Translating…" : "This model's translation appears here."}
                  </p>
                )}
              </div>
              {res && a && (
                <>
                  {answered.length > 1 && !identical && (
                    <div className="px-4 pb-3">
                      <button
                        type="button"
                        onClick={() => void prefer(m.id)}
                        disabled={voteState === "sending"}
                        aria-pressed={vote === m.id}
                        className={`rounded-full border px-3.5 py-1.5 text-sm font-medium transition disabled:opacity-60 ${
                          vote === m.id
                            ? chosen
                            : "border-zomi-red/40 bg-white text-zomi-red-dark hover:bg-zomi-red hover:text-white"
                        }`}
                      >
                        {vote === m.id ? "✓ You prefer this one" : "I prefer this one"}
                      </button>
                    </div>
                  )}
                  <FeedbackPanel
                    key={`${lastSource}::${m.id}::${base(a)}`}
                    result={{
                      srcText: lastSource,
                      srcLang: lastSourceLang,
                      tgtLang: res.code,
                      translation: base(a),
                      route: a.route || ZO_ROUTE,
                      pivotEnglish: null,
                      translationId: logIds[m.id] ?? null,
                    }}
                    outputText={shown(a)}
                    alternatives={[res.translation, ...(res.alternatives ?? [])].filter((t) => !same(t, base(a)))}
                    tgtLabel={label(res.code).split(" (")[0]}
                    onPickAlternative={(alt) => setPicked((cur) => ({ ...cur, [m.id]: alt }))}
                  />
                </>
              )}
            </section>
          );
        })}
      </div>

      {answered.length > 1 && (
        <div
          className="flex flex-wrap items-center gap-2 border-t border-stone-300/50 px-4 py-2.5 text-xs text-zomi-muted"
          aria-live="polite"
        >
          {identical ? (
            <span>Both models gave the same translation this time.</span>
          ) : (
            <>
              <span>Which translation is better? Choose under it, or:</span>
              <button
                type="button"
                onClick={() => void prefer("same")}
                disabled={voteState === "sending"}
                aria-pressed={vote === "same"}
                className={vote === "same" ? `rounded-full border px-3 py-1 text-xs ${chosen}` : otherChoice}
              >
                No difference
              </button>
              <button
                type="button"
                onClick={() => void prefer("neither")}
                disabled={voteState === "sending"}
                aria-pressed={vote === "neither"}
                className={vote === "neither" ? `rounded-full border px-3 py-1 text-xs ${chosen}` : otherChoice}
              >
                Neither is right
              </button>
              {voteState === "saved" && <span className="text-emerald-800">Saved. Thank you, this decides which model stays.</span>}
              {voteState === "failed" && (
                <span className="text-zomi-red-dark">Your choice was not saved. Please choose again.</span>
              )}
            </>
          )}
        </div>
      )}
    </div>

    <section className="mt-5 flex flex-wrap items-center gap-2" aria-label="Examples to try">
      <span className="text-sm text-zomi-muted">Try:</span>
      {EXAMPLES.map((ex) => (
        <button
          key={ex.text}
          type="button"
          onClick={() => tryExample(ex)}
          disabled={!ready || busy}
          className="max-w-full truncate rounded-full border border-stone-300/60 bg-white/60 px-3.5 py-1.5 text-sm text-zomi-ink transition hover:border-zomi-red/40 hover:bg-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {ex.text}
          <span className="ml-2 text-xs text-zomi-muted">
            {short(ex.source)} → {short(ex.target)}
          </span>
        </button>
      ))}
    </section>
    </>
  );
}
