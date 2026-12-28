import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Circle, CircleCheck, Plus, ShieldCheck, Trash2, Upload } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { api, type Plugin, type PluginInfo, type Step, type Value, type Workflow, type WorkflowBase } from "../api";
import { Inputs, RunItem, defaults, usePlugins, useWorkflowRuns } from "../components/Workflows";
import { Button, Empty, ExtLink, Failed, Field, Head, Loading, Note, Panel, TagInput, Tabs, moment, useAction, useToast } from "../ui";

type Tab = "plugins" | "workflows" | "history";
const TABS: [Tab, string][] = [["plugins", "Plugins"], ["workflows", "Workflows"], ["history", "History"]];

export function Plugins() {
  const [params, setParams] = useSearchParams();
  const tab = TABS.find(([k]) => k === params.get("tab"))?.[0] ?? "plugins";
  const q = usePlugins();
  const [adding, setAdding] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const upload = useAction((f: File) => api<Plugin>("/plugins/upload", { file: f }), { done: "Plugin added. It is off until you turn it on." });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const info = q.data;
  return (
    <>
      <Head title="Plugins" actions={<>
        <Button icon={<Upload size={16} />} busy={upload.isPending} onClick={() => file.current?.click()}>Add from ZIP</Button>
        <Button icon={<Plus size={16} />} aria-expanded={adding} onClick={() => setAdding(!adding)}>New plugin</Button>
        <input ref={file} type="file" accept=".zip" hidden aria-label="Plugin ZIP" onChange={(e) => { const f = e.target.files?.[0]; if (f) upload.mutate(f); e.target.value = ""; }} />
      </>}>
        Add job sources, connect other services, and chain actions into workflows. A plugin can use only what its access list says.
      </Head>
      {adding && <NewPlugin info={info} close={() => setAdding(false)} />}
      <Panel flush>
        <Tabs tabs={TABS} value={tab} onChange={(k) => setParams(k === "plugins" ? {} : { tab: k }, { replace: true })} />
        {tab === "plugins" && <>
          {info.broken.map((b) => <div className="item" key={b.folder}><div className="row between"><strong>{b.name}</strong><span className="tag bad"><AlertTriangle size={14} />Cannot be loaded</span></div><p>{b.problem}</p><p className="small muted">{b.folder}</p></div>)}
          {info.plugins.map((p) => <PluginItem key={p.id} p={p} />)}
        </>}
        {tab === "workflows" && <Workflows info={info} />}
        {tab === "history" && <History />}
      </Panel>
    </>
  );
}

function NewPlugin({ info, close }: { info: PluginInfo; close: () => void }) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState("action");
  const make = useAction(() => api<Plugin>("/plugins/create", { body: { name, kind } }));
  return (
    <Panel title="New plugin">
      {make.data ? (
        <>
          <Note tone="good"><strong>{make.data.name} is ready to edit.</strong> Change plugin.json and plugin.py in the folder below, then turn the plugin on. A plugin that uses a service is turned on only once it has signed in to it.</Note>
          <div><code>{make.data.folder}</code></div>
          <p className="small muted">The developer guide is in <code>{info.guide}</code></p>
          <div><Button onClick={close}>Close</Button></div>
        </>
      ) : (
        <>
          <p className="muted">This writes a small working plugin for you to build on. Plugins are written in Python.</p>
          <div className="two">
            <Field label="Name"><input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></Field>
            <Field label="What it adds"><select value={kind} onChange={(e) => setKind(e.target.value)}><option value="action">An action for a job</option><option value="source">A job source</option></select></Field>
          </div>
          <div className="row"><Button className="primary" disabled={name.trim().length < 2} busy={make.isPending} onClick={() => make.mutate()}>Create plugin</Button><Button onClick={close}>Cancel</Button></div>
        </>
      )}
    </Panel>
  );
}

const STATUS: Record<Plugin["status"], [string, string, ReactNode]> = {
  on: ["On", "on", <CircleCheck size={14} />], off: ["Off", "", <Circle size={14} />], setup: ["Needs settings", "warn", <AlertTriangle size={14} />],
  changed: ["Changed, needs a new look", "warn", <AlertTriangle size={14} />], connect: ["Not connected", "bad", <AlertTriangle size={14} />],
};

const initial = (p: Plugin): Record<string, Value> => Object.fromEntries(p.settings.filter((s) => !s.secret).map((s) => [s.key, s.value ?? s.default]));

