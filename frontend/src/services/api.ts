const API_BASE = import.meta.env.VITE_API_URL ?? "";

export type LangCode = string;

export interface Language {
  code: LangCode;
  label: string;
  provider: "hf" | "google";
  common?: boolean;
}

export interface TranslationLimits {
  max_tokens: number;
  max_chars: number;
  single_sentence_only: boolean;
}

export interface GoogleQuotaStatus {
  daily_char_limit: number | null;
  daily_chars_used: number;
  daily_chars_remaining: number | null;
  quota_exceeded: boolean;
  resets_at_utc: string;
}

export interface DecodingInfo {
  num_beams: number;
  repetition_penalty: number;
  no_repeat_ngram_size: number;
  alternatives: boolean;
}

export interface ModelStatus {
  ready: boolean;
  device: string;
  quantization: string;
  model_repo: string;
  languages: Language[];
  error: string | null;
  limits?: TranslationLimits;
  google_translate_enabled?: boolean;
  google_translate_configured?: boolean;
  google_quota?: GoogleQuotaStatus;
  object_storage_configured?: boolean;
  simplify_available?: boolean;
  decoding?: DecodingInfo;
  glossary_enabled?: boolean;
  /** false while the fine-tuned Paite model (NLLB) is switched off on the server; absent on older servers. */
  nllb_enabled?: boolean;
}

export interface TranslateResult {
  translation: string;
  src_lang: LangCode;
  tgt_lang: LangCode;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  const payload = await response.json().catch(() => ({}));

  if (!response.ok) {
    const detail =
      typeof payload.detail === "string"
        ? payload.detail
        : "Request failed. Please try again.";
    throw new Error(detail);
  }

  return payload as T;
}

export function fetchStatus(): Promise<ModelStatus> {
  return request<ModelStatus>("/api/status");
}

export async function fetchAlternatives(
  text: string,
  srcLang: LangCode,
  tgtLang: LangCode,
  signal?: AbortSignal,
): Promise<string[]> {
  const payload = await request<{ alternatives: string[] }>(
    "/api/translate/alternatives",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, src_lang: srcLang, tgt_lang: tgtLang }),
      signal,
    },
  );
  return payload.alternatives ?? [];
}

export async function simplifyEnglish(
  text: string,
  signal?: AbortSignal,
): Promise<string> {
  const payload = await request<{ text: string }>("/api/simplify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
    signal,
  });
  return payload.text;
}

export interface StreamUpdate {
  translation: string;
  current: number;
  total: number;
}

export interface StreamResult {
  translation: string;
  route?: string | null;
  pivotEnglish?: string | null;
  googleCharsUsed?: number;
  extractedText?: string;
  extractionMethod?: string;
  filename?: string;
  storageUrl?: string;
  storageKey?: string;
  source?: string;
}

export interface TranslateStreamEvent {
  translation?: string;
  current?: number;
  total?: number;
  route?: string | null;
  pivot_english?: string | null;
  google_chars_used?: number;
  extracted_text?: string;
  extraction_method?: string;
  filename?: string;
  storage_url?: string;
  storage_key?: string;
  source?: string;
  done: boolean;
  error?: string;
}

