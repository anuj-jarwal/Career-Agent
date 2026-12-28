import { useQuery } from "@tanstack/react-query";
import { Download, ExternalLink, FileText, Mail as MailIcon, Send, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type App, type Dashboard, type JobRow, type Mail, type Person } from "../api";
import { Button, CopyButton, ExtLink, Field, Note, bareUrl, moment, safeUrl, useAction } from "../ui";

/** Someone the job post names, with only the details printed next to the name. */
export const PersonLine = ({ p }: { p: Person }) => (
  <div>{p.name}{p.role && `, ${p.role}`}{p.email && <><br />{p.email}</>}{p.phone && <><br />{p.phone}</>}{safeUrl(p.linkedin) && <><br /><ExtLink href={p.linkedin}>LinkedIn profile</ExtLink></>}</div>
);

/** Where to apply, in words, with the evidence for any email address. */
export function HowToApply({ app }: { app: App }) {
  const g = app.guide;
  return (
    <div className="stack">
      <dl className="facts">
        <dt>Apply through</dt>
        <dd>{g.via}{safeUrl(g.url) && <><br /><ExtLink href={g.url}>{bareUrl(g.url)}</ExtLink></>}</dd>
        <dt>LinkedIn</dt>
        <dd>{g.linkedin ? "Yes, you can apply on LinkedIn." : "Not through this listing."}</dd>
        <dt>Email</dt>
        <dd>
          {g.email ? (
            <>Yes, to <strong>{g.email.email}</strong>. Found in the {g.email.found_in}{safeUrl(g.email.url) && <> (<ExtLink href={g.email.url}>source</ExtLink>)</>}, and the domain accepts mail.</>
          ) : "No verified recruitment address was found, so none is offered."}
        </dd>
        {g.people.length > 0 && <><dt>Named contact</dt><dd>{g.people.map((p) => <PersonLine key={p.name} p={p} />)}<span className="muted small">Named in the job post</span></dd></>}
        {g.email && <><dt>Include</dt><dd>{g.include.join(", ")}</dd></>}
      </dl>
      {g.instructions.length > 0 && <Note><strong>The job post says:</strong> {g.instructions.map((i) => `“${i}”`).join(" ")}</Note>}
      {!!g.still_needed?.length && <Note tone="warn"><strong>The post also asks for {g.still_needed.join(", ")}.</strong> The agent will not make this up. Add it to the email or form yourself.</Note>}
      {g.warnings.map((w) => <Note key={w} tone="warn">{w}</Note>)}
    </div>
  );
}

export function EmailCard({ mail }: { mail: Mail }) {
  const saved = { to_email: mail.to_email, subject: mail.subject, body: mail.body };
  const [edit, setEdit] = useState(false);
  const [f, setF] = useState(saved);
  const [read, setRead] = useState(false);
  // Any change to the email needs a fresh confirmation.
  useEffect(() => { setF(saved); setRead(false); }, [mail.hash, mail.to_email, mail.subject, mail.body]);
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard") });
  const save = useAction(() => api(`/messages/${mail.id}`, { method: "PUT", body: f }), { done: "Changes saved.", onSuccess: () => setEdit(false) });
  const send = useAction(() => api(`/messages/${mail.id}/send`, { body: { hash: mail.hash } }), { done: `Sent to ${mail.to_email}.` });
  const mark = useAction(() => api(`/messages/${mail.id}/mark-sent`, { method: "POST" }), { done: "Marked as sent." });
  const drop = useAction(() => api(`/messages/${mail.id}/decline`, { method: "POST" }), { done: "Email discarded." });

  if (mail.state === "sent") return <Note tone="good"><strong>Sent to {mail.to_email}</strong> on {moment(mail.sent_at)}.</Note>;
  if (mail.state === "declined") return <Note>This email was discarded and not sent.</Note>;
  if (edit)
    return (
      <div className="stack">
        <Field label="To" hint={mail.to_email ? undefined : "Leave this empty if you only want to copy the email."}><input type="email" value={f.to_email} onChange={(e) => setF({ ...f, to_email: e.target.value })} /></Field>
        <Field label="Subject"><input value={f.subject} onChange={(e) => setF({ ...f, subject: e.target.value })} /></Field>
        <Field label="Message"><textarea rows={14} value={f.body} onChange={(e) => setF({ ...f, body: e.target.value })} /></Field>
        <div className="row">
          <Button className="primary" busy={save.isPending} onClick={() => save.mutate()}>Save changes</Button>
          <Button onClick={() => { setEdit(false); setF(saved); }}>Cancel</Button>
        </div>
      </div>
    );
  return (
    <div className="stack">
      {mail.error && <Note tone="bad">{mail.error}</Note>}
      <dl className="facts">
        <dt>To</dt>
        <dd>{mail.to_email || <span className="muted">Empty, because no verified HR address was found for this job</span>}{mail.to_email && mail.evidence.found_in && <span className="muted small"> ({mail.evidence.found_in === "entered by you" ? "entered by you" : `found in the ${mail.evidence.found_in}`})</span>}</dd>
        <dt>Subject</dt><dd>{mail.subject}</dd>
        <dt>Attached</dt><dd>{mail.attachments.length ? mail.attachments.map((a, i) => <span key={a.id}>{i > 0 && ", "}<a href={`/api/documents/${a.id}/pdf`}>{a.name}</a></span>) : "Nothing"}</dd>
      </dl>
      <div className="prose pre letter">{mail.body}</div>
      <div className="row"><CopyButton text={mail.subject} label="Copy subject" /><CopyButton text={mail.body} label="Copy email" /></div>
      {!mail.to_email ? (
        <>
          <p className="small muted">The agent never guesses an address. If you know the right one, add it. You can also paste this text into the employer's form or your own mail.</p>
          <div className="row">
            <Button className="primary" onClick={() => setEdit(true)}>Add a recipient or edit</Button>
            <a className="btn" href={`/api/messages/${mail.id}/eml`}><MailIcon size={15} />Open in my mail app</a>
          </div>
        </>
      ) : dash.data?.ready.gmail ? (
        <>
          <label className="check"><input type="checkbox" checked={read} onChange={(e) => setRead(e.target.checked)} /><span>I have read this email and want to send it to {mail.to_email}</span></label>
          <div className="row">
            <Button className="primary" icon={<Send size={15} />} disabled={!read || !mail.hash} busy={send.isPending} onClick={() => send.mutate()}>Approve and send</Button>
            <Button onClick={() => setEdit(true)}>Edit</Button>
            {mail.state === "uncertain" && <Button busy={mark.isPending} onClick={() => mark.mutate()}>It was sent</Button>}
            <Button className="danger" busy={drop.isPending} onClick={() => drop.mutate()}>Discard</Button>
          </div>
        </>
      ) : (
        <>
          <p className="small muted">Gmail is not connected, so the app cannot send this. <Link to="/settings">Connect Gmail</Link>, or open the draft in your own mail app with the files already attached.</p>
          <div className="row">
            <a className="btn primary" href={`/api/messages/${mail.id}/eml`}><MailIcon size={15} />Open in my mail app</a>
            <Button className="small" onClick={() => setEdit(true)}>Edit</Button>
            <Button className="small" busy={mark.isPending} onClick={() => mark.mutate()}>I sent it</Button>
            <Button className="small danger" busy={drop.isPending} onClick={() => drop.mutate()}>Discard</Button>
          </div>
        </>
      )}
    </div>
  );
}

