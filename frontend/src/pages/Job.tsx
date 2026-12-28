import { useQuery } from "@tanstack/react-query";
import { Check, Download, ExternalLink, FileText, Minus, RefreshCw, Sparkles, Undo2 } from "lucide-react";
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { isActive, useRun } from "../App";
import { api, type CompanyInfo, type Doc, type JobFull, type Match, type Status } from "../api";
import { ApplicationPanel, EmailCard, HowToApply, PersonLine } from "../components/Application";
import { place } from "../components/JobTable";
import { JobPlugins } from "../components/Workflows";
import { Button, CopyButton, Empty, ExtLink, Failed, Field, Loading, Note, Panel, STATUSES, StatusTag, Tabs, day, moment, safeUrl, statusLabel, useAction } from "../ui";

type Tab = "match" | "description" | "company" | "resume" | "letter" | "email" | "apply" | "plugins" | "history";
const TABS: [Tab, string][] = [["match", "Match"], ["description", "Description"], ["company", "Company"], ["resume", "Resume"], ["letter", "Cover letter"], ["email", "Email"], ["apply", "Apply"], ["plugins", "Plugins"], ["history", "History"]];

export function JobPage() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = TABS.find(([k]) => k === params.get("tab"))?.[0] ?? "match";
  const q = useQuery({ queryKey: ["job", id], queryFn: () => api<JobFull>(`/jobs/${id}`) });
  const working = isActive(useRun().data);
  const prepare = useAction((redo: string[]) => api(`/jobs/${id}/prepare`, { body: { redo } }), { done: "The agent is working on this job." });
  const status = useAction((s: Status) => api(`/jobs/${id}`, { method: "PATCH", body: { status: s } }), { done: "Status updated." });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const job = q.data;
  const ready = job.resume && job.cover_letter && job.application;
  return (
    <>
      <div className="head">
        <div>
          <h1>{job.title}</h1>
          <p>{[job.company, place(job), job.salary].filter(Boolean).join(" · ")}</p>
          <p className="small muted">
            {job.posted_at ? `Posted ${day(job.posted_at)}` : "Posting date not given"}. Found on {job.sources.map((s, i) => <Fragment key={i}>{i > 0 && ", "}<ExtLink href={s.url}>{s.source}</ExtLink></Fragment>)}
          </p>
        </div>
        <div className="row">
          <select aria-label="Status" className="auto" value={job.status} onChange={(e) => status.mutate(e.target.value as Status)}>
            {STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
          </select>
          {safeUrl(job.apply_url) && <a className="btn" href={job.apply_url} target="_blank" rel="noopener noreferrer">Apply on the website<ExternalLink size={15} /></a>}
          {!ready && !job.needs_description && <Button className="primary" icon={<Sparkles size={16} />} busy={prepare.isPending} disabled={working} onClick={() => prepare.mutate([])}>{working ? "Agent is working" : "Prepare application"}</Button>}
        </div>
      </div>
      {job.needs_description && <AddDescription job={job} />}
      <Contacts key={job.id} job={job} />
      <Panel flush>
        <Tabs tabs={TABS} value={tab} onChange={(k) => setParams({ tab: k }, { replace: true })} />
        <div className="pad">
          {tab === "match" && (job.match ? <MatchView match={job.match} /> : (
            <Empty title="Not scored yet">{job.needs_description ? "Add the full description above so the agent can compare it with your resume." : "The agent scores this job in the next search, or when you prepare an application."}</Empty>
          ))}
          {tab === "description" && <div className="prose pre">{job.description || <span className="muted">The source did not include a description.</span>}</div>}
          {tab === "company" && (job.company_info ? <CompanyView c={job.company_info} /> : <Empty title="Not researched yet">The agent researches a company once the job is shortlisted.</Empty>)}
          {tab === "resume" && (job.resume ? <ResumeView doc={job.resume} working={working} redo={() => prepare.mutate(["resume"])} /> : <Empty title="No tailored resume yet">Choose “Prepare application” to create one.</Empty>)}
          {tab === "letter" && (job.cover_letter ? <LetterView doc={job.cover_letter} working={working} redo={() => prepare.mutate(["cover_letter"])} /> : <Empty title="No cover letter yet">Choose “Prepare application” to create one.</Empty>)}
          {tab === "email" && <EmailView job={job} working={working} redo={() => prepare.mutate(["email"])} />}
          {tab === "plugins" && <JobPlugins job={job} />}
          {tab === "apply" && (job.application ? (
            <div className="cols">
              <div className="stack wide-gap">
                <ApplicationPanel app={job.application} job={job} />
                {job.application.messages.filter((m) => m.kind === "follow_up").map((m) => <div key={m.id} className="stack"><h3>Follow-up</h3><EmailCard mail={m} /></div>)}
              </div>
              <div className="stack">
                <h3>How to apply</h3>
                <HowToApply app={job.application} />
                {job.outreach && <Outreach data={job.outreach} />}
              </div>
            </div>
          ) : <Empty title="No application prepared yet">Choose “Prepare application”. The agent checks where to apply and drafts everything you need.</Empty>)}
          {tab === "history" && (
            <ul className="timeline">
              {[...job.events].reverse().map((e, i) => (
                <li key={i}><span className="muted small num">{moment(e.at)}</span><div className="row">{e.to && <StatusTag status={e.to} />}<span>{e.note || (e.actor === "user" ? "Changed by you" : "Changed by the agent")}</span></div></li>
              ))}
            </ul>
          )}
        </div>
      </Panel>
    </>
  );
}

