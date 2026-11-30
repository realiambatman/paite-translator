import { useState } from "react";
import { requestModel } from "../services/api";

// Shown in place of the fine-tuned Paite translator (NLLB) while it is switched off on the server to leave
// its memory to the models being tested. The translator's own code is still in App.tsx and comes back when the
// server says it is on again. A visitor who misses it can say so here; the admin panel counts those.
const ASKED_KEY = "zomi-asked-nllb-back";

export function SwitchedOffModel() {
  const [asked, setAsked] = useState<boolean>(() => {
    try {
      return localStorage.getItem(ASKED_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [comment, setComment] = useState("");
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);

  const ask = async () => {
    setSending(true);
    setFailed(false);
    try {
      await requestModel("nllb-paite", comment);
      try {
        localStorage.setItem(ASKED_KEY, "1");
      } catch {
        /* the request is saved on the server either way */
      }
      setAsked(true);
    } catch {
      setFailed(true);
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="mt-3 rounded-2xl border border-dashed border-stone-300 bg-zomi-paper/60 px-5 py-6">
      <h2 className="font-serif text-lg font-semibold text-zomi-ink">The fine-tuned Paite translator is resting</h2>
      <p className="mt-2 max-w-2xl text-sm leading-relaxed text-zomi-muted">
        This was the first model on this site: a model fine-tuned for English and Paite, with other languages
        through Google Translate, and file and camera upload. It is switched off for now so the server has room
        for the two Zo models being compared and the four text checks. Nothing is deleted. If you used it and
        want it back, say so here. It can come back if enough people ask.
      </p>
      {asked ? (
        <p className="mt-4 text-sm text-emerald-800" role="status">
          Your request is counted. Thank you.
        </p>
      ) : (
        <div className="mt-4 flex max-w-xl flex-col gap-2 sm:flex-row sm:items-center">
          <input
            type="text"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={500}
            placeholder="What did you use it for? (optional)"
            aria-label="What did you use it for? Optional"
            className="min-w-0 flex-1 rounded-full border border-stone-300/60 bg-white px-4 py-2 text-sm text-zomi-ink outline-none transition focus:border-zomi-red/40"
          />
          <button
            type="button"
            onClick={() => void ask()}
            disabled={sending}
            className="shrink-0 rounded-full bg-zomi-red px-5 py-2 text-sm font-semibold text-white transition hover:bg-zomi-red-dark disabled:opacity-60"
          >
            {sending ? "Sending…" : "I want it back"}
          </button>
        </div>
      )}
      {failed && (
        <p className="mt-2 text-sm text-zomi-red-dark" role="alert">
          Your request was not saved. Please try again.
        </p>
      )}
    </div>
  );
}