export function PortalCard({ app, job }: { app: App; job: JobRow }) {
  const decide = useAction((action: "approve" | "submitted" | "decline") => api(`/applications/${app.id}/decision`, { body: { action } }));
  const [answers, setAnswers] = useState(app.answers);
  const dirty = JSON.stringify(answers) !== JSON.stringify(app.answers);
  const save = useAction(() => api(`/applications/${app.id}/answers`, { method: "PUT", body: { answers } }), { done: "Answers saved." });
  if (app.state === "submitted") return <Note tone="good"><strong>Applied</strong> on {moment(app.submitted_at)}.</Note>;
  if (app.state === "declined") return <Note>You decided not to apply for this job.</Note>;
  return (
    <div className="stack">
      <div className="stack tight">
        <span className="label">1. Take your documents</span>
        <div className="row">
          {job.resume_id && <a className="btn small" href={`/api/documents/${job.resume_id}/pdf`}><Download size={15} />Resume PDF</a>}
          {job.resume_id && <a className="btn small" href={`/api/documents/${job.resume_id}/docx`}><FileText size={15} />Resume DOCX</a>}
          {job.cover_letter_id && <a className="btn small" href={`/api/documents/${job.cover_letter_id}/pdf`}><Download size={15} />Cover letter PDF</a>}
        </div>
      </div>
      <details>
        <summary className="label">2. Copy answers to common form questions</summary>
        <div className="stack tight" style={{ marginTop: 12 }}>
          {answers.map((a, i) => (
            <div key={a.question} className="answer">
              <Field label={a.question}><input value={a.answer} placeholder="Not set" onChange={(e) => setAnswers(answers.map((x, k) => (k === i ? { ...x, answer: e.target.value } : x)))} /></Field>
              <CopyButton text={a.answer} />
            </div>
          ))}
          {dirty && <div><Button className="small" busy={save.isPending} onClick={() => save.mutate()}>Save answers</Button></div>}
          <p className="small muted">These come only from your profile and preferences. Blank ones are left for you.</p>
        </div>
      </details>
      <div className="stack tight">
        <span className="label">3. Submit on the employer's page</span>
        <div className="row">
          {safeUrl(app.guide.url) && (
            <a className="btn primary" href={app.guide.url} target="_blank" rel="noopener noreferrer" onClick={() => app.state === "pending" && decide.mutate("approve")}>
              {app.state === "pending" ? "Approve and open the application" : "Open the application"}<ExternalLink size={15} />
            </a>
          )}
          <Button busy={decide.isPending} icon={<ShieldCheck size={15} />} onClick={() => decide.mutate("submitted")}>I submitted it</Button>
          <Button className="danger" busy={decide.isPending} onClick={() => decide.mutate("decline")}>Not interested</Button>
        </div>
        <p className="small muted">You press submit on the employer's page yourself. Come back and choose “I submitted it” so the agent can track it.</p>
      </div>
    </div>
  );
}

/** Both routes for one job, the recommended one first. */
export function ApplicationPanel({ app, job }: { app: App; job: JobRow }) {
  const byEmail = app.guide.recommended === "email";
  const portal = <div className="stack" key="portal"><h3>{byEmail ? "Or apply on the website" : "Recommended: apply on the website"}</h3><PortalCard app={app} job={job} /></div>;
  const email = app.messages.filter((m) => m.kind === "application").map((m) => (
    m.to_email
      ? <div className="stack" key={m.id}><h3>{byEmail ? "Recommended: apply by email" : "Or apply by email"}</h3><EmailCard mail={m} /></div>
      : <p key={m.id} className="muted">An application email is written too, but no verified HR address is published. <Link to={`/jobs/${job.id}?tab=email`}>Read, edit or copy it</Link></p>
  ));
  return <div className="stack wide-gap">{byEmail ? [...email, portal] : [portal, ...email]}</div>;
}