/** Who the employer is and how to reach it. Looks things up when the page opens for a job nobody has checked yet. */
function Contacts({ job }: { job: JobFull }) {
  const c = job.contact;
  const look = useAction(() => api(`/jobs/${job.id}/contacts`, { method: "POST" }));
  const started = useRef(false);
  useEffect(() => {
    if (c.checked || started.current || !job.description) return;
    started.current = true;
    look.mutate();
  }, [c.checked]);
  const none = <span className="muted">{look.isPending ? "Checking" : c.checked ? "None found" : "Not checked yet"}</span>;
  return (
    <Panel title="Company and contacts" actions={<Button className="small" icon={<RefreshCw size={14} />} busy={look.isPending} onClick={() => look.mutate()}>{look.isPending ? "Reading the company's site" : c.checked ? "Check again" : "Look up contacts"}</Button>}>
      <div className="two">
        <dl className="facts">
          <dt>Company</dt><dd>{job.company}{safeUrl(c.website) && <><br /><ExtLink href={c.website} /></>}</dd>
          <dt>Careers page</dt><dd>{safeUrl(c.careers_url) ? <><ExtLink href={c.careers_url} /> <span className="muted small">({c.careers_source})</span></> : none}</dd>
          <dt>Apply</dt><dd>{safeUrl(job.apply_url) ? <><ExtLink href={job.apply_url} /><br /><span className="muted small">{c.apply_via}</span></> : <span className="muted">No link in the listing</span>}</dd>
        </dl>
        <dl className="facts">
          <dt>HR email</dt>
          <dd>{c.email ? <>{c.email.email} <span className="muted small">(found in the {safeUrl(c.email.url) ? <ExtLink href={c.email.url}>{c.email.found_in}</ExtLink> : c.email.found_in}, accepts mail)</span><br /><Link to="?tab=email">{job.application?.messages.some((m) => m.kind === "application") ? "Open the email" : "Prepare an email"}</Link></> : none}</dd>
          <dt>Recruiter</dt>
          <dd>{c.people.length ? c.people.map((p) => <PersonLine key={p.name} p={p} />) : none}</dd>
        </dl>
      </div>
      <p className="small muted">Only details printed in the job post or on the company's own site, each checked by rules. Nothing is guessed.</p>
    </Panel>
  );
}

function EmailView({ job, redo, working }: { job: JobFull; redo: () => void; working: boolean }) {
  const mails = (job.application?.messages ?? []).filter((m) => m.kind === "application");
  const mail = mails.find((m) => m.state !== "declined") ?? mails[mails.length - 1];
  if (!mail) {
    const app = job.application;
    if (app?.state === "submitted") return <Empty title="No email was written">You marked this job as applied without one.</Empty>;
    if (app && job.resume && job.cover_letter) return <Empty title="No email yet" action={<Button className="primary" icon={<Sparkles size={16} />} disabled={working} onClick={redo}>{working ? "Agent is working" : "Write the email"}</Button>}>The resume and cover letter are ready. The agent can now write the email that goes with them.</Empty>;
    return <Empty title="No email yet">Choose “Prepare application”. The agent writes the email together with the tailored resume and cover letter that go with it.</Empty>;
  }
  const open = ["draft", "approved", "failed"].includes(mail.state);
  return (
    <div className="cols">
      <EmailCard mail={mail} />
      <div className="stack">
        <h3>About this email</h3>
        <p className="muted">Written from your resume, this job description and the company's details. Every statement about you was checked against your resume. It is not sent until you approve it.</p>
        {open && <div className="stack tight"><div><Button icon={<RefreshCw size={15} />} disabled={working} onClick={redo}>{working ? "Agent is working" : "Write again"}</Button></div><p className="small muted">This replaces the draft, including your own changes to it.</p></div>}
        {!!job.application?.guide.still_needed?.length && <Note tone="warn"><strong>The post also asks for {job.application.guide.still_needed.join(", ")}.</strong> Add it yourself, because the agent will not make it up.</Note>}
        {!!job.application?.guide.instructions.length && <Note><strong>The job post says:</strong> {job.application.guide.instructions.map((i) => `“${i}”`).join(" ")}</Note>}
      </div>
    </div>
  );
}

