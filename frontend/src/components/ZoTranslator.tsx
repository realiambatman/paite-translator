import { useEffect, useRef, useState } from "react";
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
  id: "small-ft",
  label: "Zo small",
  note: "Trained from scratch on Zo text, then one more pass over lines that reviewers checked and corrected.",
  route: "own-125m-ft1",
  ready: true,
  error: null,
};
// Sentences to try with one click. Chosen because both models get them right: the first Paite ones are wordings
// the owner confirmed; the rest are lines from the held-out test that reviewers accepted in both languages and
// that both models translate into exactly the accepted line (checked 30 Nov 2026 with the site's own decoding).
const EXAMPLES: { text: string; source: string; target: string }[] = [
  { text: "Good morning, how are you?", source: "en", target: "pck" },
  { text: "Who is this?", source: "en", target: "lus" },
  { text: "I want to see your face.", source: "en", target: "ctd" },
  { text: "I know my husband.", source: "en", target: "hmr" },
  { text: "But you don't understand.", source: "en", target: "zom" },
  { text: "Python a website bawl ding ka zil hi.", source: "pck", target: "en" },
  { text: "Chibai, i dam em?", source: "lus", target: "en" },
  // one Zo language straight into another
  { text: "Na gelh ut hia?", source: "pck", target: "lus" },
  { text: "Hetah hian ka awm ang.", source: "lus", target: "pck" },
  { text: "Naupangte in zong hih uh hi.", source: "ctd", target: "pck" },
  { text: "Lungkham kei in.", source: "pck", target: "tcz" },
];
const NAMES: Record<string, string> = {
  en: "English", pck: "Paite", lus: "Mizo", ctd: "Tedim", hmr: "Hmar", tcz: "Thadou", vap: "Vaiphei", zom: "Zou",
  smt: "Simte", gnb: "Gangte", cnh: "Hakha", cfm: "Falam", csy: "Siyin",
};
const TYPE_PAUSE_MS = 600;     // translate this long after the last key press
const LOG_AFTER_MS = 3000;     // log a translation only once the text has stayed unchanged this long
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
  const [vote, setVote] = useState<string | null>(null);              // a model id, "same" or "neither"
  const [voteState, setVoteState] = useState<VoteState>("idle");
  const [lastSource, setLastSource] = useState("");
  const [lastSourceLang, setLastSourceLang] = useState("en");
  const [notEnglish, setNotEnglish] = useState(false);   // source was English, but the text was not
  const [busy, setBusy] = useState(false);
  const [whole, setWhole] = useState(true);           // on by default (owner, 3 Dec 2026): our models use the context of the whole line
  const [lastWhole, setLastWhole] = useState(false);
  // Live translation, as on Google Translate (owner, 30 Nov 2026): no button; the text is translated a moment
  // after the visitor stops typing. A newer request cancels the one before it, and a translation is written to
  // the log only once it has stayed on screen for LOG_AFTER_MS, so the log does not fill with half-typed words.
  const inFlight = useRef<AbortController | null>(null);
  // the thumbs-up and "Suggest a fix" buttons sit on each model's name line (owner, 30 Nov) and drive its panel
  const [fbTrigger, setFbTrigger] = useState<Record<string, { kind: "up" | "fix"; n: number }>>({});
  const [fbMode, setFbMode] = useState<Record<string, "idle" | "correcting" | "done">>({});
  const press = (id: string, kind: "up" | "fix") =>
    setFbTrigger((cur) => ({ ...cur, [id]: { kind, n: (cur[id]?.n ?? 0) + 1 } }));
  const logTimer = useRef<number | null>(null);
  // the save that is waiting for LOG_AFTER_MS; done at once if the visitor votes or leaves the page first
  const pendingLog = useRef<(() => void) | null>(null);
  const flushLog = () => {
    if (logTimer.current) window.clearTimeout(logTimer.current);
    logTimer.current = null;
    const f = pendingLog.current;
    pendingLog.current = null;
    f?.();
  };
  useEffect(() => {
    const onHide = () => {
      if (document.visibilityState === "hidden") flushLog();
    };
    document.addEventListener("visibilitychange", onHide);
    return () => document.removeEventListener("visibilitychange", onHide);
  }, []);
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
    // before the server has sent its list (the examples are already on the page), never show a bare code
    return l ? l.label + (l.little_data ? " (little data, unreliable)" : "") : NAMES[code] ?? code;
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
  // Each column always shows its model's own first answer, also when the two are the same: another candidate
  // in its place could put a wrong line where the model had the right one (owner, 30 Nov).
  const shown = (a: ZoModelAnswer) => picked[a.id] ?? a.results[0].translation;
  const identical = answered.length > 1 && answered.every((a) => same(a.results[0].translation, answered[0].results[0].translation));

  const clearAnswers = () => {
    setAnswers([]);
    setLogIds({});
    setPicked({});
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
    if (!runText.trim() || runTarget === runSource) return;
    inFlight.current?.abort();
    const ctl = new AbortController();
    inFlight.current = ctl;
    if (logTimer.current) window.clearTimeout(logTimer.current);   // the text changed: the old one is not saved
    pendingLog.current = null;
    setBusy(true);
    setError(null);
    try {
      const r = await translateZo(runText, runSource, [runTarget], ctl.signal, whole);
      if (ctl.signal.aborted) return;
      // a server from before the side-by-side page answers with the first model only
      const got: ZoModelAnswer[] = r.models?.length
        ? r.models
        : [{ ...FIRST_MODEL, results: r.results, seconds: r.seconds }];
      const withText = got.filter((a) => a.results.length > 0);
      setAnswers(got);
      setFbTrigger({});
      setFbMode({});
      setNotEnglish(runSource === "en" && r.source_english === false);
      setLastSource(runText);
      setLastSourceLang(runSource);
      setLastWhole(whole);
      setLogIds({});
      setPicked({});
      setVote(null);
      setVoteState("idle");
      // each model's translation is logged on its own, so it can be rated and corrected on its own in the
      // admin panel; only once the visitor has stopped changing the text
      const save = async () => {
        const ids = await Promise.all(
          withText.map((a) =>
            saveTranslationLog({
              srcLang: runSource,
              tgtLang: a.results[0].code,
              srcText: runText.slice(0, 1000),
              tgtText: a.results[0].translation.slice(0, 1500),
              route: a.route || ZO_ROUTE,
              source: "text",
              alternatives: a.results[0].alternatives ?? [],
            }),
          ),
        );
        if (inFlight.current === ctl) setLogIds(Object.fromEntries(withText.map((a, i) => [a.id, ids[i]])));
      };
      pendingLog.current = () => void save();
      logTimer.current = window.setTimeout(flushLog, LOG_AFTER_MS);
    } catch (e) {
      if (ctl.signal.aborted) return;
      setError(e instanceof Error ? e.message : "Translation failed. Please try again.");
    } finally {
      if (inFlight.current === ctl) setBusy(false);
    }
  };

  // Translate a moment after the text or a language changes; an empty box clears the answers.
  useEffect(() => {
    if (!status?.ready) return;
    if (!text.trim()) {
      inFlight.current?.abort();
      if (logTimer.current) window.clearTimeout(logTimer.current);
      pendingLog.current = null;
      setBusy(false);
      clearAnswers();
      return;
    }
    if (text === lastSource && source === lastSourceLang && whole === lastWhole
        && answers[0]?.results[0]?.code === target) return;
    // still typing: the translation on screen is not the final one, so it is not saved
    if (logTimer.current) window.clearTimeout(logTimer.current);
    logTimer.current = null;
    pendingLog.current = null;
    const t = window.setTimeout(() => void run({ text, source, target }), TYPE_PAUSE_MS);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, source, target, whole, status?.ready]);

  const tryExample = (ex: (typeof EXAMPLES)[number]) => {
    setSource(ex.source);
    setTarget(ex.target);
    setText(ex.text);      // the live translation picks it up
  };

  const prefer = async (choice: string) => {
    if (voteState === "sending" || answered.length < 2) return;
    flushLog();      // a vote means the visitor is done with this text: save it now
    setVote(choice);
    setVoteState("sending");
    try {
      await preferZo({
        srcLang: lastSourceLang,
        tgtLang: answered[0].results[0].code,
        srcText: lastSource,
        outputs: answered.map((a) => ({ model: a.id, label: a.label, text: a.results[0].translation })),
        preferred: choice,
      });
      setVoteState("saved");
    } catch {
      setVoteState("failed");
    }
  };

  const [copied, setCopied] = useState(false);
  const copy = async (t: string) => {
    try {
      await navigator.clipboard.writeText(t);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // clipboard blocked: nothing else to do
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
      <div className="border-b border-stone-300/50 px-3 py-2.5 sm:px-4">
      <div className="flex min-w-0 items-center gap-1 md:w-1/2">
        <LanguagePicker
          value={source}
          onChange={changeSource}
          options={options}
          disabled={!ready}
          ariaLabel="The language your text is in"
          className="flex-1"
        />
        <button
          type="button"
          onClick={swap}
          disabled={!ready}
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
          disabled={!ready}
          ariaLabel="The language to translate into"
          align="right"
        />
      </div>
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

      {models.length === 1 ? (
        // One model (the usual case since 3 Dec 2026): the Paite tab's layout, the model's name on the tab only.
        (() => {
          const m = models[0];
          const a = answers.find((x) => x.id === m.id);
          const res = a && a.results.length > 0 ? a.results[0] : null;
          const failed = a?.error || (!a && m.error);
          return (
            <div className="grid md:grid-cols-2">
              <section className="flex min-h-[260px] flex-col md:min-h-[360px] md:border-r md:border-stone-300/50">
                <div className="flex items-center justify-between gap-2 px-4 pt-3 text-xs text-zomi-muted">
                  <span>{short(source)}</span>
                  {text && (
                    <button
                      type="button"
                      onClick={() => setText("")}
                      className="rounded-full px-2 py-0.5 text-zomi-muted transition hover:bg-white hover:text-zomi-red"
                    >
                      Clear
                    </button>
                  )}
                </div>
                <textarea
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  placeholder={fromEnglish ? "Type English text here." : `Type ${short(source)} text here.`}
                  aria-label="Text to translate"
                  className="min-h-[160px] flex-1 resize-none border-0 bg-transparent px-4 py-2 text-[17px] leading-relaxed text-zomi-ink outline-none placeholder:text-stone-400 md:min-h-[240px]"
                />
                <div className="flex items-center justify-between gap-3 border-t border-stone-300/40 px-4 py-3 text-xs text-zomi-muted" aria-live="polite">
                  <span>{busy ? "Translating…" : stateLine}</span>
                  <label
                    className="inline-flex shrink-0 cursor-pointer select-none items-center gap-1.5"
                    title="Off: the text is cut into sentences, each translated on its own, then joined. On: each line goes to the model in one piece (a test)."
                  >
                    <input
                      type="checkbox"
                      checked={whole}
                      onChange={(e) => setWhole(e.target.checked)}
                      className="accent-zomi-red"
                    />
                    Whole text at once
                  </label>
                </div>
              </section>
              <section className="flex min-h-[260px] flex-col border-t border-stone-300/50 bg-white/40 md:min-h-[360px] md:border-t-0">
                <div className="flex items-center justify-between gap-2 px-4 pt-3 text-xs text-zomi-red-dark">
                  <span>{short(res?.code ?? target)}</span>
                  {res && a && (
                    <button
                      type="button"
                      onClick={() => void copy(shown(a))}
                      className="rounded-full px-2 py-0.5 text-zomi-muted transition hover:bg-white hover:text-zomi-red"
                    >
                      {copied ? "Copied" : "Copy"}
                    </button>
                  )}
                </div>
                <div className="min-h-[160px] flex-1 overflow-y-auto px-4 py-2 md:min-h-[240px]">
                  {res && a ? (
                    <p className="whitespace-pre-wrap font-serif text-[19px] leading-[1.7] text-zomi-ink">{shown(a)}</p>
                  ) : failed ? (
                    <p className="pt-1 text-sm text-zomi-red-dark">The model did not answer. Please try again.</p>
                  ) : !m.ready ? (
                    <p className="pt-1 text-sm text-zomi-muted">The model is still loading on the server…</p>
                  ) : (
                    <p className="pt-1 font-serif text-lg italic text-stone-400">
                      {busy ? "Translating…" : `${short(target)} appears here.`}
                    </p>
                  )}
                </div>
                {res && a && (
                  <FeedbackPanel
                    key={`${lastSource}::${m.id}::${res.translation}`}
                    result={{
                      srcText: lastSource,
                      srcLang: lastSourceLang,
                      tgtLang: res.code,
                      translation: res.translation,
                      route: a.route || ZO_ROUTE,
                      pivotEnglish: null,
                      translationId: logIds[m.id] ?? null,
                    }}
                    outputText={shown(a)}
                    alternatives={res.alternatives ?? []}
                    tgtLabel={short(res.code)}
                    onPickAlternative={(alt) => setPicked((cur) => ({ ...cur, [m.id]: alt }))}
                  />
                )}
              </section>
            </div>
          );
        })()
      ) : (
      <>
      {/* Your text, then the models. On a wide screen each model is a column (its answer above, its suggestions and
          feedback below). On a phone the two answers come first, one under the other, so the second model is not
          missed below the first one's suggestions; the suggestions and feedback follow (owner, 30 Nov 2026). */}
      <div className={`grid ${models.length > 1 ? "lg:grid-cols-3" : "md:grid-cols-2"}`}>
        <div
          className={`flex flex-col border-b border-stone-300 ${
            models.length > 1 ? "lg:border-b-0 lg:border-r" : "md:border-b-0 md:border-r"
          }`}
        >
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={fromEnglish ? "Type English text here." : `Type ${short(source)} text here.`}
            aria-label="Text to translate"
            className="block min-h-[110px] w-full flex-1 resize-y bg-transparent px-4 py-3 text-[1.05rem] leading-relaxed text-zomi-ink outline-none placeholder:text-zomi-muted/70 lg:min-h-[180px]"
          />
          <div className="flex items-center justify-between gap-2 px-4 pb-2 text-xs text-zomi-muted" aria-live="polite">
            <span>{stateLine}</span>
            <span className="inline-flex items-center gap-3">
              <span>{busy ? "Translating…" : ""}</span>
              <label className="inline-flex cursor-pointer select-none items-center gap-1.5" title="Off: the text is cut into sentences, each translated on its own, then joined. On: each line goes to the model in one piece (a test).">
                <input
                  type="checkbox"
                  checked={whole}
                  onChange={(e) => setWhole(e.target.checked)}
                  className="accent-zomi-red"
                />
                Whole text at once
              </label>
            </span>
          </div>
        </div>

        <div
          className={`grid ${models.length > 1 ? "md:grid-cols-2 lg:col-span-2" : ""} md:grid-rows-[auto_1fr]`}
        >
          {models.map((m, i) => {
            const a = answers.find((x) => x.id === m.id);
            const res = a && a.results.length > 0 ? a.results[0] : null;
            const failed = a?.error || (!a && m.error);
            // where each part goes: phone = answers first, then extras; wide screen = one column per model
            const place = [
              ["order-1 md:order-none md:col-start-1 md:row-start-1", "order-3 md:order-none md:col-start-1 md:row-start-2"],
              ["order-2 md:order-none md:col-start-2 md:row-start-1", "order-4 md:order-none md:col-start-2 md:row-start-2"],
            ][Math.min(i, 1)];
            const divider = i < models.length - 1 ? "md:border-r md:border-stone-300" : "";
            const accent = i === 0 ? "border-l-stone-400" : "border-l-zomi-red";
            return [
              <section
                key={m.id}
                aria-label={m.label}
                className={`${place[0]} ${divider} flex flex-col border-b border-l-4 border-b-stone-300 ${accent} md:border-b-0 ${
                  vote === m.id ? "bg-emerald-50/60" : ""
                }`}
              >
                <div className="flex items-center justify-between gap-2 border-b border-stone-300/70 bg-stone-200/40 px-4 py-1.5">
                  <div className="min-w-0">
                    <h3 className="text-sm font-semibold text-zomi-ink">{m.label}</h3>
                  </div>
                  {a && res && (fbMode[m.id] ?? "idle") === "idle" && (
                    <div className="flex shrink-0 items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => press(m.id, "up")}
                        aria-label={`${m.label}: this translation is right`}
                        title="This translation is right"
                        className="rounded-full border border-stone-300 bg-white/70 px-2 py-0.5 text-xs text-zomi-ink transition hover:border-emerald-500/60 hover:bg-white"
                      >
                        👍
                      </button>
                      <button
                        type="button"
                        onClick={() => press(m.id, "fix")}
                        className="rounded-full border border-stone-300 bg-white/70 px-2.5 py-0.5 text-xs text-zomi-ink transition hover:border-zomi-red/40 hover:bg-white"
                      >
                        Suggest a fix
                      </button>
                    </div>
                  )}
                </div>
                <div className="min-h-[96px] flex-1 px-4 py-3 md:min-h-0">
                  {res && a ? (
                    <>
                      <p className="text-xs text-zomi-muted">{label(res.code)}</p>
                      <p className="whitespace-pre-wrap text-[1.05rem] leading-relaxed text-zomi-ink">{shown(a)}</p>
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
                {res && a && answered.length > 1 && !identical && (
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
              </section>,
              // always there on a wide screen, so each model's column (and its coloured edge) runs to the bottom
              <div
                key={m.id + "-more"}
                className={`${place[1]} ${divider} ${
                  res && a ? "border-b border-b-stone-300 md:border-t md:border-t-stone-300/70" : "hidden md:block"
                } border-l-4 ${accent} md:border-b-0`}
              >
                {res && a && (
                <>
                  <p className="px-4 pt-2 text-xs font-semibold text-zomi-muted md:hidden">{m.label}</p>
                  <FeedbackPanel
                    key={`${lastSource}::${m.id}::${res.translation}`}
                    result={{
                      srcText: lastSource,
                      srcLang: lastSourceLang,
                      tgtLang: res.code,
                      translation: res.translation,
                      route: a.route || ZO_ROUTE,
                      pivotEnglish: null,
                      translationId: logIds[m.id] ?? null,
                    }}
                    outputText={shown(a)}
                    alternatives={res.alternatives ?? []}
                    tgtLabel={label(res.code).split(" (")[0]}
                    onPickAlternative={(alt) => setPicked((cur) => ({ ...cur, [m.id]: alt }))}
                    hideActions
                    trigger={fbTrigger[m.id] ?? null}
                    onModeChange={(md) => setFbMode((cur) => (cur[m.id] === md ? cur : { ...cur, [m.id]: md }))}
                  />
                </>
                )}
              </div>,
            ];
          })}
        </div>
      </div>
      </>
      )}

      {answered.length > 1 && (
        <div
          className="flex flex-wrap items-center gap-2 border-t border-stone-300 px-4 py-2.5 text-xs text-zomi-muted"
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
          key={`${ex.source}>${ex.target}:${ex.text}`}
          type="button"
          onClick={() => tryExample(ex)}
          disabled={!ready}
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
