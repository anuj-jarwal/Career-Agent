import { AlertTriangle, Circle, CircleCheck, CircleX, LoaderCircle, Play, RotateCcw, Square } from "lucide-react";
import { useState } from "react";
import { isActive, useRun } from "../App";
import { api, type Posted, type Run } from "../api";
import { Button, Note, Panel, clock, moment, useAction } from "../ui";

const ICON = {
  waiting: <Circle size={16} />, running: <LoaderCircle size={16} className="spin" />, done: <CircleCheck size={16} />,
  partial: <AlertTriangle size={16} />, failed: <CircleX size={16} />,
};
export const RUN_NAME: Record<string, string> = { full: "Job search", profile: "Resume analysis", prepare: "Application preparation", track: "Reply check" };
export const RUN_STATUS: Record<Run["status"], string> = {
  queued: "Starting", running: "Working", completed: "Finished", awaiting_approval: "Waiting for your approval", failed: "Stopped by a problem", cancelled: "Stopped",
};

export const POSTED: Record<Posted, string> = { "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days", any: "Any date" };

/** Every search looks for jobs posted in the last 24 hours. */
export function StartButton({ disabled }: { disabled?: boolean }) {
  const run = useRun();
  const start = useAction(() => api("/runs", { body: { kind: "full" } }));
  return <Button className="primary" icon={<Play size={16} />} busy={start.isPending} disabled={disabled || isActive(run.data)} onClick={() => start.mutate()} title="Searches for jobs posted in the last 24 hours">{isActive(run.data) ? "Agent is working" : "Find jobs now"}</Button>;
}

/** The agent's steps, live. Shows the latest run unless given an older one. */
export function RunPanel({ run: given }: { run?: Run }) {
  const latest = useRun().data;
  const run = given ?? latest;
  const [showLog, setShowLog] = useState(false);
  const cancel = useAction(() => api(`/runs/${run!.id}/cancel`, { method: "POST" }));
  const resume = useAction(() => api(`/runs/${run!.id}/resume`, { method: "POST" }));
  if (!run) return null;
  const active = isActive(run);
  return (
    <Panel flush title={<>{RUN_NAME[run.kind] ?? "Agent"}{run.posted && `, ${POSTED[run.posted].toLowerCase()}`} <span className="muted small" style={{ fontWeight: 400 }}>{RUN_STATUS[run.status]}{run.finished_at ? `, ${moment(run.finished_at)}` : ""}</span></>}
      actions={active
        ? <Button className="small" icon={<Square size={13} />} busy={cancel.isPending} onClick={() => cancel.mutate()}>Stop</Button>
        : (run.status === "failed" || run.status === "cancelled") && <Button className="small" icon={<RotateCcw size={14} />} busy={resume.isPending} onClick={() => resume.mutate()}>Continue</Button>}>
      {run.status === "failed" && <div className="pad" style={{ paddingBottom: 0 }}><Note tone="bad">{run.error}</Note></div>}
      <ol className="steps">
        {run.steps.map((s) => (
          <li key={s.key} className={s.status}>
            {ICON[s.status]}
            <div><div>{s.title}</div>{s.summary && <div className="small muted">{s.summary}</div>}</div>
            {s.status === "running" && s.total > 0 && <span className="small num">{s.done}/{s.total}</span>}
          </li>
        ))}
      </ol>
      <div className="pad" style={{ paddingTop: 4 }}>
        <Button className="quiet small" onClick={() => setShowLog(!showLog)} aria-expanded={showLog}>{showLog ? "Hide details" : "Show what the agent did"}</Button>
        {showLog && <div className="log" style={{ marginTop: 8 }}>
          {run.events.length === 0 && <span className="muted">Nothing recorded yet.</span>}
          {run.events.map((e, i) => <div key={i}><span className="muted num">{clock(e.at)}</span><span>{e.level !== "info" && <AlertTriangle size={13} style={{ verticalAlign: -2, marginRight: 4 }} aria-label="Warning" />}{e.message}</span></div>)}
        </div>}
      </div>
    </Panel>
  );
}
