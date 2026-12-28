import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Plus, Search, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, type Dashboard, type Integrations, type JobList, type JobRow } from "../api";
import { JobTable } from "../components/JobTable";
import { StartButton } from "../components/RunPanel";
import { Button, Empty, Failed, Field, Head, Loading, Note, Panel, STATUSES, moment, statusLabel, useAction } from "../ui";

/** Views of jobs the user acted on show them whatever their age. Every other view shows the last 24 hours only. */
const ACTED_VIEWS = ["shortlisted", "documents", "applied", "saved", "pending", "interview", "rejected"];

export function Jobs() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") ?? "open";
  const choose = (key: "view", value: string, usual: string) => {
    const next = new URLSearchParams(params);
    next.delete("posted"); // from links made before every list covered 24 hours
    if (value === usual) next.delete(key); else next.set(key, value);
    setParams(next);
  };
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState("");
  const [adding, setAdding] = useState(false);
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api<JobList>("/jobs") });
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard") });
  const min = dash.data?.min_match ?? 65;
  // Search by meaning: `asked` is what was last asked for, and empty when the box only filters by words.
  const [asked, setAsked] = useState("");
  const links = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integrations>("/integrations"), staleTime: 60_000 });
  const mongo = links.data?.mongodb;
  const canAsk = !!mongo && mongo.state === "ok" && mongo.meaning.key && query.trim().length >= 3;
  const found = useQuery({ queryKey: ["meaning", asked], queryFn: () => api<{ ids: number[] }>(`/jobs/meaning?${new URLSearchParams({ q: asked })}`), enabled: !!asked, retry: false, staleTime: 60_000 });

  const rows = useMemo(() => {
    const words = asked ? [] : query.toLowerCase().split(/\s+/).filter(Boolean);
    const inView = (j: JobRow) => {
      if (!j.recent && !ACTED_VIEWS.includes(view)) return false;
      switch (view) {
        case "open": return j.status !== "dismissed" && j.status !== "rejected";
        case "all": return true;
        case "matching": return (j.match_score ?? 0) >= min;
        case "shortlisted": return ["shortlisted", "pending", "applied", "interview"].includes(j.status);
        case "documents": return j.resume_id !== null || j.cover_letter_id !== null;
        case "incomplete": return j.needs_description && ["new", "saved", "shortlisted"].includes(j.status);
        case "applied": return ["applied", "interview"].includes(j.status);
        default: return j.status === view;
      }
    };
    const all = jobs.data?.jobs ?? [];
    const byId = new Map(all.map((j) => [j.id, j]));
    const from = asked ? (found.data?.ids ?? []).flatMap((id) => byId.get(id) ?? []) : all;
    return from.filter((j) => inView(j) && (!mode || j.work_mode === mode) && words.every((w) => `${j.company} ${j.title} ${j.location}`.toLowerCase().includes(w)));
  }, [jobs.data, view, query, mode, min, asked, found.data]);

  return (
    <>
      <Head title="Jobs" actions={<><Button icon={<Plus size={16} />} onClick={() => setAdding(!adding)} aria-expanded={adding}>Add a job</Button><StartButton /></>}>
        Openings posted in the last 24 hours, once each, with the employer's own listing first where there is one. Jobs you saved, shortlisted or applied to stay in their own views, whatever their age.
      </Head>
      {adding && <AddJob onDone={() => setAdding(false)} />}
      <Portals />
      <Panel flush>
        <div className="pad row" style={{ borderBottom: "1px solid var(--line)" }}>
          <div style={{ position: "relative", flex: "1 1 220px" }}>
            <Search size={16} style={{ position: "absolute", left: 11, top: 11, color: "var(--ink-2)" }} />
            <input aria-label="Search jobs" placeholder="Company, title or place" value={query} onChange={(e) => { setQuery(e.target.value); setAsked(""); }} onKeyDown={(e) => { if (e.key === "Enter" && canAsk) setAsked(query.trim()); }} style={{ paddingLeft: 34 }} />
          </div>
          {canAsk && !asked && <Button icon={<Sparkles size={15} />} onClick={() => setAsked(query.trim())}>Search by meaning</Button>}
          <span className="small muted nowrap">{ACTED_VIEWS.includes(view) ? "Any posting date" : "Posted in the last 24 hours"}</span>
          <select aria-label="Show" value={view} onChange={(e) => choose("view", e.target.value, "open")} style={{ width: "auto" }}>
            <option value="open">Open jobs</option><option value="matching">{min}% match or higher</option><option value="documents">With documents</option><option value="incomplete">Need a description</option>
            {STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}<option value="all">Everything</option>
          </select>
          <select aria-label="Work style" value={mode} onChange={(e) => setMode(e.target.value)} style={{ width: "auto" }}>
            <option value="">Any work style</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="onsite">On-site</option>
          </select>
          <span className="muted small num">{rows.length} {rows.length === 1 ? "job" : "jobs"}</span>
        </div>
        {asked && <div className="pad row between" style={{ borderBottom: "1px solid var(--line)" }}><span className="small">Closest in meaning to “{asked}” first</span><Button className="small" onClick={() => { setAsked(""); setQuery(""); }}>Clear</Button></div>}
        {jobs.isPending || (asked && found.isPending) ? <Loading /> : jobs.error ? <Failed error={jobs.error} retry={() => jobs.refetch()} /> : asked && found.error ? <Failed error={found.error} retry={() => found.refetch()} /> : rows.length ? <JobTable key={view + query + mode + asked} jobs={rows} ranked={!!asked} /> : (
          <NoJobs data={jobs.data} acted={ACTED_VIEWS.includes(view)} />
        )}
        {jobs.data?.last_search && rows.length > 0 && <p className="pad small muted" style={{ borderTop: "1px solid var(--line)" }}>{lastSearch(jobs.data.last_search)}</p>}
      </Panel>
    </>
  );
}