export function translateTextStream(
  text: string,
  srcLang: LangCode,
  tgtLang: LangCode,
  onChunk: (update: StreamUpdate) => void,
  signal?: AbortSignal,
  whole = false,   // test switch: each line in one piece, not sentence by sentence
): Promise<StreamResult> {
  return new Promise((resolve, reject) => {
    fetch(`${API_BASE}/api/translate/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        src_lang: srcLang,
        tgt_lang: tgtLang,
        whole,
      }),
      signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          const detail =
            typeof payload.detail === "string"
              ? payload.detail
              : "Request failed. Please try again.";
          throw new Error(detail);
        }

        const reader = response.body?.getReader();
        if (!reader) throw new Error("Streaming not supported.");

        const decoder = new TextDecoder();
        let buffer = "";
        let finalResult: StreamResult = { translation: "" };

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() ?? "";

          for (const line of lines) {
            if (!line.startsWith("data: ")) continue;
            const event = JSON.parse(line.slice(6)) as TranslateStreamEvent;
            if (event.error) throw new Error(event.error);
            if (event.translation !== undefined) {
              onChunk({
                translation: event.translation,
                current: event.current ?? 0,
                total: event.total ?? 0,
              });
            }
            if (event.done && event.translation !== undefined) {
              finalResult = {
                translation: event.translation,
                route: event.route ?? null,
                pivotEnglish: event.pivot_english ?? null,
                googleCharsUsed: event.google_chars_used ?? 0,
                extractedText: event.extracted_text,
                extractionMethod: event.extraction_method,
                filename: event.filename,
              };
            }
          }
        }
        resolve(finalResult);
      })
      .catch(reject);
  });
}

const FILE_ACCEPT = ".txt,.pdf,.docx,image/jpeg,image/png,image/webp,image/gif,image/bmp";

export { FILE_ACCEPT };

export interface SuggestedLanguage {
  code: LangCode;
  label: string;
}

export interface LanguageCheck {
  matches_source: boolean;
  detected_script: string | null;
  message: string | null;
  suggested_languages: SuggestedLanguage[];
}

export interface ExtractFileResult {
  text: string;
  method: string;
  filename: string;
  source: string;
  storage_url?: string;
  storage_key?: string;
  language_check?: LanguageCheck;
}

export async function extractFile(
  file: File,
  srcLang: LangCode,
  source: "upload" | "camera" = "upload",
  signal?: AbortSignal,
): Promise<ExtractFileResult> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("src_lang", srcLang);
  formData.append("source", source);

  const response = await fetch(`${API_BASE}/api/extract`, {
    method: "POST",
    body: formData,
    signal,
  });
  const payload = await response.json().catch(() => ({}));

  if (!response.ok) {
    const detail =
      typeof payload.detail === "string"
        ? payload.detail
        : "Could not read file. Please try again.";
    throw new Error(detail);
  }

  return payload as ExtractFileResult;
}

export function translateFileStream(
  file: File,
  srcLang: LangCode,
  tgtLang: LangCode,
  onChunk: (update: StreamUpdate & {
    extractedText?: string;
    extractionMethod?: string;
    filename?: string;
    storageUrl?: string;
    storageKey?: string;
    source?: string;
  }) => void,
  signal?: AbortSignal,
  source: "upload" | "camera" = "upload",
): Promise<StreamResult> {
  return new Promise((resolve, reject) => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("src_lang", srcLang);
    formData.append("tgt_lang", tgtLang);
    formData.append("source", source);

    fetch(`${API_BASE}/api/translate/file`, {
      method: "POST",
      body: formData,
      signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          const detail =
            typeof payload.detail === "string"
              ? payload.detail
              : "File translation failed. Please try again.";
          throw new Error(detail);
        }

        const reader = response.body?.getReader();
        if (!reader) throw new Error("Streaming not supported.");

        const decoder = new TextDecoder();
        let buffer = "";
        let finalResult: StreamResult = { translation: "" };

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() ?? "";

          for (const line of lines) {
            if (!line.startsWith("data: ")) continue;
            const event = JSON.parse(line.slice(6)) as TranslateStreamEvent;
            if (event.error) throw new Error(event.error);

            if (
              event.extracted_text !== undefined ||
              event.translation !== undefined
            ) {
              onChunk({
                translation: event.translation ?? "",
                current: event.current ?? 0,
                total: event.total ?? 0,
                extractedText: event.extracted_text,
                extractionMethod: event.extraction_method,
                filename: event.filename,
                storageUrl: event.storage_url,
                storageKey: event.storage_key,
                source: event.source,
              });
            }

            if (event.done && event.translation !== undefined) {
              finalResult = {
                translation: event.translation,
                route: event.route ?? null,
                pivotEnglish: event.pivot_english ?? null,
                googleCharsUsed: event.google_chars_used ?? 0,
                extractedText: event.extracted_text,
                extractionMethod: event.extraction_method,
                filename: event.filename,
                storageUrl: event.storage_url,
                storageKey: event.storage_key,
                source: event.source,
              };
            }
          }
        }
        resolve(finalResult);
      })
      .catch(reject);
  });
}

// ---- Our own models for English and the Zo languages (backend/zo_model.py) ----
export interface ZoLanguage {
  code: string;
  label: string;
  little_data: boolean;
}

/** One of the models that answer side by side. */
export interface ZoModelInfo {
  id: string;
  label: string;
  note: string;
  /** How its translations are marked in the translation log and the admin panel. */
  route: string;
  ready: boolean;
  error: string | null;
}

export interface ZoStatus {
  ready: boolean;
  error: string | null;
  languages: ZoLanguage[];
  default_target: string;
  default_extra: string[];
  /** Absent on a server from before the side-by-side page. */
  models?: ZoModelInfo[];
  loading?: boolean;
}

export interface ZoResult {
  code: string;
  label: string;
  translation: string;
  /** Other candidates from the beam search (main language only). */
  alternatives?: string[];
}

/** One model's answer to a request. */
export interface ZoModelAnswer extends ZoModelInfo {
  results: ZoResult[];
  seconds: number;
}

export interface ZoTranslation {
  results: ZoResult[];
  seconds: number;
  models?: ZoModelAnswer[];
  source_english?: boolean;
  english_only?: boolean;
}

export function fetchZoStatus(): Promise<ZoStatus> {
  return request<ZoStatus>("/api/zo/status");
}

/**
 * source is the language the text is in (never an answer); targets the languages to translate into.
 * Every loaded model answers (models). source_english is false when the text itself did not look like English;
 * english_only is true when the source said English but the text was not, and the server therefore answered
 * in English only.
 */
export function translateZo(
  text: string,
  source: string,
  targets: string[],
  signal?: AbortSignal,
  whole = false,   // test switch: each line in one piece, not sentence by sentence
): Promise<ZoTranslation> {
  return request("/api/zo/translate", {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, source, target: targets[0] ?? "en", extra: targets.slice(1), whole }),
  });
}

/** A random id kept in this browser, so one person's vote counts once. Nothing personal is in it. */
export function visitorId(): string {
  const KEY = "zomi-visitor-id";
  try {
    const have = localStorage.getItem(KEY);
    if (have && have.length >= 8) return have;
    const made =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
    localStorage.setItem(KEY, made);
    return made;
  } catch {
    return `no-storage-${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
  }
}

function post<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** preferred: a model id, or "same" (no difference), or "neither". */
export function preferZo(input: {
  srcLang: string;
  tgtLang: string;
  srcText: string;
  outputs: { model: string; label: string; text: string }[];
  preferred: string;
}): Promise<{ ok: boolean }> {
  return post("/api/zo/prefer", {
    visitor: visitorId(),
    src_lang: input.srcLang,
    tgt_lang: input.tgtLang,
    src_text: input.srcText,
    outputs: input.outputs,
    preferred: input.preferred,
  });
}

/** The visitor wants a model that is switched off back (the fine-tuned Paite model). */
export function requestModel(model: string, comment: string): Promise<{ ok: boolean }> {
  return post("/api/models/request", { visitor: visitorId(), model, comment: comment.trim() || null });
}

// ---- The four small text classifiers (backend/classifiers.py) ----
export interface ClassifierInfo {
  id: string;
  title: string;
  question: string;
  labels: { code: string; label: string }[];
  /** Share of held-out test lines it labels right (0 to 1). */
  accuracy: number | null;
  test_rows: number | null;
  trained: string | null;
}

export interface ClassifyStatus {
  ready: boolean;
  error: string | null;
  models: ClassifierInfo[];
}

export interface ClassifiedLine {
  text: string;
  words: number;
  /** For each classifier: its three best labels, best first, with how sure it is (0 to 1). */
  labels: Record<string, { code: string; label: string; sure: number }[]>;
}

export function fetchClassifyStatus(): Promise<ClassifyStatus> {
  return request<ClassifyStatus>("/api/classify/status");
}

export function classifyText(text: string): Promise<{ lines: ClassifiedLine[]; dropped: number }> {
  return post("/api/classify", { text });
}
