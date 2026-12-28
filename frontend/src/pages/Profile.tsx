import { useQuery } from "@tanstack/react-query";
import { FileText, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { isActive, useRun } from "../App";
import { api, type Analysis, type Bullet, type ProfileData, type ProfileInfo } from "../api";
import { RunPanel } from "../components/RunPanel";
import { Button, DropFile, Empty, Failed, Field, Head, Loading, Note, Panel, TagInput, day, useAction } from "../ui";

export function Profile() {
  const q = useQuery({ queryKey: ["profile"], queryFn: () => api<ProfileInfo>("/profile") });
  const run = useRun();
  const upload = useAction((file: File) => api("/resume", { file }), { done: "Resume received. The agent is reading it now." });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const { resume, analysed, profile, analysis, edited } = q.data;
  const reading = isActive(run.data) && run.data?.kind === "profile";
  return (
    <>
      <Head title="Profile">What the agent knows about you. Every tailored resume, letter and email draws only on this page.</Head>
      <Panel title="Resume" actions={resume && <a className="btn small" href="/api/resume/file"><FileText size={15} />{resume.filename}</a>}>
        {resume && <p className="muted">Uploaded {day(resume.uploaded_at)}. A new upload replaces it for future jobs; documents already made stay as they are.</p>}
        <DropFile accept=".pdf,.docx" busy={upload.isPending || reading} onFile={(f) => upload.mutate(f)}>
          <strong>{resume ? "Upload a newer resume" : "Drop your resume here"}</strong>
          <span className="muted small">PDF or DOCX, up to 10 MB. Scanned images cannot be read.</span>
        </DropFile>
      </Panel>
      {run.data?.kind === "profile" && run.data.status !== "completed" && <RunPanel run={run.data} />}
      {resume && !analysed && !reading && run.data?.status !== "failed" && <Note tone="warn">This resume has not been analysed yet.</Note>}
      {analysis && !!(analysis.strengths?.length || analysis.improvements?.length || analysis.left_out?.length) && <Review a={analysis} />}
      {profile ? <Editor key={`${resume?.filename}:${resume?.uploaded_at}:${analysed}`} initial={profile} edited={edited} /> : !resume && <Panel><Empty title="No profile yet">Upload your resume and the agent will fill this in.</Empty></Panel>}
    </>
  );
}

function Review({ a }: { a: Analysis }) {
  const groups: [string, string[] | undefined][] = [["Strengths", a.strengths], ["Weaknesses", a.weaknesses], ["Improvements to make", a.improvements]];
  return (
    <Panel title="Resume review">
      {!!a.left_out?.length && <Note tone="warn"><strong>Not found in your resume text, so left out of the profile:</strong> {a.left_out.join("; ")}</Note>}
      <div className="two">
        {groups.filter(([, v]) => v?.length).map(([title, items]) => <div key={title} className="stack tight"><h3>{title}</h3><ul>{items!.map((x) => <li key={x}>{x}</li>)}</ul></div>)}
        {!!a.missing_skills?.length && (
          <div className="stack tight">
            <h3>Skills often asked for that your resume lacks</h3>
            <div className="chips">{a.missing_skills.map((s) => <span className="chip lack" key={s}>{s}</span>)}</div>
            <p className="small muted">Add these to your resume only if you really have them.</p>
          </div>
        )}
      </div>
    </Panel>
  );
}

const lines = (b: Bullet[]) => b.map((x) => x.text).join("\n");
/** Keeps the id of every line that did not change, so earlier edits still point at the right one. */
function toBullets(text: string, before: Bullet[], prefix: string): Bullet[] {
  const used = new Set(before.map((b) => b.id));
  const free = () => { let n = 0; while (used.has(`${prefix}b${n}`)) n++; used.add(`${prefix}b${n}`); return `${prefix}b${n}`; };
  const rows = text.split("\n").map((t) => t.trim()).filter(Boolean);
  if (rows.length === before.length) return rows.map((text, i) => ({ id: before[i].id, text }));
  const taken = new Set<string>();
  return rows.map((text) => {
    const id = before.find((b) => b.text === text && !taken.has(b.id))?.id ?? free();
    taken.add(id);
    return { id, text };
  });
}
const nextId = (items: { id: string }[], prefix: string) => { let n = 0; while (items.some((x) => x.id === `${prefix}${n}`)) n++; return `${prefix}${n}`; };

function Editor({ initial, edited }: { initial: ProfileData; edited: boolean }) {
  const start = () => ({ ...initial, experience: initial.experience.map((x) => (x.current && !x.end ? { ...x, end: "Present" } : x)) });
  const [p, setP] = useState(start);
  const [dirty, setDirty] = useState(false);
  useEffect(() => { if (!dirty) setP(start()); }, [initial]);
  const set = (patch: Partial<ProfileData>) => { setP({ ...p, ...patch }); setDirty(true); };
  const contact = (patch: Partial<ProfileData["contact"]>) => set({ contact: { ...p.contact, ...patch } });
  const at = <K extends "skills" | "experience" | "projects" | "education" | "certifications">(key: K, i: number, patch: Partial<ProfileData[K][number]>) =>
    set({ [key]: (p[key] as object[]).map((x, k) => (k === i ? { ...x, ...patch } : x)) } as Partial<ProfileData>);
  const drop = (key: "skills" | "experience" | "projects" | "education" | "certifications", i: number) => set({ [key]: (p[key] as object[]).filter((_, k) => k !== i) } as Partial<ProfileData>);
  const save = useAction(() => api("/profile", { method: "PUT", body: p }), { done: "Profile saved. New documents will use it.", onSuccess: () => setDirty(false) });
  const Remove = ({ what, onClick }: { what: string; onClick: () => void }) => <Button className="quiet small danger" icon={<Trash2 size={14} />} onClick={onClick}>Remove {what}</Button>;
  return (
    <form className="stack profile-form" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Panel title="Your details" actions={edited && <span className="small muted">Includes your corrections</span>}>
        <p className="muted small">Check this once. Correct anything the agent misread; whatever you save here counts as true.</p>
        <div className="two">
          <Field label="Name"><input value={p.contact.name} onChange={(e) => contact({ name: e.target.value })} /></Field>
          <Field label="Current role"><input value={p.current_role} onChange={(e) => set({ current_role: e.target.value })} /></Field>
          <Field label="Email"><input type="email" value={p.contact.email} onChange={(e) => contact({ email: e.target.value })} /></Field>
          <Field label="Phone"><input value={p.contact.phone} onChange={(e) => contact({ phone: e.target.value })} /></Field>
          <Field label="Location"><input value={p.contact.location} onChange={(e) => contact({ location: e.target.value })} /></Field>
          <Field label="Total years of experience" hint="Counted from your job dates, without overlaps"><input type="number" min={0} max={60} step={0.1} value={p.total_years} onChange={(e) => set({ total_years: Number(e.target.value) })} /></Field>
        </div>
        <TagInput label="Links" value={p.contact.links} onChange={(links) => contact({ links })} placeholder="https://github.com/you" />
        <Field label="Summary"><textarea rows={3} value={p.summary} onChange={(e) => set({ summary: e.target.value })} /></Field>
      </Panel>
      <Panel title="Skills" actions={<Button className="small" icon={<Plus size={14} />} onClick={() => set({ skills: [...p.skills, { category: "", items: [] }] })}>Add group</Button>}>
        {p.skills.map((g, i) => (
          <div key={i} className="group">
            <div className="row between"><input aria-label="Group name" className="auto" value={g.category} placeholder="Group name" onChange={(e) => at("skills", i, { category: e.target.value })} /><Remove what="group" onClick={() => drop("skills", i)} /></div>
            <TagInput label={`Skills in ${g.category || "this group"}`} value={g.items} onChange={(items) => at("skills", i, { items })} />
          </div>
        ))}
      </Panel>
      <Panel title="Experience" actions={<Button className="small" icon={<Plus size={14} />} onClick={() => set({ experience: [{ id: nextId(p.experience, "x"), title: "", company: "", location: "", start: "", end: "", current: false, bullets: [], technologies: [] }, ...p.experience] })}>Add role</Button>}>
        {p.experience.map((x, i) => (
          <div key={x.id} className="group">
            <div className="two">
              <Field label="Job title"><input value={x.title} onChange={(e) => at("experience", i, { title: e.target.value })} /></Field>
              <Field label="Employer"><input value={x.company} onChange={(e) => at("experience", i, { company: e.target.value })} /></Field>
              <Field label="From"><input value={x.start} placeholder="Mar 2023" onChange={(e) => at("experience", i, { start: e.target.value })} /></Field>
              <Field label="To"><input value={x.end} placeholder="Present" onChange={(e) => at("experience", i, { end: e.target.value, current: /present|current/i.test(e.target.value) })} /></Field>
            </div>
            <Lines label="What you did (one point per line)" bullets={x.bullets} prefix={x.id} onChange={(bullets) => at("experience", i, { bullets })} />
            <TagInput label="Tools used" value={x.technologies} onChange={(technologies) => at("experience", i, { technologies })} />
            <div><Remove what="role" onClick={() => drop("experience", i)} /></div>
          </div>
        ))}
      </Panel>
      <Panel title="Projects" actions={<Button className="small" icon={<Plus size={14} />} onClick={() => set({ projects: [...p.projects, { id: nextId(p.projects, "p"), name: "", description: "", bullets: [], technologies: [] }] })}>Add project</Button>}>
        {!p.projects.length && <p className="muted">None listed.</p>}
        {p.projects.map((x, i) => (
          <div key={x.id} className="group">
            <Field label="Name"><input value={x.name} onChange={(e) => at("projects", i, { name: e.target.value })} /></Field>
            <Field label="Description"><textarea rows={2} value={x.description} onChange={(e) => at("projects", i, { description: e.target.value })} /></Field>
            <Lines label="Details (one point per line)" bullets={x.bullets} prefix={x.id} onChange={(bullets) => at("projects", i, { bullets })} />
            <TagInput label="Tools used" value={x.technologies} onChange={(technologies) => at("projects", i, { technologies })} />
            <div><Remove what="project" onClick={() => drop("projects", i)} /></div>
          </div>
        ))}
      </Panel>
      <Panel title="Education" actions={<Button className="small" icon={<Plus size={14} />} onClick={() => set({ education: [...p.education, { degree: "", institution: "", year: "", details: "" }] })}>Add</Button>}>
        {p.education.map((x, i) => (
          <div key={i} className="group"><div className="two">
            <Field label="Degree"><input value={x.degree} onChange={(e) => at("education", i, { degree: e.target.value })} /></Field>
            <Field label="Institution"><input value={x.institution} onChange={(e) => at("education", i, { institution: e.target.value })} /></Field>
            <Field label="Year"><input value={x.year} onChange={(e) => at("education", i, { year: e.target.value })} /></Field>
          </div><div><Remove what="entry" onClick={() => drop("education", i)} /></div></div>
        ))}
      </Panel>
      <Panel title="Certifications, achievements and languages" actions={<Button className="small" icon={<Plus size={14} />} onClick={() => set({ certifications: [...p.certifications, { name: "", issuer: "", year: "" }] })}>Add certification</Button>}>
        {p.certifications.map((x, i) => (
          <div key={i} className="group"><div className="two">
            <Field label="Certification"><input value={x.name} onChange={(e) => at("certifications", i, { name: e.target.value })} /></Field>
            <Field label="Issued by"><input value={x.issuer} onChange={(e) => at("certifications", i, { issuer: e.target.value })} /></Field>
            <Field label="Year"><input value={x.year} onChange={(e) => at("certifications", i, { year: e.target.value })} /></Field>
          </div><div><Remove what="certification" onClick={() => drop("certifications", i)} /></div></div>
        ))}
        <Field label="Achievements (one per line)"><textarea rows={3} value={p.achievements.join("\n")} onChange={(e) => set({ achievements: e.target.value.split("\n") })} /></Field>
        <TagInput label="Languages" value={p.languages} onChange={(languages) => set({ languages })} />
      </Panel>
      <div className={`savebar ${dirty ? "stuck" : ""}`}>
        <Button type="submit" className="primary" busy={save.isPending} disabled={!dirty}>Save profile</Button>
        {dirty && <><Button onClick={() => { setP(start()); setDirty(false); }}>Undo changes</Button><span className="small muted">You have unsaved changes</span></>}
      </div>
    </form>
  );
}

/** A text box holding one bullet per line. Local text lets the user type blank lines freely. */
function Lines({ label, bullets, prefix, onChange }: { label: string; bullets: Bullet[]; prefix: string; onChange: (b: Bullet[]) => void }) {
  const [text, setText] = useState(lines(bullets));
  return <Field label={label}><textarea rows={Math.min(9, Math.max(3, bullets.length + 2))} value={text} onChange={(e) => { setText(e.target.value); onChange(toBullets(e.target.value, bullets, prefix)); }} /></Field>;
}
