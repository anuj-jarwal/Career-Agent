import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { isActive, useRun } from "../App";
import { api, type Dashboard, type ReplyMail, type Status } from "../api";
import { Button, Empty, Failed, Head, Loading, Note, Panel, StatusTag, moment, useAction } from "../ui";

interface Sent { id: number; kind: string; to: string; subject: string; body: string; at: string }
interface Thread { job_id: number; title: string; company: string; status: Status; last: string; sent: Sent[]; replies: ReplyMail[] }

const KIND: Record<string, string> = { interview: "Interview invitation", rejection: "Rejection", info_request: "They need something from you", acknowledgement: "Received your application", offer: "Offer", other: "Reply" };

export function InboxPage() {
  const q = useQuery({ queryKey: ["inbox"], queryFn: () => api<Thread[]>("/inbox") });
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard") });
  const working = isActive(useRun().data);
  const check = useAction(() => api("/runs", { body: { kind: "track" } }), { done: "Checking your inbox." });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const gmail = dash.data?.ready.gmail;
  return (
    <>
      <Head title="Inbox" actions={gmail && <Button icon={<RefreshCw size={16} />} busy={check.isPending} disabled={working} onClick={() => check.mutate()}>{working ? "Agent is working" : "Check for replies"}</Button>}>
        Emails you sent for applications, and the replies.
      </Head>
      {dash.data && !gmail && <Note><strong>Gmail is not connected.</strong> <Link to="/settings">Connect it</Link> to send approved emails and have replies and interview invitations tracked here. The agent reads only mail about your applications, plus job alerts.</Note>}
      {!q.data.length && <Panel><Empty title="No conversations yet">Emails appear here after you send an application by email, or when an employer replies.</Empty></Panel>}
      {q.data.map((t) => (
        <Panel key={t.job_id} title={<><Link className="plain" to={`/jobs/${t.job_id}?tab=apply`}>{t.title}</Link> <span className="muted light">{t.company}</span></>} actions={<StatusTag status={t.status} />}>
          {[...t.sent.map((m) => ({ at: m.at, key: `s${m.id}`, node: <Mine m={m} /> })), ...t.replies.map((r) => ({ at: r.received_at, key: `r${r.id}`, node: <Theirs r={r} /> }))]
            .sort((a, b) => a.at.localeCompare(b.at)).map((x) => <div key={x.key} className="group">{x.node}</div>)}
        </Panel>
      ))}
    </>
  );
}

const Mine = ({ m }: { m: Sent }) => (
  <details><summary><strong>You</strong> to {m.to} <span className="muted small">{m.kind === "follow_up" ? "follow-up, " : ""}{moment(m.at)}</span></summary><p className="label gap-top">{m.subject}</p><p className="prose pre">{m.body}</p></details>
);
const Theirs = ({ r }: { r: ReplyMail }) => (
  <div className="stack tight">
    <div className="row between"><strong>{r.sender}</strong><span className="muted small">{moment(r.received_at)}</span></div>
    <Note tone={r.category === "interview" || r.category === "offer" ? "good" : "info"}><strong>{KIND[r.category] ?? "Reply"}.</strong> {r.summary}</Note>
    <details><summary>{r.subject || "Read the email"}</summary><p className="prose pre gap-top">{r.body}</p></details>
  </div>
);