function PluginItem({ p }: { p: Plugin }) {
  const toast = useToast();
  const [view, setView] = useState<"" | "access" | "settings" | "remove">("");
  const [values, setValues] = useState(() => initial(p));
  const show = (v: typeof view) => setView(view === v ? "" : v);
  const said = (r: Plugin) => { if (r.status === "on") { toast(r.needs_connection ? `${r.name} is connected and on.` : `${r.name} is on.`); setView(""); } };
  const enable = useAction(() => api<Plugin>(`/plugins/${p.id}/enable`, { body: { digest: p.digest, settings: values } }), { onSuccess: said });
  const retry = useAction(() => api<Plugin>(`/plugins/${p.id}/connect`, { method: "POST" }), { onSuccess: said });
  const disable = useAction(() => api(`/plugins/${p.id}/disable`, { method: "POST" }), { done: `${p.name} is off.` });
  const remove = useAction(() => api(`/plugins/${p.id}`, { method: "DELETE" }), { done: `${p.name} was removed.` });
  const [label, tone, icon] = p.status === "on" && p.needs_connection ? ["Connected", "on", <CircleCheck size={14} />] : STATUS[p.status];
  const on = p.status === "on" || p.status === "setup" || p.status === "connect";
  const adds = [...p.sources.map((s) => `Job source: ${s}`), ...p.actions.map((a) => `Action: ${a.label}`)];
  const failed = p.connection && !p.connection.ok ? p.connection : null;
  return (
    <div className="item">
      <div className="row between">
        <div><strong>{p.name}</strong> <span className="small muted">{p.version}{p.included ? ", comes with the app" : p.author && `, by ${p.author}`}</span></div>
        <span className={`tag ${tone}`}>{icon}{label}</span>
      </div>
      <p className="prose">{p.description} {p.homepage && <ExtLink href={p.homepage}>Website</ExtLink>}</p>
      <p className="small muted">{adds.join(". ")}</p>
      {p.status === "on" && p.connection?.ok && p.connection.message && <p className="small"><CircleCheck size={14} className="ok inline" /> {p.connection.message} <span className="muted">Checked {moment(p.connection.at)}.</span></p>}
      {failed && <Note tone="bad"><strong>{p.status === "connect" ? "Not running: the connection failed." : "Could not connect, so it is still off."}</strong> {failed.message}</Note>}
      {p.status === "connect" && !failed && <Note tone="warn"><strong>Not running yet.</strong> Connect it to check that it can reach what it uses.</Note>}
      <div className="row">
        {p.status === "connect" && <Button className="small primary" busy={retry.isPending} onClick={() => retry.mutate()}>{failed ? "Try again" : "Connect"}</Button>}
        {on ? <Button className="small" busy={disable.isPending} onClick={() => disable.mutate()}>Turn off</Button> : <Button className="small primary" aria-expanded={view === "access"} onClick={() => show("access")}>Turn on</Button>}
        {p.status === "on" && p.needs_connection && <Button className="small" busy={retry.isPending} onClick={() => retry.mutate()}>Test connection</Button>}
        {on && <Button className="small" aria-expanded={view === "access"} onClick={() => show("access")}>What it can use</Button>}
        {on && p.settings.length > 0 && <Button className="small" aria-expanded={view === "settings"} onClick={() => show("settings")}>Settings</Button>}
        {!p.included && <Button className="small danger" icon={<Trash2 size={14} />} onClick={() => show("remove")}>Remove</Button>}
      </div>
      {view === "access" && (
        <div className="step">
          <strong>{p.name} {on ? "can use" : "asks for"}</strong>
          <ul>{p.access.map((a) => <li key={a}>{a}</li>)}</ul>
          {!p.included && <Note tone="warn">Turn this on only if you trust its author or have read its code. The limits on plugins stop mistakes and ordinary overreach, but not code written to break out.</Note>}
          {!on && <>
            {p.settings.length > 0 && <Inputs fields={p.settings} values={values} onChange={setValues} saved={(k) => p.settings.some((s) => s.key === k && s.set)} />}
            {p.needs_connection && <p className="small muted">{p.connection_note || "It is turned on only once it connects."}</p>}
            <div className="row"><Button className="small primary" icon={<ShieldCheck size={14} />} busy={enable.isPending} onClick={() => enable.mutate()}>{p.needs_connection ? "Allow, connect and turn on" : "Allow and turn on"}</Button><Button className="small" onClick={() => setView("")}>Cancel</Button></div>
          </>}
        </div>
      )}
      {view === "settings" && <PluginSettings p={p} done={() => setView("")} />}
      {view === "remove" && <div className="step"><p>Remove {p.name}, its settings and the files it saved? Workflows that use it will stop working.</p><div className="row"><Button className="small danger" busy={remove.isPending} onClick={() => remove.mutate()}>Remove</Button><Button className="small" onClick={() => setView("")}>Keep it</Button></div></div>}
    </div>
  );
}

