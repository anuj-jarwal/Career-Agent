import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Integrations, type Prefs, type PrefsInfo } from "../api";
import { Button, Failed, Field, Head, Loading, Panel, TagInput, useAction } from "../ui";

const MODES: [string, string][] = [["remote", "Remote"], ["hybrid", "Hybrid"], ["onsite", "On-site"]];
const CURRENCIES = ["INR", "USD", "EUR", "GBP", "AUD", "CAD", "SGD", "AED"];

export function Preferences() {
  const q = useQuery({ queryKey: ["preferences"], queryFn: () => api<PrefsInfo>("/preferences") });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  return <Form info={q.data} />;
}

function Form({ info }: { info: PrefsInfo }) {
  const [p, setP] = useState(info.preferences);
  const [dirty, setDirty] = useState(false);
  useEffect(() => { if (!dirty) setP(info.preferences); }, [info.preferences]);
  const set = (patch: Partial<Prefs>) => { setP({ ...p, ...patch }); setDirty(true); };
  const keys = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integrations>("/integrations") });
  const save = useAction(() => api("/preferences", { method: "PUT", body: p }), { done: "Preferences saved.", onSuccess: () => setDirty(false) });
  const number = (v: string, low: number, high: number) => Math.min(high, Math.max(low, Number(v) || low));
  const toggle = (list: string[], x: string) => (list.includes(x) ? list.filter((y) => y !== x) : [...list, x]);
  return (
    <form className="stack profile-form" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Head title="Preferences">What to look for and how picky to be.</Head>
      <Panel title="Roles and places">
        <TagInput label="Job titles" max={8} value={p.titles} onChange={(titles) => set({ titles })} suggestions={info.suggested_titles} placeholder="Type a title and press Enter" hint="Similar titles are found too. Up to 8." />
        <div className="two">
          <TagInput label="Cities or regions" max={12} value={p.locations} onChange={(locations) => set({ locations })} placeholder="Pune" />
          <Field label="Country you live in" hint="Used to skip remote jobs that do not hire there"><input value={p.country} onChange={(e) => set({ country: e.target.value })} placeholder="India" /></Field>
        </div>
        <fieldset><legend>Ways of working</legend><div className="row wide">{MODES.map(([k, label]) => <label className="check" key={k}><input type="checkbox" checked={p.work_modes.includes(k)} onChange={() => set({ work_modes: toggle(p.work_modes, k) })} />{label}</label>)}</div></fieldset>
        <label className="check"><input type="checkbox" checked={p.open_to_relocate} onChange={(e) => set({ open_to_relocate: e.target.checked })} />I would move for the right job</label>
        <div className="two">
          <Field label="Lowest yearly salary" hint="Jobs that state less are skipped. Jobs with no salary stay in."><input type="number" min={0} step={1000} value={p.min_salary ?? ""} placeholder="No minimum" onChange={(e) => set({ min_salary: e.target.value ? Number(e.target.value) : null })} /></Field>
          <Field label="Currency"><select value={p.salary_currency} onChange={(e) => set({ salary_currency: e.target.value })}>{[...new Set([...CURRENCIES, p.salary_currency])].map((c) => <option key={c}>{c}</option>)}</select></Field>
        </div>
        <TagInput label="Skip titles containing" value={p.exclude_titles} onChange={(exclude_titles) => set({ exclude_titles })} placeholder="Intern" />
        <TagInput label="Skip companies" value={p.exclude_companies} onChange={(exclude_companies) => set({ exclude_companies })} placeholder="Your current employer" />
      </Panel>
      <Panel title="How the agent works">
        <div className="two">
          <Field label={`Shortlist jobs that match at least ${p.min_match}%`}><input type="range" min={30} max={95} step={5} value={p.min_match} onChange={(e) => set({ min_match: Number(e.target.value) })} /></Field>
          <Field label="Jobs to prepare per search" hint="Each one gets its own resume, letter and research"><input type="number" min={1} max={25} value={p.shortlist_per_run} onChange={(e) => set({ shortlist_per_run: number(e.target.value, 1, 25) })} /></Field>
          <Field label="Jobs to compare in detail per search" hint="The most promising ones come first"><input type="number" min={5} max={150} value={p.score_per_run} onChange={(e) => set({ score_per_run: number(e.target.value, 5, 150) })} /></Field>
          <Field label="Suggest a follow-up after, in days"><input type="number" min={2} max={60} value={p.follow_up_days} onChange={(e) => set({ follow_up_days: number(e.target.value, 2, 60) })} /></Field>
        </div>
        <label className="check"><input type="checkbox" checked={p.schedule_enabled} onChange={(e) => set({ schedule_enabled: e.target.checked })} /><span>Search again automatically</span></label>
        {p.schedule_enabled && (
          <Field label="Repeat every" hint="Runs while the app is open on this computer. It still waits for your approval before anything is sent.">
            <select value={p.schedule_hours} onChange={(e) => set({ schedule_hours: Number(e.target.value) })}>{[...new Set([6, 12, 24, 48, 168, p.schedule_hours])].sort((a, b) => a - b).map((h) => <option key={h} value={h}>{h === 24 ? "Day" : h === 168 ? "Week" : h % 24 ? `${h} hours` : `${h / 24} days`}</option>)}</select>
          </Field>
        )}
      </Panel>
      <Panel title="Where to search">
        <p className="muted small">Every search looks for jobs posted in the last 24 hours. The sources are free, except JSearch, which is kept for Naukri posts and is paid past a small free monthly allowance. LinkedIn jobs come from the Apify plugin (paid per run) or your job alert emails when Gmail is connected. You can also paste any job on the <Link to="/jobs">Jobs</Link> page.</p>
        <div className="two">
          {info.sources.map((s) => {
            const locked = s.needs.some((n) => !keys.data?.credentials[n]?.set);
            return (
              <label className="check" key={s.key}>
                <input type="checkbox" disabled={locked} checked={!locked && !p.disabled_sources.includes(s.key)} onChange={() => set({ disabled_sources: toggle(p.disabled_sources, s.key) })} />
                <span>{s.label}{s.note && <span className="muted small"><br />{s.note}</span>}{locked && <span className="small"><br /><Link to="/settings">{s.paid ? "Add its key in Settings" : "Add its free key in Settings"}</Link></span>}</span>
              </label>
            );
          })}
        </div>
        <Boards prefs={p} set={set} names={info.default_boards} />
      </Panel>
      <Panel title="Answers for application forms">
        <p className="muted small">Filled into your application answers exactly as you write them. The agent never guesses these.</p>
        <div className="two">
          <Field label="Notice period"><input value={p.notice_period} placeholder="30 days" onChange={(e) => set({ notice_period: e.target.value })} /></Field>
          <Field label="Expected salary"><input value={p.expected_salary} onChange={(e) => set({ expected_salary: e.target.value })} /></Field>
          <Field label="Current salary"><input value={p.current_salary} onChange={(e) => set({ current_salary: e.target.value })} /></Field>
          <Field label="Work authorisation"><input value={p.work_authorization} placeholder="Indian citizen, no visa needed for India" onChange={(e) => set({ work_authorization: e.target.value })} /></Field>
        </div>
      </Panel>
      <div className={`savebar ${dirty ? "stuck" : ""}`}>
        <Button type="submit" className="primary" busy={save.isPending} disabled={!dirty}>Save preferences</Button>
        {dirty && <><Button onClick={() => { setP(info.preferences); setDirty(false); }}>Undo changes</Button><span className="small muted">You have unsaved changes</span></>}
      </div>
    </form>
  );
}

