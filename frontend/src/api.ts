/** One place for every request: adds the CSRF header, turns errors into readable messages. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function api<T>(path: string, options: { method?: string; body?: unknown; file?: File } = {}): Promise<T> {
  const headers: Record<string, string> = { "X-Requested-With": "career-agent" };
  let body: BodyInit | undefined;
  if (options.file) {
    const form = new FormData();
    form.append("file", options.file);
    body = form;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { method: options.method ?? (body ? "POST" : "GET"), headers, body });
  } catch {
    throw new ApiError("The app's server is not running. Start it, then try again.", 0);
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(typeof data?.detail === "string" ? data.detail : `The request failed (${res.status}).`, res.status);
  }
  return data as T;
}

export type Status = "new" | "saved" | "shortlisted" | "pending" | "applied" | "interview" | "rejected" | "dismissed";

/** The period a past search covered. Every search since 2026-12-28 covers the last 24 hours. */
export type Posted = "24h" | "7d" | "30d" | "any";
export interface Person { name: string; role: string; email: string; phone: string; linkedin: string }
/** Published, checked facts only. `checked` is false until the agent has looked. */
export interface ContactCard {
  website: string; careers_url: string; careers_source: string; apply_via: string;
  email: { email: string; found_in: string; url: string; official_domain: boolean } | null; people: Person[]; checked: boolean;
}
export interface JobRow {
  id: number; company: string; title: string; location: string; work_mode: string; salary: string; match_score: number | null; status: Status;
  apply_url: string; sources: { source: string; url: string }[]; found_on: string; posted_at: string | null; recent: boolean; discovered_at: string; needs_description: boolean;
  resume_id: number | null; cover_letter_id: number | null; verdict: string; contact: ContactCard;
}
/** Jobs posted in the last 24 hours (`recent`), plus older ones the user saved, shortlisted, applied to or has documents for. */
export interface JobList { jobs: JobRow[]; recent: number; last_search: { at: string } | null }
export interface Match {
  score: number; parts: Record<string, number>; matched: { skill: string; how: string; evidence: string; importance: string }[];
  missing: { skill: string; importance: string }[]; why: string[]; gaps: string[]; blockers: string[]; limits: string[]; location_note: string; verdict: string;
  experience: { asked_min: number | null; asked_max: number | null; yours: number };
}
export interface Change { id: string; where: string; before: string; after: string; state: "rewritten" | "kept"; reason: string }
export interface Doc {
  id: number; version: number; created_at: string;
  content: { greeting?: string; paragraphs?: string[]; date?: string; company?: string; job_title?: string; contact?: { name: string } };
  report: { changes?: Change[]; removed?: string[]; edited?: boolean;
    keywords?: { present: string[]; in_context: string[]; absent: string[]; coverage: number };
    ats?: { pages: number; text_readable: boolean; contact_readable: boolean; images: number; headings: string[] } };
}
export interface EmailFact { email: string; kind: string; verified: boolean; found_in: string; url: string; quote: string; free_mail: boolean; official_domain: boolean; accepts_mail: boolean | null }
export interface CompanyInfo {
  name: string; website: string; website_source: string; linkedin: string; careers_url: string; overview: string; products: string[]; industry: string;
  headquarters: string; size: string; emails: EmailFact[]; people: { name: string; role: string; quote: string }[]; sources: { title: string; url: string }[]; notes: string[];
}
export interface Mail {
  id: number; job_id: number; job_title: string; company: string; kind: string; to_email: string; evidence: Partial<EmailFact>; subject: string; body: string;
  state: "draft" | "approved" | "sending" | "sent" | "failed" | "uncertain" | "declined"; error: string; sent_at: string | null; hash: string;
  attachments: { id: number; name: string }[];
}
export interface ReplyMail { id: number; sender: string; subject: string; body: string; received_at: string; category: string; summary: string; evidence: string }
export interface Guide {
  url: string; host: string; via: string; kind: string; careers_url: string; linkedin: boolean; email: EmailFact | null; email_possible: boolean; recommended: "portal" | "email";
  include: string[]; instructions: string[]; people: Person[]; warnings: string[]; still_needed?: string[];
}
export interface App {
  id: number; channel: string; guide: Guide; answers: { question: string; answer: string }[]; state: "pending" | "approved" | "submitted" | "declined";
  approved_at: string | null; submitted_at: string | null; messages: Mail[]; replies: ReplyMail[];
}
export interface JobFull extends JobRow {
  description: string; match: Match | null; skills: string[]; company_info: CompanyInfo | null; resume: Doc | null; cover_letter: Doc | null; application: App | null;
  outreach: { connection_note: string; recruiter_message: string } | null; events: { at: string; actor: string; from: Status | ""; to: Status | ""; note: string }[];
}
export interface Run {
  id: number; kind: string; trigger: string; posted: Posted | ""; status: "queued" | "running" | "completed" | "awaiting_approval" | "failed" | "cancelled"; error: string;
  created_at: string; started_at: string | null; finished_at: string | null;
  steps: { key: string; title: string; agent: string; status: "waiting" | "running" | "done" | "partial" | "failed"; done: number; total: number; summary: string }[];
  events: { at: string; level: string; agent: string; message: string }[];
}
export interface Dashboard {
  stats: Record<"discovered" | "matching" | "shortlisted" | "resumes" | "cover_letters" | "pending" | "submitted" | "interviews" | "rejected", number>;
  waiting_steps: number; min_match: number; needs_description: number; ready: { nvidia: boolean; resume: boolean; profile: boolean; preferences: boolean; gmail: boolean };
  schedule: { enabled: boolean; hours: number };
}
export interface Bullet { id: string; text: string }
export interface ProfileData {
  contact: { name: string; email: string; phone: string; location: string; links: string[] }; current_role: string; total_years: number; level: string; summary: string;
  skills: { category: string; items: string[] }[];
  experience: { id: string; title: string; company: string; location: string; start: string; end: string; current: boolean; bullets: Bullet[]; technologies: string[] }[];
  projects: { id: string; name: string; description: string; bullets: Bullet[]; technologies: string[] }[];
  education: { degree: string; institution: string; year: string; details: string }[]; certifications: { name: string; issuer: string; year: string }[];
  achievements: string[]; languages: string[];
}
export interface Analysis { strengths?: string[]; weaknesses?: string[]; missing_skills?: string[]; improvements?: string[]; suggested_roles?: string[]; left_out?: string[] }
export interface ProfileInfo { resume: { filename: string; uploaded_at: string } | null; analysed: boolean; profile: ProfileData | null; analysis: Analysis | null; edited: boolean }
export interface Prefs {
  titles: string[]; locations: string[]; country: string; work_modes: string[]; open_to_relocate: boolean; min_salary: number | null; salary_currency: string;
  exclude_titles: string[]; exclude_companies: string[]; max_age_days: number; min_match: number; score_per_run: number; shortlist_per_run: number; disabled_sources: string[];
  default_boards: boolean; boards: { ats: string; token: string; name: string; website: string }[]; schedule_enabled: boolean; schedule_hours: number; follow_up_days: number;
  notice_period: string; expected_salary: string; current_salary: string; work_authorization: string;
}
export interface PrefsInfo { preferences: Prefs; suggested_titles: string[]; sources: { key: string; label: string; needs: string[]; note: string; paid: boolean }[]; default_boards: string[] }
export interface Integrations {
  credentials: Record<string, { set: boolean; from: "settings" | "environment" }>; models: { strong: string; fast: string };
  google: { configured: boolean; connected: boolean; account: string; redirect_uri: string }; linkedin: { configured: boolean; connected: boolean; account: string; redirect_uri: string };
  mongodb: MongoState;
}
export interface MongoState {
  configured: boolean; state: "off" | "connecting" | "ok" | "blocked" | "error"; error: string; host: string; database: string;
  last_copy: string | null; waiting: number; meaning: { key: boolean; error: string; left: number };
}

