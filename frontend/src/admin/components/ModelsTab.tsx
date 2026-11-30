import { useCallback, useEffect, useState } from "react";
import { fetchModelFeedback, type ModelFeedback } from "../api";
import { formatFull, parseDate } from "../format";

const formatDateTime = (value: string) => formatFull(parseDate(value));

interface Props {
  token: string;
  langLabel: (code: string | null) => string;
  onAuthError: (err: unknown) => boolean;
}

// What visitors said about the models being tested: which of the two Zo models' translations they prefer
// (the page shows both side by side), and how many asked for the switched-off Paite model (NLLB) back.
const OTHER: Record<string, string> = { same: "No difference", neither: "Neither is right" };

export function ModelsTab({ token, langLabel, onAuthError }: Props) {
  const [data, setData] = useState<ModelFeedback | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await fetchModelFeedback(token));
    } catch (err) {
      if (!onAuthError(err)) setError(err instanceof Error ? err.message : "Could not load the model feedback.");
    } finally {
      setLoading(false);
    }
  }, [token, onAuthError]);

  useEffect(() => {
    void load();
  }, [load]);

  const votes = data?.votes;
  const name = (key: string) => votes?.labels[key] ?? OTHER[key] ?? key;
  // the models first, in the order they are shown on the page, then "no difference" and "neither"
  const choices = votes ? [...Object.keys(votes.labels), ...Object.keys(OTHER)] : [];
  const count = (key: string) => votes?.preferred[key] ?? 0;
  const share = (n: number) => (votes && votes.total ? `${Math.round((100 * n) / votes.total)}%` : "0%");

  return (
    <div className="px-4 py-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-serif text-lg font-semibold text-zomi-ink">Models being tested</h2>
        <button
          type="button"
          onClick={() => void load()}
          disabled={loading}
          className="rounded-full border border-stone-300/60 bg-white px-3 py-1 text-xs text-zomi-ink transition hover:bg-zomi-cream disabled:opacity-60"
        >
          {loading ? "Loading…" : "Reload"}
        </button>
      </div>
      {error && (
        <p role="alert" className="mt-3 rounded-lg bg-zomi-red/5 px-3 py-2 text-zomi-red-dark">
          {error}
        </p>
      )}
      {data && data.stored_in !== "firestore" && (
        <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-stone-700">
          Stored in a {data.stored_in}: fine for trying the page, lost when the server is rebuilt.
        </p>
      )}

      {votes && (
        <>
          <h3 className="mt-5 font-semibold text-zomi-ink">
            Which translation visitors prefer
            <span className="ml-2 font-normal text-zomi-muted">
              {votes.total.toLocaleString()} {votes.total === 1 ? "choice" : "choices"}
            </span>
          </h3>
          {votes.total === 0 ? (
            <p className="mt-2 text-zomi-muted">
              Nobody has chosen yet. A choice is saved when a visitor presses "I prefer this one", "No
              difference" or "Neither is right" under two translations.
            </p>
          ) : (
            <>
              <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                {choices.map((key) => (
                  <div key={key} className="rounded-xl border border-stone-300/50 bg-white/70 px-3 py-2.5">
                    <div className="text-zomi-muted">{name(key)}</div>
                    <div className="mt-0.5 text-2xl font-semibold tabular-nums text-zomi-ink">
                      {count(key).toLocaleString()}
                      <span className="ml-2 text-sm font-normal text-zomi-muted">{share(count(key))}</span>
                    </div>
                  </div>
                ))}
              </div>

              <div className="mt-4 overflow-x-auto">
                <table className="w-full min-w-[520px] border-collapse">
                  <caption className="pb-1 text-left text-xs text-zomi-muted">By the language translated into</caption>
                  <thead>
                    <tr className="border-b border-stone-300/50 text-left text-xs text-zomi-muted">
                      <th scope="col" className="py-1.5 pr-3 font-semibold">Language</th>
                      {choices.map((key) => (
                        <th key={key} scope="col" className="px-3 py-1.5 text-right font-semibold">
                          {name(key)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(votes.by_language).map(([lang, counts]) => (
                      <tr key={lang} className="border-b border-stone-300/30 last:border-b-0">
                        <th scope="row" className="py-1.5 pr-3 text-left font-normal text-zomi-ink">
                          {langLabel(lang)}
                        </th>
                        {choices.map((key) => (
                          <td key={key} className="px-3 py-1.5 text-right tabular-nums text-zomi-ink">
                            {counts[key] ?? 0}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <h3 className="mt-5 font-semibold text-zomi-ink">Latest choices</h3>
              <ul className="mt-2 divide-y divide-stone-300/30">
                {votes.recent.map((v) => (
                  <li key={v.id} className="py-3">
                    <div className="flex flex-wrap items-center gap-2 text-xs text-zomi-muted">
                      <span className="font-medium text-zomi-ink">
                        {langLabel(v.src_lang)} → <span className="text-zomi-red-dark">{langLabel(v.tgt_lang)}</span>
                      </span>
                      <span>{v.created_at ? formatDateTime(v.created_at) : ""}</span>
                      {(v.preferred === "same" || v.preferred === "neither") && (
                        <span className="rounded-full bg-stone-200/70 px-2 py-0.5 text-zomi-ink">{name(v.preferred)}</span>
                      )}
                    </div>
                    <p className="mt-1 whitespace-pre-wrap text-zomi-ink">{v.src_text}</p>
                    <div className="mt-2 grid gap-2 md:grid-cols-2">
                      {v.outputs.map((o) => (
                        <div
                          key={o.model}
                          className={`rounded-lg border px-3 py-2 ${
                            v.preferred === o.model
                              ? "border-emerald-600/40 bg-emerald-50"
                              : "border-stone-300/50 bg-white/60"
                          }`}
                        >
                          <div className="text-xs text-zomi-muted">
                            {o.label}
                            {v.preferred === o.model && <span className="ml-2 font-semibold text-emerald-800">✓ preferred</span>}
                          </div>
                          <p className="mt-0.5 whitespace-pre-wrap font-serif text-zomi-ink">{o.text}</p>
                        </div>
                      ))}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}

      {data &&
        Object.entries(data.requests).map(([model, r]) => (
          <section key={model} className="mt-6 border-t border-stone-300/50 pt-4">
            <h3 className="font-semibold text-zomi-ink">
              Asked to bring back: {r.label}
              <span className="ml-2 font-normal text-zomi-muted">
                {r.people.toLocaleString()} {r.people === 1 ? "person" : "people"}
                {r.latest ? `, latest ${formatDateTime(r.latest)}` : ""}
              </span>
            </h3>
            {r.people === 0 ? (
              <p className="mt-2 text-zomi-muted">Nobody has pressed "I want it back" on its tab yet.</p>
            ) : r.notes.length === 0 ? (
              <p className="mt-2 text-zomi-muted">Nobody left a note.</p>
            ) : (
              <ul className="mt-2 space-y-1.5">
                {r.notes.map((n, i) => (
                  <li key={i} className="rounded-lg bg-white/60 px-3 py-2 text-zomi-ink">
                    {n.comment}
                    <span className="ml-2 text-xs text-zomi-muted">{n.created_at ? formatDateTime(n.created_at) : ""}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ))}
    </div>
  );
}
