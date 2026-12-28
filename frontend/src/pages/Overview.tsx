import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Check } from "lucide-react";
import { Link } from "react-router-dom";
import { isActive, useRun } from "../App";
import { api, type Dashboard, type JobList } from "../api";
import { JobTable } from "../components/JobTable";
import { RunPanel, StartButton } from "../components/RunPanel";
import { Empty, Failed, Head, Loading, Note, Panel } from "../ui";

const STATS: [keyof Dashboard["stats"], string, string][] = [
  ["discovered", "Posted in 24 hours", "/jobs?view=all"], ["matching", "Match your profile", "/jobs?view=matching"], ["shortlisted", "Shortlisted", "/jobs?view=shortlisted"],
  ["resumes", "Resumes tailored", "/jobs?view=documents"], ["cover_letters", "Cover letters", "/jobs?view=documents"], ["pending", "Pending approval", "/approvals"],
  ["submitted", "Applications sent", "/jobs?view=applied"], ["interviews", "Interviews", "/jobs?view=interview"], ["rejected", "Rejected", "/jobs?view=rejected"],
];

export function Overview() {
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard") });
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api<JobList>("/jobs") });
  const run = useRun();
  if (dash.isPending) return <Loading />;
  if (dash.error) return <Failed error={dash.error} retry={() => dash.refetch()} />;
  const { ready, stats, schedule } = dash.data;
  const setupDone = ready.nvidia && ready.resume && ready.preferences;
  // Only jobs posted in the last 24 hours, like every search. Older jobs you acted on are under the counters above.
  const top = (jobs.data?.jobs ?? []).filter((j) => j.recent && j.status !== "dismissed" && j.match_score !== null).sort((a, b) => b.match_score! - a.match_score!).slice(0, 12);
  return (
    <>
      <Head title="Overview" actions={<StartButton disabled={!ready.resume} />}>
        {schedule.enabled ? `The agent searches every ${schedule.hours} hours while this app is running, for jobs posted in the last 24 hours.` : "The agent searches for jobs posted in the last 24 hours when you ask. Turn on automatic searches in Preferences."}
      </Head>
      {!setupDone && <Setup ready={ready} />}
      {stats.pending > 0 && <Note tone="warn"><strong>{stats.pending} {stats.pending === 1 ? "application is" : "applications are"} ready for you to review.</strong> Nothing is sent until you approve it. <Link to="/approvals">Review now</Link></Note>}
      {dash.data.waiting_steps > 0 && <Note tone="warn"><strong>{dash.data.waiting_steps === 1 ? "A workflow is" : `${dash.data.waiting_steps} workflows are`} waiting for your answer.</strong> <Link to="/approvals">Review now</Link></Note>}
      <div className="stats">{STATS.map(([key, label, to]) => <Link className="stat" to={to} key={key}><b>{stats[key].toLocaleString()}</b><span>{label}</span></Link>)}</div>
      {isActive(run.data) && <RunPanel />}
      <Panel flush title="Best matches from the last 24 hours" actions={<Link to="/jobs" className="btn quiet small">All jobs <ArrowRight size={15} /></Link>}>
        {top.length ? <JobTable jobs={top} /> : <Empty title={jobs.data?.recent ? "No scored jobs from the last 24 hours yet" : "No jobs posted in the last 24 hours yet"}>{isActive(run.data) ? "The agent is working. Scored jobs appear here as it goes." : ready.resume ? "Press “Find jobs now”. A first search usually takes a few minutes." : "Upload your resume and the agent will look for jobs that fit it."}</Empty>}
      </Panel>
      {!isActive(run.data) && <RunPanel />}
    </>
  );
}

function Setup({ ready }: { ready: Dashboard["ready"] }) {
  const steps: [boolean, string, string, string][] = [
    [ready.nvidia, "Add your NVIDIA API key", "/settings", "Settings"], [ready.resume, "Upload your resume", "/profile", "Profile"],
    [ready.preferences, "Choose job titles and locations", "/preferences", "Preferences"],
  ];
  return (
    <Panel title="Get started">
      <ul style={{ listStyle: "none", padding: 0 }} className="stack tight">
        {steps.map(([done, text, to, where]) => (
          <li key={text} className="row" style={{ margin: 0 }}>
            <Check size={17} aria-label={done ? "Done" : "Not done"} style={{ opacity: done ? 1 : 0.2, color: "var(--good)" }} />
            <span className={done ? "muted" : ""}>{text}</span>{!done && <Link to={to}>Open {where}</Link>}
          </li>
        ))}
      </ul>
    </Panel>
  );
}
