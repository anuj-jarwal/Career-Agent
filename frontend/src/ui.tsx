import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Bookmark, Check, CircleCheck, CircleDot, CircleX, Copy, Hourglass, Info, LoaderCircle, MessagesSquare, Send, Star, Upload, X } from "lucide-react";
import { createContext, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { Status } from "./api";

// --- notifications ---
type Tone = "good" | "bad";
const ToastContext = createContext<(message: string, tone?: Tone) => void>(() => {});
export const useToast = () => useContext(ToastContext);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toast, setToast] = useState<{ message: string; tone: Tone; key: number } | null>(null);
  useEffect(() => {
    if (!toast || toast.tone === "bad") return; // errors stay until dismissed
    const timer = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(timer);
  }, [toast]);
  return (
    <ToastContext.Provider value={(message, tone = "good") => setToast({ message, tone, key: Date.now() })}>
      {children}
      <div aria-live="polite">
        {toast && (
          <div className={`toast note ${toast.tone}`} key={toast.key}>
            {toast.tone === "good" ? <CircleCheck size={17} /> : <AlertTriangle size={17} />}
            <div>{toast.message}</div>
            <button onClick={() => setToast(null)} aria-label="Dismiss"><X size={16} /></button>
          </div>
        )}
      </div>
    </ToastContext.Provider>
  );
}

/** A mutation that reports errors and refreshes what is on screen. `quiet` leaves errors to the caller. */
export function useAction<T = void, R = unknown>(run: (input: T) => Promise<R>, options: { done?: string; quiet?: boolean; onSuccess?: (result: R) => void } = {}) {
  const toast = useToast();
  const cache = useQueryClient();
  return useMutation<R, Error, T>({
    mutationFn: run,
    onSuccess: (result) => {
      if (options.done) toast(options.done);
      options.onSuccess?.(result);
    },
    onError: (error) => { if (!options.quiet) toast(error.message, "bad"); },
    onSettled: () => cache.invalidateQueries(),
  });
}

// --- small pieces ---
export function Button({ busy, children, className = "", icon, ...rest }: { busy?: boolean; icon?: ReactNode } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" {...rest} className={`btn ${className}`} disabled={rest.disabled || busy}>
      {busy ? <LoaderCircle size={16} className="spin" /> : icon}
      {children}
    </button>
  );
}

const STATUS: Record<Status, [string, ReactNode]> = {
  new: ["Discovered", <CircleDot size={14} />], saved: ["Saved", <Bookmark size={14} />], shortlisted: ["Shortlisted", <Star size={14} />],
  pending: ["Pending approval", <Hourglass size={14} />], applied: ["Applied", <Send size={14} />], interview: ["Interview", <MessagesSquare size={14} />],
  rejected: ["Rejected", <CircleX size={14} />], dismissed: ["Not interested", <X size={14} />],
};
export const STATUSES = Object.keys(STATUS) as Status[];
export const statusLabel = (s: Status) => STATUS[s][0];
export const StatusTag = ({ status }: { status: Status }) => <span className={`status s-${status}`}>{STATUS[status][1]}{STATUS[status][0]}</span>;

export const Score = ({ value }: { value: number | null }) =>
  value === null ? <span className="muted small">Not scored</span> : (
    <span className="score"><b>{value}%</b><span className="bar" aria-hidden><i style={{ width: `${value}%` }} /></span></span>
  );

const NOTE_ICON = { info: <Info size={17} />, warn: <AlertTriangle size={17} />, bad: <CircleX size={17} />, good: <CircleCheck size={17} /> };
export const Note = ({ tone = "info", children }: { tone?: keyof typeof NOTE_ICON; children: ReactNode }) => <div className={`note ${tone}`}>{NOTE_ICON[tone]}<div>{children}</div></div>;