function AddDescription({ job }: { job: JobFull }) {
  const [text, setText] = useState("");
  const save = useAction(() => api(`/jobs/${job.id}/description`, { method: "PUT", body: { description: text } }), { done: "Description saved. The agent can now score this job." });
  const left = 200 - text.trim().length;
  return (
    <Panel title="Add the full description">
      <p className="muted">{job.sources[0]?.source ?? "The source"} shares only part of this post. <ExtLink href={job.apply_url}>Open the listing</ExtLink>, copy the description, and paste it here.</p>
      <Field label="Job description" hint={left > 0 && text ? `${left} more characters needed` : undefined}><textarea rows={7} value={text} onChange={(e) => setText(e.target.value)} /></Field>
      <div><Button className="primary" busy={save.isPending} disabled={left > 0} onClick={() => save.mutate()}>Save description</Button></div>
    </Panel>
  );
}

const PARTS: [string, string][] = [["skills", "Skills"], ["role", "Day-to-day work"], ["experience", "Experience"], ["seniority", "Level"], ["domain", "Industry"], ["location", "Location"]];

function MatchView({ match: m }: { match: Match }) {
  const asked = [m.experience.asked_min, m.experience.asked_max].filter((x) => x !== null);
  const years = asked.length ? `Asks for ${asked.join(" to ")}${asked.length === 1 ? " or more" : ""} years; you have ${m.experience.yours}.` : "";
  return (
    <div className="cols">
      <div className="stack wide-gap">
        <p className="prose lead">{m.verdict}</p>
        {m.blockers.length > 0 && <Note tone="bad">{m.blockers.join(" ")}</Note>}
        {m.limits.length > 0 && <Note tone="warn"><strong>Score held down:</strong> {m.limits.join(". ")}.</Note>}
        {m.why.length > 0 && <div className="stack tight"><h3>Why it suits you</h3><ul className="prose">{m.why.map((w) => <li key={w}>{w}</li>)}</ul></div>}
        {m.gaps.length > 0 && <div className="stack tight"><h3>Where you fall short</h3><ul className="prose">{m.gaps.map((w) => <li key={w}>{w}</li>)}</ul></div>}
        <div className="two">
          <div className="stack tight">
            <h3>Matching skills</h3>
            <div className="chips">
              {m.matched.map((s) => <span className="chip have" key={s.skill} title={s.evidence ? `From your resume: “${s.evidence}”` : undefined}><Check size={13} />{s.skill}</span>)}
              {!m.matched.length && <span className="muted">None found</span>}
            </div>
          </div>
          <div className="stack tight">
            <h3>Missing skills</h3>
            <div className="chips">
              {m.missing.map((s) => <span className="chip lack" key={s.skill}><Minus size={13} />{s.skill}{s.importance === "nice" && " (optional)"}</span>)}
              {!m.missing.length && <span className="muted">None</span>}
            </div>
          </div>
        </div>
      </div>
      <div className="stack">
        <div><b className="big">{m.score}%</b><div className="muted">match with your resume</div></div>
        <div className="parts">
          {PARTS.filter(([k]) => k in m.parts).map(([k, label]) => <Fragment key={k}><span>{label}</span><span className="bar" aria-hidden><i style={{ width: `${m.parts[k]}%` }} /></span><span className="num">{m.parts[k]}</span></Fragment>)}
        </div>
        <p className="small muted">{years} {m.location_note && `${m.location_note.replace(/\.$/, "")}.`}</p>
      </div>
    </div>
  );
}

const USED_FOR: Record<string, string> = { recruitment: "Recruitment", general: "General enquiries", other: "Other matters, not applications" };

