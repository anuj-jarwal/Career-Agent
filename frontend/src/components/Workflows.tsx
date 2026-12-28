import { useQuery } from "@tanstack/react-query";
import { Circle, CircleCheck, CircleX, Hourglass, LoaderCircle, Play } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, type Action, type FormInput, type JobFull, type PluginInfo, type Value, type Workflow, type WorkflowRun } from "../api";
import { Button, CopyButton, Empty, Failed, Field, Loading, moment, useAction } from "../ui";

export const usePlugins = () => useQuery({ queryKey: ["plugins"], queryFn: () => api<PluginInfo>("/plugins") });

type Values = Record<string, Value>;
export const defaults = (fields: FormInput[]): Values => Object.fromEntries(fields.filter((f) => f.default !== null).map((f) => [f.key, f.default]));

/** A form drawn from a plugin's own description of its fields. */
export function Inputs({ fields, values, onChange, saved }: { fields: FormInput[]; values: Values; onChange: (v: Values) => void; saved?: (key: string) => boolean }) {
  const set = (key: string, value: Value) => onChange({ ...values, [key]: value });
  return (
    <>
      {fields.map((f) => {
        const text = String(values[f.key] ?? "");
        const label = `${f.label}${f.required ? "" : " (optional)"}`;
        if (f.type === "checkbox")
          return <label className="check" key={f.key}><input type="checkbox" checked={values[f.key] === true} onChange={(e) => set(f.key, e.target.checked)} /><span>{f.label}{f.help && <span className="muted small"><br />{f.help}</span>}</span></label>;
        const hidden = f.secret && saved?.(f.key);
        return (
          <Field key={f.key} label={label} hint={f.help || undefined}>
            {f.type === "choice" ? <select value={text} onChange={(e) => set(f.key, e.target.value)}>{!f.default && <option value="">Choose</option>}{f.choices.map((c) => <option key={c}>{c}</option>)}</select>
              : f.type === "long_text" ? <textarea rows={4} value={text} onChange={(e) => set(f.key, e.target.value)} />
              : <input type={f.secret ? "password" : f.type === "number" ? "number" : f.type === "url" ? "url" : "text"} autoComplete="off" value={text} placeholder={hidden ? "Saved. Type to replace it" : undefined} onChange={(e) => set(f.key, e.target.value)} />}
          </Field>
        );
      })}
    </>
  );
}

const STATE: Record<WorkflowRun["state"], [string, string, ReactNode]> = {
  queued: ["Starting", "", <Circle size={14} />], running: ["Running", "", <LoaderCircle size={14} className="spin" />], waiting: ["Waiting for you", "warn", <Hourglass size={14} />],
  done: ["Done", "on", <CircleCheck size={14} />], failed: ["Problem", "bad", <CircleX size={14} />], declined: ["Not run", "", <CircleX size={14} />],
};

