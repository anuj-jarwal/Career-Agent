import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { Link } from "react-router-dom";
import { api, type Integrations } from "../api";
import { Button, CopyButton, DropFile, Failed, Head, Loading, Panel, day, useAction, useToast } from "../ui";

interface Review { headline?: string; about?: string; missing_on_linkedin?: string[]; outdated_or_different?: string[]; only_on_linkedin?: string[]; recommendations?: string[]; missing_skills?: string[] }
interface Data { member: { name?: string; email?: string; picture?: string }; review: Review; imported_at: string | null }

const LISTS: [keyof Review, string][] = [
  ["recommendations", "What to change first"], ["outdated_or_different", "Does not agree with your resume"],
  ["missing_on_linkedin", "In your resume, missing from LinkedIn"], ["only_on_linkedin", "On LinkedIn, missing from your resume"],
];

export function LinkedIn() {
  const toast = useToast();
  const q = useQuery({ queryKey: ["linkedin"], queryFn: () => api<Data>("/linkedin") });
  const links = useQuery({ queryKey: ["portals"], queryFn: () => api<{ name: string; url: string }[]>("/portals") });
  const account = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integrations>("/integrations") });
  const upload = useAction((file: File) => api<{ jobs_added: number; profile_found: boolean }>("/linkedin/import", { file }), {
    onSuccess: (r) => toast([r.profile_found && "Your LinkedIn profile was imported.", r.jobs_added > 0 && `${r.jobs_added} saved or applied jobs were added.`].filter(Boolean).join(" ") || "Nothing new was found in that file."),
  });
  const compare = useAction(() => api("/linkedin/review", { method: "POST" }), { done: "Review ready." });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const { member, review: r, imported_at } = q.data;
  const reviewed = LISTS.some(([k]) => r[k]?.length) || r.headline || r.about;
  return (
    <>
      <Head title="LinkedIn">Compare your LinkedIn profile with your resume and bring in the jobs you saved or applied to. This uses files LinkedIn gives you, never your password.</Head>
      <div className="cols">
        <div className="stack wide-gap">
          <Panel title="Your profile" actions={imported_at && <Button className="small" busy={compare.isPending} onClick={() => compare.mutate()}>{reviewed ? "Compare again" : "Compare with my resume"}</Button>}>
            {imported_at && <p className="muted">Imported {day(imported_at)}.{!reviewed && " Compare it with your resume to see what to update."}</p>}
            <DropFile accept=".pdf,.zip" busy={upload.isPending} onFile={(f) => upload.mutate(f)}>
              <strong>{imported_at ? "Import a newer file" : "Import your LinkedIn file"}</strong>
              <span className="muted small">Profile PDF, or the ZIP from “Get a copy of your data”</span>
            </DropFile>
          </Panel>
          {reviewed && (
            <Panel title="What to update">
              {LISTS.filter(([k]) => r[k]?.length).map(([k, title]) => <div key={k} className="stack tight"><h3>{title}</h3><ul className="prose">{(r[k] as string[]).map((x) => <li key={x}>{x}</li>)}</ul></div>)}
              {!!r.missing_skills?.length && <div className="stack tight"><h3>Skills to add on LinkedIn</h3><div className="chips">{r.missing_skills.map((s) => <span key={s} className="chip">{s}</span>)}</div></div>}
              {r.headline && <Draft title="Suggested headline" text={r.headline} />}
              {r.about && <Draft title="Suggested About section" text={r.about} />}
            </Panel>
          )}
        </div>
        <div className="stack wide-gap">
          <Panel title="How to get the file">
            <h3>Profile PDF, for the comparison</h3>
            <ol><li>Open <a href="https://www.linkedin.com/in/me/" target="_blank" rel="noopener noreferrer">your LinkedIn profile</a>.</li><li>Choose Resources, then Save to PDF.</li></ol>
            <h3>Data ZIP, for saved and applied jobs</h3>
            <ol><li>Open <a href="https://www.linkedin.com/mypreferences/d/download-my-data" target="_blank" rel="noopener noreferrer">Get a copy of your data</a>.</li><li>Request it. LinkedIn emails you when the file is ready.</li></ol>
          </Panel>
          <Panel title="Search on the job sites">
            {links.data?.length ? (
              <><p className="muted small">Opens your search in your own browser. When you see a job you like, paste it on the <Link to="/jobs">Jobs</Link> page.</p>
                <div className="row">{links.data.map((l) => <a key={l.name} className="btn small" href={l.url} target="_blank" rel="noopener noreferrer">{l.name}<ExternalLink size={14} /></a>)}</div></>
            ) : <p className="muted">Add a job title in <Link to="/preferences">Preferences</Link> to get ready-made searches.</p>}
          </Panel>
          <Panel title="LinkedIn sign-in">
            <p>{account.data?.linkedin.connected ? `Connected as ${member.name || "your account"}.` : <>Not connected. <Link to="/settings">Set it up in Settings</Link>.</>}</p>
            <p className="muted small">LinkedIn only shares your name, email and photo with apps. It does not let them read your jobs, or send messages or connection requests, so the agent writes those for you to send.</p>
          </Panel>
        </div>
      </div>
    </>
  );
}

const Draft = ({ title, text }: { title: string; text: string }) => (
  <div className="stack tight"><div className="row between"><h3>{title}</h3><CopyButton text={text} /></div><p className="prose letter">{text}</p></div>
);