const lastSearch = (s: NonNullable<JobList["last_search"]>) => `Last search: ${moment(s.at)}. Posting dates come from each source.`;

/** Says why the list is empty. */
function NoJobs({ data, acted }: { data: JobList; acted: boolean }) {
  if (acted || data.recent) return <Empty title="No jobs match these filters">Change the filters above to see more.</Empty>;
  if (!data.last_search) return <Empty title="No jobs yet">Press “Find jobs now” to start the first search.</Empty>;
  return <Empty title="No jobs posted in the last 24 hours">{lastSearch(data.last_search)} Search again to look for newer ones.</Empty>;
}

function Portals() {
  const { data } = useQuery({ queryKey: ["portals"], queryFn: () => api<{ name: string; url: string }[]>("/portals") });
  if (!data?.length) return null;
  return (
    <div className="row">
      <span className="small muted">Search with your preferences on</span>
      {data.map((p) => <a key={p.name} className="btn small" href={p.url} target="_blank" rel="noopener noreferrer">{p.name}<ExternalLink size={13} /></a>)}
    </div>
  );
}

function AddJob({ onDone }: { onDone: () => void }) {
  const [f, setF] = useState({ url: "", company: "", title: "", location: "", description: "" });
  const [paste, setPaste] = useState(false);
  const open = useNavigate();
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const add = useAction(() => api<{ id: number; new: boolean }>("/jobs/import", { body: f }), { onSuccess: (r) => { onDone(); open(`/jobs/${r.id}`); }, quiet: true });
  return (
    <Panel title="Add a job">
      <Field label="Link to the job" hint="Works for company career pages. LinkedIn, Indeed, Naukri and similar sites do not allow apps to read their pages, so paste the description for those.">
        <input type="url" inputMode="url" placeholder="https://" value={f.url} onChange={set("url")} />
      </Field>
      {add.error && !paste && <Note tone="warn">{add.error.message}</Note>}
      {paste || add.error ? (
        <>
          <div className="two">
            <Field label="Company"><input value={f.company} onChange={set("company")} /></Field>
            <Field label="Job title"><input value={f.title} onChange={set("title")} /></Field>
            <Field label="Location"><input value={f.location} onChange={set("location")} /></Field>
          </div>
          <Field label="Job description"><textarea rows={9} value={f.description} onChange={set("description")} /></Field>
        </>
      ) : <div><Button className="quiet small" onClick={() => setPaste(true)}>Paste the description instead</Button></div>}
      <div className="row"><Button className="primary" busy={add.isPending} disabled={!f.url && !f.description} onClick={() => add.mutate()}>Add job</Button><Button onClick={onDone}>Cancel</Button></div>
    </Panel>
  );
}