export const Empty = ({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) => (
  <div className="empty"><strong>{title}</strong>{children && <p>{children}</p>}{action}</div>
);
export const Loading = () => <div className="empty"><LoaderCircle className="spin" aria-label="Loading" /></div>;

export function Failed({ error, retry }: { error: Error; retry: () => void }) {
  return <Empty title="This could not be loaded" action={<Button onClick={retry}>Try again</Button>}>{error.message}</Empty>;
}

export function Head({ title, children, actions }: { title: string; children?: ReactNode; actions?: ReactNode }) {
  return <div className="head"><div><h1>{title}</h1>{children && <p className="muted">{children}</p>}</div>{actions && <div className="row">{actions}</div>}</div>;
}

export function Panel({ title, actions, children, flush }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; flush?: boolean }) {
  return <section className="panel">{title && <header><h2>{title}</h2>{actions && <div className="row">{actions}</div>}</header>}{flush ? children : <div className="pad stack">{children}</div>}</section>;
}

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>;
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const toast = useToast();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setDone(true);
      setTimeout(() => setDone(false), 1800);
    } catch {
      toast("The browser blocked copying. Select the text and copy it by hand.", "bad");
    }
  };
  return <Button className="small" onClick={copy} icon={done ? <Check size={15} /> : <Copy size={15} />}>{done ? "Copied" : label}</Button>;
}

/** Add and remove short text items. Enter or comma adds; so does leaving the field. */
export function TagInput({ label, value, onChange, placeholder, hint, suggestions = [], max = 100 }: { label: string; value: string[]; onChange: (v: string[]) => void; placeholder?: string; hint?: ReactNode; suggestions?: string[]; max?: number }) {
  const [text, setText] = useState("");
  const id = useId();
  const add = (raw: string) => {
    const next = raw.split(",").map((x) => x.trim()).filter((x) => x && !value.some((v) => v.toLowerCase() === x.toLowerCase()));
    if (next.length) onChange([...value, ...next].slice(0, max));
    setText("");
  };
  const offers = suggestions.filter((s) => !value.some((v) => v.toLowerCase() === s.toLowerCase()));
  return (
    <div className="field">
      <label htmlFor={id} className="label">{label}</label>
      {value.length > 0 && (
        <div className="chips">
          {value.map((v) => <span className="chip" key={v}>{v}<button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter((x) => x !== v))}><X size={13} /></button></span>)}
        </div>
      )}
      {value.length < max && (
        <input id={id} value={text} placeholder={placeholder} onChange={(e) => (e.target.value.endsWith(",") ? add(e.target.value) : setText(e.target.value))}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(text); } }} onBlur={() => text.trim() && add(text)} />
      )}
      {offers.length > 0 && value.length < max && <div className="chips">{offers.map((s) => <button type="button" className="chip" key={s} onClick={() => add(s)}>+ {s}</button>)}</div>}
      {hint && <small>{hint}</small>}
    </div>
  );
}

export function DropFile({ accept, busy, onFile, children }: { accept: string; busy?: boolean; onFile: (f: File) => void; children: ReactNode }) {
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className={`drop ${over ? "over" : ""}`} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f && !busy) onFile(f); }}>
      {children}
      <input ref={input} type="file" accept={accept} hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ""; }} />
      <Button busy={busy} icon={<Upload size={16} />} onClick={() => input.current?.click()}>Choose file</Button>
    </div>
  );
}

export function Tabs<K extends string>({ tabs, value, onChange }: { tabs: [K, string][]; value: K; onChange: (k: K) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map(([k, label]) => <button key={k} role="tab" aria-selected={k === value} onClick={() => onChange(k)}>{label}</button>)}
    </div>
  );
}

// --- formatting ---
export const day = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "");
export const moment = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
export const clock = (iso: string) => new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
/** How long ago. A source that gives only a date (midnight) is never shown as a number of hours. */
export function ago(iso: string | null) {
  if (!iso) return "";
  const hours = Math.floor((Date.now() - new Date(iso).getTime()) / 3600000);
  if (hours < 24 && !/T00:00:00/.test(iso)) return hours < 1 ? "Just now" : hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  const days = Math.floor(hours / 24);
  return days <= 0 ? "Today" : days === 1 ? "Yesterday" : days < 45 ? `${days} days ago` : day(iso);
}
/** An address as people read it: no scheme or tracking, shortened when long. */
export function bareUrl(u: string, max = 60) {
  const text = u.replace(/^https?:\/\/(www\.)?/, "").replace(/[?#].*$/, "").replace(/\/$/, "");
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
/** Only web links are ever made clickable. */
export const safeUrl = (u: string) => (/^https?:\/\//i.test(u) ? u : undefined);
export const ExtLink = ({ href, children }: { href: string; children?: ReactNode }) => (safeUrl(href) ? <a href={href} target="_blank" rel="noopener noreferrer">{children ?? bareUrl(href)}</a> : <>{children ?? href}</>);
