import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Run } from "../api";
import { RUN_NAME, RUN_STATUS, RunPanel } from "../components/RunPanel";
import { Button, Empty, Failed, Head, Loading, Panel, Tabs, moment } from "../ui";

interface Data {
  searches: { id: number; at: string; source: string; query: string; found: number; relevant: number; new: number; error: string }[];
  audit: { id: number; at: string; actor: string; action: string; entity: string; detail: Record<string, unknown> }[];
  usage: { agent: string; calls: number; tokens: number; avg_ms: number; failed: number }[];
}
type Tab = "runs" | "searches" | "audit" | "usage";
const TABS: [Tab, string][] = [["runs", "Agent runs"], ["searches", "Searches"], ["audit", "Audit log"], ["usage", "AI usage"]];

/** "message.sent" reads better as "Message sent". */
const words = (action: string) => { const t = action.replace(/[._]/g, " "); return t[0].toUpperCase() + t.slice(1); };
const detail = (d: Record<string, unknown>) => Object.entries(d).filter(([, v]) => v !== "" && v !== null && typeof v !== "object").map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`).join(", ");

export function ActivityPage() {
  const [tab, setTab] = useState<Tab>("runs");
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api<Run[]>("/runs") });
  const q = useQuery({ queryKey: ["activity"], queryFn: () => api<Data>("/activity") });
  if (q.isPending || runs.isPending) return <Loading />;
  const error = q.error ?? runs.error;
  if (error || !q.data || !runs.data) return <Failed error={error ?? new Error("No answer from the server.")} retry={() => { q.refetch(); runs.refetch(); }} />;
  const { searches, audit, usage } = q.data;
  return (
    <>
      <Head title="Activity">Every search, decision and email, kept on this computer.</Head>
      <Panel flush>
        <Tabs tabs={TABS} value={tab} onChange={setTab} />
        {tab === "runs" && (runs.data.length ? <Runs runs={runs.data} /> : <Empty title="The agent has not run yet" />)}
        {tab === "searches" && (searches.length ? (
          <div className="scroll"><table>
            <thead><tr><th>When</th><th>Source</th><th>Search</th><th className="r">Found</th><th className="r">Relevant</th><th className="r">New</th><th>Problem</th></tr></thead>
            <tbody>{searches.map((s) => <tr key={s.id}><td className="num nowrap">{moment(s.at)}</td><td>{s.source}</td><td>{s.query}</td><td className="r num">{s.found}</td><td className="r num">{s.relevant}</td><td className="r num">{s.new}</td><td>{s.error || <span className="muted">None</span>}</td></tr>)}</tbody>
          </table></div>
        ) : <Empty title="No searches yet" />)}
        {tab === "audit" && (audit.length ? (
          <div className="scroll"><table>
            <thead><tr><th>When</th><th>Who</th><th>What</th><th>Details</th></tr></thead>
            <tbody>{audit.map((a) => <tr key={a.id}><td className="num nowrap">{moment(a.at)}</td><td>{a.actor === "user" ? "You" : "Agent"}</td><td>{words(a.action)}</td><td className="muted">{[a.entity, detail(a.detail)].filter(Boolean).join(", ")}</td></tr>)}</tbody>
          </table></div>
        ) : <Empty title="Nothing recorded yet" />)}
        {tab === "usage" && (usage.length ? (
          <div className="scroll"><table>
            <thead><tr><th>Task</th><th className="r">Calls</th><th className="r">Tokens</th><th className="r">Average time</th><th className="r">Failed</th></tr></thead>
            <tbody>{[...usage].sort((a, b) => b.tokens - a.tokens).map((u) => <tr key={u.agent}><td>{words(u.agent.replace(/-/g, " "))}</td><td className="r num">{u.calls}</td><td className="r num">{u.tokens.toLocaleString()}</td><td className="r num">{(u.avg_ms / 1000).toFixed(1)} s</td><td className="r num">{u.failed}</td></tr>)}</tbody>
          </table></div>
        ) : <Empty title="No AI calls yet" />)}
      </Panel>
    </>
  );
}

function Runs({ runs }: { runs: Run[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const one = useQuery({ queryKey: ["runs", open], enabled: open !== null, queryFn: () => api<Run>(`/runs/${open}`) });
  return (
    <>
      <div className="scroll"><table>
        <thead><tr><th>Started</th><th>What</th><th>Started by</th><th>Result</th><th /></tr></thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id}>
              <td className="num nowrap">{moment(r.started_at ?? r.created_at)}</td><td>{RUN_NAME[r.kind] ?? r.kind}</td><td>{r.trigger === "scheduled" ? "Schedule" : r.trigger === "workflow" ? "Workflow" : "You"}</td>
              <td>{RUN_STATUS[r.status]}{r.error && <span className="muted small"><br />{r.error}</span>}</td>
              <td className="r"><Button className="small" aria-expanded={open === r.id} onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? "Close" : "Details"}</Button></td>
            </tr>
          ))}
        </tbody>
      </table></div>
      {open !== null && one.data && <div className="pad"><RunPanel run={one.data} /></div>}
    </>
  );
}