/** One run of a workflow or action, with what each step returned and any decision it waits for. */
export function RunItem({ run, inJob }: { run: WorkflowRun; inJob?: boolean }) {
  const decide = useAction((choice: "approve" | "decline" | "retry") => api(`/workflow-runs/${run.id}/decision`, { body: { choice } }));
  const [label, tone, icon] = STATE[run.state];
  const asking = run.steps.find((s) => s.state === "asking");
  const asked = asking && Object.entries(asking.inputs).filter(([, v]) => v !== "" && v !== null).map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`).join(", ");
  return (
    <div className="item">
      <div className="row between">
        <div><strong>{run.name}</strong>{!inJob && run.job && <> <span className="muted">for</span> <Link to={`/jobs/${run.job.id}?tab=plugins`}>{run.job.title}, {run.job.company}</Link></>}<div className="small muted">{moment(run.created_at)}{run.trigger === "manual" ? ", started by you" : ""}</div></div>
        <span className={`tag ${tone}`}>{icon}{label}</span>
      </div>
      {run.steps.length > 1 && <p className="small muted">{run.steps.map((s) => `${s.label}${s.state === "done" ? " (done)" : ""}`).join(", then ")}</p>}
      {asking && (
        <div className="stack tight">
          <p><strong>{asking.label}</strong> is next{asked && <> with {asked}</>}. It runs only if you say yes.</p>
          <div className="row"><Button className="primary small" busy={decide.isPending} onClick={() => decide.mutate("approve")}>Run this step</Button><Button className="small" busy={decide.isPending} onClick={() => decide.mutate("decline")}>Do not run it</Button></div>
        </div>
      )}
      {run.steps.filter((s) => s.state === "done" && (s.message || s.text)).map((s, i) => (
        <div key={i} className="stack tight">
          <p>{s.message}</p>
          {s.text && <><div className="result letter">{s.text}</div><div><CopyButton text={s.text} /></div></>}
        </div>
      ))}
      {run.error && <p>{run.error}</p>}
      {run.state === "failed" && <div><Button className="small" busy={decide.isPending} onClick={() => decide.mutate("retry")}>Try again</Button></div>}
      {run.steps.some((s) => s.log) && <details><summary className="small">Log</summary><pre className="result small muted">{run.steps.map((s) => s.log).filter(Boolean).join("\n")}</pre></details>}
    </div>
  );
}

const busy = (runs?: WorkflowRun[]) => runs?.some((r) => r.state === "queued" || r.state === "running");
export const useWorkflowRuns = (jobId?: number) =>
  useQuery({
    queryKey: ["workflow-runs", jobId ?? "all"], queryFn: () => api<WorkflowRun[]>(`/workflow-runs${jobId ? `?job_id=${jobId}` : ""}`),
    refetchInterval: (q) => (busy(q.state.data) ? 1000 : false),
  });

/** Actions and workflows the user can start for one job. */
export function JobPlugins({ job }: { job: JobFull }) {
  const info = usePlugins();
  const flows = useQuery({ queryKey: ["workflows"], queryFn: () => api<Workflow[]>("/workflows") });
  const runs = useWorkflowRuns(job.id);
  const start = useAction((id: number) => api(`/workflows/${id}/run`, { body: { job_id: job.id } }));
  if (info.isPending || flows.isPending) return <Loading />;
  const error = info.error ?? flows.error;
  if (error) return <Failed error={error} retry={() => { info.refetch(); flows.refetch(); }} />;
  const actions = info.data!.actions.filter((a) => a.plugin && a.needs_job);
  return (
    <div className="cols">
      <div className="stack">
        <h3>Results</h3>
        {runs.data?.length ? <div className="panel">{runs.data.map((r) => <RunItem key={r.id} run={r} inJob />)}</div> : <p className="muted">Nothing has run for this job yet.</p>}
      </div>
      <div className="stack wide-gap">
        {actions.map((a) => <RunAction key={a.key} action={a} job={job} />)}
        {!actions.length && <Empty title="No plugins are on" action={<Link className="btn" to="/plugins">Open Plugins</Link>}>Plugins add actions here, such as an interview sheet or a message to your own Slack channel.</Empty>}
        {flows.data!.length > 0 && (
          <div className="stack tight">
            <h3>Workflows</h3>
            {flows.data!.map((w) => <div key={w.id} className="row between"><span>{w.name}</span><Button className="small" icon={<Play size={13} />} busy={start.isPending && start.variables === w.id} onClick={() => start.mutate(w.id)}>Run</Button></div>)}
          </div>
        )}
      </div>
    </div>
  );
}

function RunAction({ action: a, job }: { action: Action; job: JobFull }) {
  const [values, setValues] = useState(defaults(a.inputs));
  const run = useAction(() => api("/actions/run", { body: { action: a.key, inputs: values, job_id: job.id } }));
  return (
    <div className="step">
      <div><strong>{a.label}</strong><div className="small muted">{a.description} From {a.plugin}.</div></div>
      <Inputs fields={a.inputs} values={values} onChange={setValues} />
      <div><Button className="small primary" icon={<Play size={13} />} busy={run.isPending} onClick={() => run.mutate()}>{a.asks_first ? "Approve and run" : "Run"}</Button></div>
    </div>
  );
}