function PluginSettings({ p, done }: { p: Plugin; done: () => void }) {
  const toast = useToast();
  const [values, setValues] = useState(() => initial(p));
  const save = useAction(() => api<Plugin>(`/plugins/${p.id}/settings`, { method: "PUT", body: { values } }), {
    onSuccess: (r) => { toast(r.status === "connect" ? "Settings saved, but the connection failed." : r.status === "on" && r.needs_connection ? "Settings saved and connected." : "Settings saved.", r.status === "connect" ? "bad" : undefined); done(); },
  });
  return (
    <div className="step">
      <Inputs fields={p.settings} values={values} onChange={setValues} saved={(k) => p.settings.some((s) => s.key === k && s.set)} />
      {p.needs_connection && <p className="small muted">Saving connects again with the new settings.</p>}
      <div className="row"><Button className="small primary" busy={save.isPending} onClick={() => save.mutate()}>Save settings</Button><Button className="small" onClick={done}>Cancel</Button></div>
    </div>
  );
}

// --- workflows ---
const BLANK: WorkflowBase = { name: "", trigger: "job.shortlisted", min_match: null, title_words: [], steps: [] };

function Workflows({ info }: { info: PluginInfo }) {
  const q = useQuery({ queryKey: ["workflows"], queryFn: () => api<Workflow[]>("/workflows") });
  const [edit, setEdit] = useState<Partial<Workflow> & WorkflowBase | null>(null);
  const toggle = useAction((w: Workflow) => api(`/workflows/${w.id}`, { method: "PUT", body: { ...w, enabled: !w.enabled } }));
  const remove = useAction((id: number) => api(`/workflows/${id}`, { method: "DELETE" }), { done: "Workflow deleted." });
  const [asked, setAsked] = useState<number | null>(null);
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const when = (t: string) => (t === "manual" ? "Only when I start it from a job" : `When ${info.events.find((e) => e.key === t)?.label ?? t}`);
  const label = (key: string) => info.actions.find((a) => a.key === key)?.label;
  const missing = (w: WorkflowBase) => w.steps.filter((s) => !label(s.action));
  const ideas = info.plugins.filter((p) => p.status === "on").flatMap((p) => p.workflows).filter((w) => !q.data.some((x) => x.name === w.name));
  if (edit) return <Editor key={edit.id ?? "new"} start={edit} info={info} close={() => setEdit(null)} />;
  return (
    <>
      <div className="item"><div className="row between"><p className="muted prose">A workflow runs actions in order when something happens. It runs once for each job, and it never sends an email or applies for you.</p><Button className="primary" icon={<Plus size={16} />} onClick={() => setEdit(BLANK)}>New workflow</Button></div></div>
      {q.data.map((w) => (
        <div className="item" key={w.id}>
          <div className="row between">
            <div><strong>{w.name}</strong><div className="small muted">{when(w.trigger)}{w.min_match ? `, with a match of ${w.min_match}% or more` : ""}{w.title_words.length > 0 && `, with ${w.title_words.join(" or ")} in the title`}</div></div>
            <label className="check"><input type="checkbox" checked={w.enabled} disabled={toggle.isPending} onChange={() => toggle.mutate(w)} /><span>{w.enabled ? "On" : "Off"}</span></label>
          </div>
          <p>{w.steps.map((s) => `${s.label}${s.ask_first ? " (asks you first)" : ""}`).join(", then ")}</p>
          {missing(w).length > 0 && <Note tone="warn">This cannot finish, because the plugin for “{missing(w)[0].label}” is off or removed.</Note>}
          {asked === w.id
            ? <div className="row"><span>Delete this workflow?</span><Button className="small danger" busy={remove.isPending} onClick={() => remove.mutate(w.id)}>Delete</Button><Button className="small" onClick={() => setAsked(null)}>Keep it</Button></div>
            : <div className="row"><Button className="small" onClick={() => setEdit(w)}>Edit</Button><Button className="small danger" onClick={() => setAsked(w.id)}>Delete</Button></div>}
        </div>
      ))}
      {!q.data.length && <Empty title="No workflows yet">Make one, or start from an idea below once a plugin is on.</Empty>}
      {ideas.map((w) => <div className="item" key={w.name}><div className="row between"><div><strong>{w.name}</strong> <span className="small muted">Idea</span><div className="small muted">{when(w.trigger)}{w.min_match ? `, with a match of ${w.min_match}% or more` : ""}: {w.steps.map((s) => label(s.action)).join(", then ")}</div></div><Button className="small" onClick={() => setEdit(w)}>Use this</Button></div></div>)}
    </>
  );
}