function CompanyView({ c }: { c: CompanyInfo }) {
  const none = <span className="muted">Not found</span>;
  return (
    <div className="stack wide-gap">
      {c.overview && <p className="prose">{c.overview}</p>}
      <dl className="facts">
        <dt>Website</dt><dd>{c.website ? <><ExtLink href={c.website} /> {c.website_source && <span className="muted small">(source: {c.website_source})</span>}</> : none}</dd>
        <dt>Careers page</dt><dd>{c.careers_url ? <ExtLink href={c.careers_url} /> : none}</dd>
        <dt>LinkedIn page</dt><dd>{c.linkedin ? <ExtLink href={c.linkedin} /> : none}</dd>
        <dt>Industry</dt><dd>{c.industry || none}</dd>
        <dt>Headquarters</dt><dd>{c.headquarters || none}</dd>
        <dt>Employees</dt><dd>{c.size || none}</dd>
        <dt>Products</dt><dd>{c.products.length ? c.products.join(", ") : none}</dd>
      </dl>
      <div className="stack tight">
        <h3>Published email addresses</h3>
        {c.emails.length ? (
          <div className="scroll"><table>
            <thead><tr><th>Address</th><th>Used for</th><th>Found in</th><th>Checked</th></tr></thead>
            <tbody>
              {c.emails.map((e) => (
                <tr key={e.email}>
                  <td>{e.email}</td><td>{USED_FOR[e.kind] ?? e.kind}</td><td>{safeUrl(e.url) ? <ExtLink href={e.url}>{e.found_in}</ExtLink> : e.found_in}</td>
                  <td>{e.verified ? (e.official_domain ? "Company address, accepts mail" : "Given in the job post, accepts mail") : e.free_mail ? "Free email account, be careful" : e.accepts_mail === false ? "Domain does not accept mail" : "Could not be confirmed"}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        ) : <p className="muted">None found on the pages the agent could read. It never guesses addresses.</p>}
      </div>
      {c.people.length > 0 && <div className="stack tight"><h3>People named in the job post</h3><ul>{c.people.map((p) => <li key={p.name}>{p.name}{p.role && `, ${p.role}`}</li>)}</ul></div>}
      {c.sources.length > 0 && <p className="small muted">Sources: {c.sources.map((s, i) => <Fragment key={s.url}>{i > 0 && ", "}<ExtLink href={s.url}>{s.title}</ExtLink></Fragment>)}</p>}
      {c.notes.length > 0 && <p className="small muted">{c.notes.join(" ")}</p>}
    </div>
  );
}

function DocActions({ doc, redo, working, children }: { doc: Doc; redo: () => void; working: boolean; children?: ReactNode }) {
  return (
    <div className="row">
      <a className="btn primary" href={`/api/documents/${doc.id}/pdf`}><Download size={15} />PDF</a>
      <a className="btn" href={`/api/documents/${doc.id}/docx`}><FileText size={15} />DOCX</a>
      {children}
      <Button icon={<RefreshCw size={15} />} disabled={working} onClick={redo}>Write again</Button>
      <span className="small muted">Version {doc.version}, {moment(doc.created_at)}</span>
    </div>
  );
}

function ResumeView({ doc, redo, working }: { doc: Doc; redo: () => void; working: boolean }) {
  const [preview, setPreview] = useState(false);
  const restore = useAction((ids: string[]) => api(`/documents/${doc.id}/restore`, { body: { ids } }), { done: "Your original wording is back." });
  const { changes = [], keywords: k, ats } = doc.report;
  const rewritten = changes.filter((c) => c.state === "rewritten");
  const kept = changes.filter((c) => c.state === "kept");
  const checks: [boolean, string][] = ats
    ? [[ats.text_readable, "All text can be read back from the PDF"], [ats.contact_readable, "Contact details are readable"], [ats.images === 0, "No images hiding text"], [ats.headings.length >= 3, "Standard section headings"], [ats.pages <= 2, `${ats.pages} ${ats.pages === 1 ? "page" : "pages"}`]]
    : [];
  return (
    <div className="stack">
      <DocActions doc={doc} redo={redo} working={working}><Button onClick={() => setPreview(!preview)}>{preview ? "Show changes" : "Preview"}</Button></DocActions>
      {preview ? <iframe className="preview" title="Tailored resume" src={`/api/documents/${doc.id}/pdf?inline=true`} /> : (
        <div className="cols">
          <div>
            <h3>What changed</h3>
            <p className="muted small prose">Employers, job titles, dates and qualifications are copied from your resume and never rewritten.</p>
            {!rewritten.length && <p>Only the order of your skills and bullet points changed.</p>}
            {rewritten.map((c) => (
              <div className="change" key={c.id}>
                <div className="row between"><span className="small muted">{c.where}</span>{c.before && <Button className="quiet small" icon={<Undo2 size={14} />} disabled={restore.isPending} onClick={() => restore.mutate([c.id])}>Use my wording</Button>}</div>
                <ins>{c.after}</ins>
                {c.before && <span className="small muted">Before: {c.before}</span>}
              </div>
            ))}
            {kept.length > 0 && (
              <details className="gap-top">
                <summary>{kept.length === 1 ? "1 rewrite was" : `${kept.length} rewrites were`} rejected to stay truthful</summary>
                {kept.map((c) => <div className="change" key={c.id}><span className="small muted">{c.where}</span><span>Your wording was kept. {c.reason && <span className="muted">Reason: {c.reason.replace(/\.$/, "")}.</span>}</span></div>)}
              </details>
            )}
          </div>
          <div className="stack wide-gap">
            {k && (
              <div className="stack tight">
                <h3>{k.present.length} of {k.present.length + k.absent.length} job keywords covered</h3>
                <div className="chips">{k.present.map((x) => <span className="chip have" key={x}><Check size={13} />{x}</span>)}</div>
                {k.absent.length > 0 && <><p className="small muted">Not added, because your resume does not show them:</p><div className="chips">{k.absent.map((x) => <span className="chip lack" key={x}>{x}</span>)}</div></>}
              </div>
            )}
            {checks.length > 0 && (
              <div className="stack tight">
                <h3>ATS check</h3>
                <ul className="checks">{checks.map(([ok, t]) => <li key={t}>{ok ? <Check size={15} className="ok" aria-label="Passed" /> : <Minus size={15} className="not" aria-label="Needs a look" />}{t}</li>)}</ul>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function LetterView({ doc, redo, working }: { doc: Doc; redo: () => void; working: boolean }) {
  const c = doc.content;
  const body = (c.paragraphs ?? []).join("\n\n");
  const [edit, setEdit] = useState(false);
  const [text, setText] = useState(body);
  useEffect(() => setText(body), [doc.id]);
  const save = useAction(() => api(`/documents/${doc.id}/letter`, { method: "PUT", body: { greeting: c.greeting, paragraphs: text.split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean) } }), { done: "Cover letter saved as a new version.", onSuccess: () => setEdit(false) });
  const removed = doc.report.edited ? 0 : (doc.report.removed?.length ?? 0);
  return (
    <div className="stack">
      <DocActions doc={doc} redo={redo} working={working}>
        <Button onClick={() => { setEdit(!edit); setText(body); }}>{edit ? "Cancel" : "Edit"}</Button>
        <CopyButton text={[c.greeting, body, `Sincerely,\n${c.contact?.name ?? ""}`].join("\n\n")} />
      </DocActions>
      {removed > 0 && <Note>{removed === 1 ? "1 sentence was" : `${removed} sentences were`} removed from the draft because your resume did not support {removed === 1 ? "it" : "them"}.</Note>}
      {edit ? (
        <>
          <Field label="Letter" hint="Leave a blank line between paragraphs."><textarea rows={16} value={text} onChange={(e) => setText(e.target.value)} /></Field>
          <div><Button className="primary" busy={save.isPending} disabled={!text.trim()} onClick={() => save.mutate()}>Save letter</Button></div>
        </>
      ) : (
        <article className="paper stack">
          <p>{c.date}</p><p>Re: {c.job_title}, {c.company}</p><p>{c.greeting}</p>
          {c.paragraphs?.map((p, i) => <p key={i}>{p}</p>)}
          <p>Sincerely,<br />{c.contact?.name}</p>
        </article>
      )}
    </div>
  );
}

function Outreach({ data }: { data: { connection_note: string; recruiter_message: string } }) {
  const notes = ([["Connection request", data.connection_note], ["Message to a recruiter", data.recruiter_message]] as const).filter(([, t]) => t);
  if (!notes.length) return null;
  return (
    <div className="stack">
      <h3>LinkedIn messages to send yourself</h3>
      {notes.map(([label, t]) => <div key={label} className="stack tight"><div className="row between"><span className="label">{label}</span><CopyButton text={t} /></div><p className="prose letter">{t}</p></div>)}
      <p className="small muted">LinkedIn does not let apps like this one send messages, so send these from your own account.</p>
    </div>
  );
}
