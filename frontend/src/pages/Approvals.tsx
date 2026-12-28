import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type App, type JobRow, type Mail, type WorkflowRun } from "../api";
import { ApplicationPanel, EmailCard, HowToApply } from "../components/Application";
import { place } from "../components/JobTable";
import { RunItem } from "../components/Workflows";
import { Button, Empty, Failed, Head, Loading, Panel, Score } from "../ui";

interface Data { applications: (JobRow & { application: App })[]; follow_ups: Mail[]; steps: WorkflowRun[] }

export function Approvals() {
  const q = useQuery({ queryKey: ["approvals"], queryFn: () => api<Data>("/approvals") });
  const [open, setOpen] = useState<number | null>(null);
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const { applications, follow_ups, steps } = q.data;
  const current = open ?? applications[0]?.id;
  return (
    <>
      <Head title="Approvals">Read each application, change what you like, then decide. Nothing leaves this app until you approve it.</Head>
      {!applications.length && !follow_ups.length && !steps.length && <Panel><Empty title="Nothing is waiting">Shortlisted jobs appear here once their resume, cover letter and application details are ready.</Empty></Panel>}
      {steps.length > 0 && <Panel flush title="Workflow steps">{steps.map((r) => <RunItem key={r.id} run={r} />)}</Panel>}
      {applications.map((j) => (
        <Panel key={j.id} flush title={<><Link to={`/jobs/${j.id}`} className="plain">{j.title}</Link> <span className="muted light">{j.company}</span></>}
          actions={<><Score value={j.match_score} /><Button className="small" aria-expanded={current === j.id} onClick={() => setOpen(current === j.id ? -1 : j.id)}>{current === j.id ? "Close" : "Review"}</Button></>}>
          {current === j.id ? (
            <div className="pad cols">
              <ApplicationPanel app={j.application} job={j} />
              <div className="stack">
                <h3>How to apply</h3>
                <HowToApply app={j.application} />
                <h3>Check the documents</h3>
                <ul>
                  <li><Link to={`/jobs/${j.id}?tab=resume`}>See what changed in your resume</Link></li>
                  <li><Link to={`/jobs/${j.id}?tab=letter`}>Read or edit the cover letter</Link></li>
                  <li><Link to={`/jobs/${j.id}?tab=match`}>See why this job matches</Link></li>
                </ul>
              </div>
            </div>
          ) : <div className="pad small muted">{[place(j), j.salary, j.verdict].filter(Boolean).join(" · ")}</div>}
        </Panel>
      ))}
      {follow_ups.length > 0 && <h2>Follow-ups</h2>}
      {follow_ups.map((m) => <Panel key={m.id} title={<>{m.job_title} <span className="muted light">{m.company}</span></>}><EmailCard mail={m} /></Panel>)}
    </>
  );
}