// --- plugins and workflows ---
export type Value = string | number | boolean | null;
export interface FormInput { key: string; label: string; type: "text" | "long_text" | "url" | "number" | "checkbox" | "choice"; required: boolean; secret: boolean; help: string; default: Value; choices: string[] }
export interface Step { action: string; inputs: Record<string, Value>; ask_first: boolean; label?: string }
export interface WorkflowBase { name: string; trigger: string; min_match: number | null; title_words: string[]; steps: Step[] }
export interface Workflow extends WorkflowBase { id: number; enabled: boolean }
export interface Plugin {
  id: string; name: string; version: string; description: string; author: string; homepage: string; included: boolean; digest: string; folder: string;
  status: "off" | "changed" | "setup" | "connect" | "on"; missing: string[];
  needs_connection: boolean; connection: { ok: boolean; message: string; at: string } | null; connection_note: string; access: string[]; settings: (FormInput & { set: boolean; value: Value })[]; sources: string[];
  actions: { label: string; description: string; asks_first: boolean }[]; workflows: WorkflowBase[];
}
export interface Action { key: string; label: string; description: string; plugin: string; needs_job: boolean; asks_first: boolean; inputs: FormInput[] }
export interface PluginInfo {
  plugins: Plugin[]; broken: { folder: string; name: string; problem: string }[]; folder: string; guide: string;
  events: { key: string; label: string; about_job: boolean }[]; actions: Action[];
}
export interface RunStep extends Step { state: "waiting" | "asking" | "running" | "done" | "failed" | "declined"; message?: string; text?: string; log?: string }
export interface WorkflowRun {
  id: number; workflow_id: number | null; name: string; trigger: string; state: "queued" | "running" | "waiting" | "done" | "failed" | "declined"; error: string;
  steps: RunStep[]; job: { id: number; title: string; company: string } | null; created_at: string; finished_at: string | null;
}