function Boards({ prefs, set, names }: { prefs: Prefs; set: (p: Partial<Prefs>) => void; names: string[] }) {
  const [url, setUrl] = useState("");
  const find = useAction(() => api<{ ats: string; token: string; name: string; website: string }>("/boards/detect", { body: { url } }), {
    onSuccess: ({ ats, token, name, website }) => {
      if (!prefs.boards.some((b) => b.ats === ats && b.token === token)) set({ boards: [...prefs.boards, { ats, token, name, website }] });
      setUrl("");
    },
  });
  return (
    <div className="stack tight">
      <h3>Company career pages</h3>
      <label className="check"><input type="checkbox" checked={prefs.default_boards} onChange={(e) => set({ default_boards: e.target.checked })} /><span>Search the {names.length} companies included with the app</span></label>
      <details><summary className="small">Show the companies</summary><p className="small muted">{names.join(", ")}</p></details>
      {prefs.boards.length > 0 && <div className="chips">{prefs.boards.map((b) => <span className="chip" key={b.ats + b.token}>{b.name}<button type="button" aria-label={`Remove ${b.name}`} onClick={() => set({ boards: prefs.boards.filter((x) => x !== b) })}><X size={13} /></button></span>)}</div>}
      <div className="answer">
        <Field label="Add a company" hint="Paste the address of its careers page"><input value={url} placeholder="https://company.com/careers" onChange={(e) => setUrl(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (url.trim()) find.mutate(); } }} /></Field>
        <Button busy={find.isPending} disabled={!url.trim()} onClick={() => find.mutate()}>Add</Button>
      </div>
    </div>
  );
}