function Editor({ start, info, close }: { start: Partial<Workflow> & WorkflowBase; info: PluginInfo; close: () => void }) {
  const [w, setW] = useState({ ...start, enabled: start.enabled ?? true });
  const event = info.events.find((e) => e.key === w.trigger);
  const usable = info.actions.filter((a) => !event || event.about_job || !a.needs_job);
  const save = useAction(() => api(start.id ? `/workflows/${start.id}` : "/workflows", { method: start.id ? "PUT" : "POST", body: w }), { done: "Workflow saved.", onSuccess: close });
  const change = (i: number, s: Partial<Step>) => setW({ ...w, steps: w.steps.map((x, k) => (k === i ? { ...x, ...s } : x)) });
  const pick = (i: number, key: string) => change(i, { action: key, inputs: defaults(info.actions.find((a) => a.key === key)?.inputs ?? []), ask_first: false });
  return (
    <div className="pad stack">
      <h2>{start.id ? "Edit workflow" : "New workflow"}</h2>
      <div className="two">
        <Field label="Name"><input value={w.name} maxLength={120} onChange={(e) => setW({ ...w, name: e.target.value })} /></Field>
        <Field label="When"><select value={w.trigger} onChange={(e) => setW({ ...w, trigger: e.target.value })}>{info.events.map((e) => <option key={e.key} value={e.key}>{e.label[0].toUpperCase() + e.label.slice(1)}</option>)}<option value="manual">Only when I start it from a job</option></select></Field>
      </div>
      {event?.about_job && (
        <div className="two">
          {w.trigger !== "job.found" && <Field label="Lowest match (optional)" hint="Percent. Leave empty for every job."><input type="number" min={0} max={100} value={w.min_match ?? ""} onChange={(e) => setW({ ...w, min_match: e.target.value === "" ? null : Number(e.target.value) })} /></Field>}
          <TagInput label="Words in the job title (optional)" hint="One of these is enough." max={10} value={w.title_words} onChange={(v) => setW({ ...w, title_words: v })} />
        </div>
      )}
      <h3>Steps</h3>
      {w.steps.map((s, i) => {
        const a = info.actions.find((x) => x.key === s.action);
        return (
          <div className="step" key={i}>
            <Field label={`Step ${i + 1}`} hint={a?.description}>
              <select value={s.action} onChange={(e) => pick(i, e.target.value)}>
                {!a && <option value={s.action}>{s.label ?? s.action} (not available)</option>}
                {usable.map((x) => <option key={x.key} value={x.key}>{x.label}{x.plugin && `, ${x.plugin}`}</option>)}
              </select>
            </Field>
            {a && <Inputs fields={a.inputs} values={s.inputs} onChange={(v) => change(i, { inputs: v })} />}
            <div className="row between">
              <label className="check"><input type="checkbox" checked={s.ask_first || !!a?.asks_first} disabled={a?.asks_first} onChange={(e) => change(i, { ask_first: e.target.checked })} /><span>Ask me before this step{a?.asks_first && <span className="muted small"> (always, because it can contact people)</span>}</span></label>
              <Button className="small" icon={<Trash2 size={14} />} onClick={() => setW({ ...w, steps: w.steps.filter((_, k) => k !== i) })}>Remove step</Button>
            </div>
          </div>
        );
      })}
      <div><Button icon={<Plus size={15} />} disabled={!usable.length || w.steps.length >= 10} onClick={() => setW({ ...w, steps: [...w.steps, { action: usable[0].key, inputs: defaults(usable[0].inputs), ask_first: false }] })}>Add a step</Button></div>
      {!usable.length && <Note>No action that is available now can follow this event. Turn on a plugin that has one, or choose another event.</Note>}
      <div className="row"><Button className="primary" busy={save.isPending} disabled={w.name.trim().length < 2 || !w.steps.length} onClick={() => save.mutate()}>Save workflow</Button><Button onClick={close}>Cancel</Button></div>
    </div>
  );
}

function History() {
  const q = useWorkflowRuns();
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  return q.data.length ? <>{q.data.map((r) => <RunItem key={r.id} run={r} />)}</> : <Empty title="Nothing has run yet">Actions and workflows are listed here with their results.</Empty>;
}
