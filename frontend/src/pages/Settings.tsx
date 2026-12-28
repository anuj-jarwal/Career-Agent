import { useQuery } from "@tanstack/react-query";
import { CircleCheck } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { api, type Integrations, type MongoState } from "../api";
import { Button, CopyButton, Failed, Field, Head, Loading, Note, Panel, moment, useAction } from "../ui";

type Creds = Integrations["credentials"];
const RESULT: Record<string, [("good" | "warn" | "bad"), string]> = {
  connected: ["good", "is connected."], cancelled: ["warn", "was not connected, because the sign-in was cancelled."],
  failed: ["bad", "could not be connected. The reason is in the audit log on the Activity page."],
};
const NAME = { google: "Gmail", linkedin: "LinkedIn" } as const;

export function SettingsPage() {
  const [params, setParams] = useSearchParams();
  const q = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integrations>("/integrations"), refetchInterval: (s) => (s.state.data?.mongodb.configured ? 5000 : false) });
  if (q.isPending) return <Loading />;
  if (q.error) return <Failed error={q.error} retry={() => q.refetch()} />;
  const { credentials: c, models, google, linkedin, mongodb } = q.data;
  const returned = (["google", "linkedin"] as const).flatMap((p) => { const r = RESULT[params.get(p) ?? ""]; return r ? [{ p, r }] : []; });
  return (
    <>
      <Head title="Settings">Keys saved here are encrypted, are never shown again, and are used instead of the ones in backend/.env.</Head>
      {returned.map(({ p, r }) => <Note key={p} tone={r[0]}><strong>{NAME[p]}</strong> {r[1]} <Button className="quiet small" onClick={() => setParams({}, { replace: true })}>Dismiss</Button></Note>)}
      <Nvidia c={c} models={models} />
      <Mongo state={mongodb} />
      <Connection provider="google" state={google} c={c} fields={[["google_client_id", "Client ID"], ["google_client_secret", "Client secret"]]}
        what="Sends the emails you approve, finds replies to your applications, and reads job alert emails from LinkedIn, Indeed, Naukri and others.">
        <li>Open the <a href="https://console.cloud.google.com/" target="_blank" rel="noopener noreferrer">Google Cloud console</a> and create a project.</li>
        <li>In the API library, turn on the <a href="https://console.cloud.google.com/apis/library/gmail.googleapis.com" target="_blank" rel="noopener noreferrer">Gmail API</a>.</li>
        <li>Set up the consent screen as External, and add your own address as a test user.</li>
        <li>Create an OAuth client of type Web application with this redirect address:</li>
      </Connection>
      <Panel title="More job sources">
        <p className="muted small">Optional. These cover listings from sites that do not allow direct searching. Adzuna and Jooble keys are free. JSearch is the one paid source, kept because it brings Naukri posts.</p>
        <Keys c={c} fields={[["rapidapi_key", "JSearch key (RapidAPI)"]]} link="https://rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch" linkText="Get a JSearch key" note="Naukri posts, plus LinkedIn, Indeed and Glassdoor copies, from Google for Jobs. Paid past a small free monthly allowance" />
        <Keys c={c} fields={[["adzuna_app_id", "Adzuna app ID"], ["adzuna_app_key", "Adzuna app key"]]} link="https://developer.adzuna.com/" linkText="Get a free Adzuna key" note="Strong coverage of India, the UK and the US" />
        <Keys c={c} fields={[["jooble_api_key", "Jooble key"]]} link="https://jooble.org/api/about" linkText="Get a free Jooble key" note="Collects jobs from local job portals, including Indian ones" />
      </Panel>
      <Panel title="Employer websites">
        <p className="muted small">Optional. Employers' official sites are read from their own job posts and boards. Wikidata knows many more, but it answers only apps that give a contact. What you enter here is sent to Wikimedia with each lookup, and nowhere else.</p>
        <Keys c={c} fields={[["wikimedia_contact", "Contact for Wikidata (email or web page)"]]} link="https://w.wiki/4wJS" linkText="Wikimedia's policy" note="Finds more career pages and published HR addresses" />
      </Panel>
      <Connection provider="linkedin" state={linkedin} c={c} fields={[["linkedin_client_id", "Client ID"], ["linkedin_client_secret", "Client secret"]]}
        what="Confirms your name, email and photo. That is all LinkedIn shares with apps; the LinkedIn page covers profile comparison and saved jobs without this.">
        <li>Create an app on <a href="https://www.linkedin.com/developers/apps" target="_blank" rel="noopener noreferrer">LinkedIn Developers</a>. It asks for a company page; any page you manage works.</li>
        <li>Under Products, add “Sign In with LinkedIn using OpenID Connect”.</li>
        <li>Under Auth, add this redirect address:</li>
      </Connection>
      <Password />
    </>
  );
}

function Nvidia({ c, models }: { c: Creds; models: Integrations["models"] }) {
  const test = useAction(() => api("/integrations/nvidia/test", { method: "POST" }), { done: "NVIDIA answered. The key works." });
  return (
    <Panel title="NVIDIA AI" actions={<Button className="small" busy={test.isPending} disabled={!c.nvidia_api_key.set} onClick={() => test.mutate()}>Test connection</Button>}>
      <Keys c={c} fields={[["nvidia_api_key", "API key"]]} link="https://build.nvidia.com/settings/api-keys" linkText="Manage NVIDIA keys" />
      <p className="muted small">Models: {models.strong} for writing and judging, {models.fast} for quick reading. Your resume text is sent to NVIDIA to do this work, without your email, phone or links.</p>
    </Panel>
  );
}

const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
type Compared = { name: string; here: number; there: number; different: number }[];

function Mongo({ state: m }: { state: MongoState }) {
  const check = useAction(() => api<{ collections: Compared }>("/integrations/mongodb/check", { method: "POST" }));
  const got = check.data?.collections;
  const wrong = got?.filter((c) => c.different) ?? [];
  if (!m.configured)
    return (
      <Panel title="MongoDB">
        <p>Keeps a complete copy of your jobs, applications and documents in your own MongoDB database, and lets you restore it on another computer.</p>
        <ol>
          <li>In <a href="https://cloud.mongodb.com/" target="_blank" rel="noopener noreferrer">MongoDB Atlas</a>, create a cluster. The free one is enough.</li>
          <li>Under Database Access, add a user with a password and the role “Read and write to any database”.</li>
          <li>Under Network Access, add your current IP address.</li>
          <li>On the cluster, choose Connect, then Drivers, and copy the connection string.</li>
          <li>Run this in the app's folder, paste the connection string, and restart the app:</li>
        </ol>
        <div className="row"><code>.\mongodb connect</code><CopyButton text=".\mongodb connect" /></div>
        <p className="muted small">The connection string holds a password, so it is saved in backend/.env and is never shown here.{m.meaning.key && " Your model API key is set already. It turns on search by meaning once the database is connected."}</p>
      </Panel>
    );
  return (
    <Panel title="MongoDB" actions={<Button className="small" busy={check.isPending} disabled={m.state === "connecting"} onClick={() => check.mutate()}>Check the copy</Button>}>
      {m.state === "ok" ? <p><CircleCheck size={16} className="ok inline" /> Connected to {m.host}, database {m.database}. {m.waiting ? `${count(m.waiting, "change")} on the way.` : m.last_copy ? `Up to date. Last change copied ${moment(m.last_copy)}.` : "Up to date."}</p>
        : m.error ? <Note tone={m.state === "blocked" ? "bad" : "warn"}><strong>Not copying.</strong> {m.error}{m.waiting > 0 && ` ${count(m.waiting, "change")} kept here until it works.`}</Note>
        : <p className="muted">Connecting to {m.host}.</p>}
      {got && (wrong.length ? <Note tone="bad">{wrong.map((c) => `${c.name}: ${c.different} different`).join(", ")}. Run .\mongodb sync to repair the copy.</Note>
        : <Note tone="good"><strong>Both sides are identical.</strong> {got.reduce((n, c) => n + c.there, 0)} records in {got.length} collections were compared.</Note>)}
      <p className="muted small">Your keys, tokens and sign-in sessions are never copied. {m.meaning.error ? `${m.meaning.error}${m.meaning.left ? ` ${count(m.meaning.left, "job")} still to be added to search by meaning.` : ""}` : (m.meaning.key ? "Search by meaning is on. Job posts and your search words are sent to MongoDB's model service, and your resume is not." : "Add VOYAGE_API_KEY to backend/.env to search jobs by meaning.")}</p>
    </Panel>
  );
}

function Keys({ c, fields, link, linkText, note }: { c: Creds; fields: [string, string][]; link?: string; linkText?: string; note?: string }) {
  const saved = fields.every(([n]) => c[n]?.set);
  const [edit, setEdit] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const close = () => { setEdit(false); setValues({}); };
  const save = useAction((body: Record<string, string>) => api("/integrations/credentials", { method: "PUT", body }), { done: "Saved.", onSuccess: close });
  const open = edit || !saved;
  const own = fields.some(([n]) => c[n]?.set && c[n].from === "settings");
  const submit = (e: FormEvent) => { e.preventDefault(); save.mutate(Object.fromEntries(Object.entries(values).filter(([, v]) => v.trim()))); };
  return (
    <form className="group" onSubmit={submit} autoComplete="off">
      {note && <div className="row between"><span className="small muted">{note}</span>{link && <a className="small" href={link} target="_blank" rel="noopener noreferrer">{linkText}</a>}</div>}
      {open ? (
        <>
          <div className="two">{fields.map(([n, label]) => <Field key={n} label={label}><input type={n === "wikimedia_contact" ? "text" : "password"} autoComplete="new-password" spellCheck={false} value={values[n] ?? ""} placeholder={c[n]?.set ? "Saved. Type to replace." : ""} onChange={(e) => setValues({ ...values, [n]: e.target.value })} /></Field>)}</div>
          <div className="row"><Button type="submit" className={saved ? "primary" : ""} busy={save.isPending} disabled={!Object.values(values).some((v) => v.trim())}>Save</Button>{edit && <Button onClick={close}>Cancel</Button>}{!note && link && <a className="small" href={link} target="_blank" rel="noopener noreferrer">{linkText}</a>}</div>
        </>
      ) : (
        <div className="row between">
          <span className="row"><CircleCheck size={16} className="ok" />{fields.map(([n, label]) => `${label} ${c[n].from === "settings" ? "saved here, encrypted" : "set in backend/.env"}`).join(". ")}</span>
          <span className="row"><Button className="small" onClick={() => setEdit(true)}>Replace</Button>{!note && link && <a className="small" href={link} target="_blank" rel="noopener noreferrer">{linkText}</a>}{own && <Button className="small danger" busy={save.isPending} onClick={() => save.mutate(Object.fromEntries(fields.map(([n]) => [n, ""])))}>Remove</Button>}</span>
        </div>
      )}
    </form>
  );
}

function Connection({ provider, state, c, fields, what, children }: { provider: "google" | "linkedin"; state: Integrations["google"]; c: Creds; fields: [string, string][]; what: string; children: ReactNode }) {
  const connect = useAction(() => api<{ url: string }>(`/integrations/${provider}/connect`, { method: "POST" }), { onSuccess: ({ url }) => window.location.assign(url) });
  const leave = useAction(() => api(`/integrations/${provider}/disconnect`, { method: "POST" }), { done: `${NAME[provider]} disconnected.` });
  const steps = (
    <div className="stack">
      <ol>{children}</ol>
      <div className="row"><code>{state.redirect_uri}</code><CopyButton text={state.redirect_uri} /></div>
      <p>Then paste the client ID and secret here.</p>
      <Keys c={c} fields={fields} />
    </div>
  );
  return (
    <Panel title={NAME[provider]} actions={state.connected
      ? <Button className="small danger" busy={leave.isPending} onClick={() => leave.mutate()}>Disconnect</Button>
      : state.configured && <Button className="small primary" busy={connect.isPending} onClick={() => connect.mutate()}>Connect {NAME[provider]}</Button>}>
      <p>{state.connected ? <><CircleCheck size={16} className="ok inline" /> Connected{state.account && ` as ${state.account}`}.</> : what}</p>
      {!state.connected && (state.configured ? <details><summary>Setup details</summary><div className="gap-top">{steps}</div></details> : <><p className="muted small">One-time setup, because each person needs their own access from {provider === "google" ? "Google" : "LinkedIn"}:</p>{steps}</>)}
    </Panel>
  );
}

function Password() {
  const [f, setF] = useState({ current: "", new: "" });
  const save = useAction(() => api("/auth/password", { body: f }), { done: "Password changed. Other sessions were signed out.", onSuccess: () => setF({ current: "", new: "" }) });
  return (
    <Panel title="Password">
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div className="two">
          <Field label="Current password"><input type="password" autoComplete="current-password" required value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} /></Field>
          <Field label="New password" hint="At least 10 characters"><input type="password" autoComplete="new-password" required minLength={10} value={f.new} onChange={(e) => setF({ ...f, new: e.target.value })} /></Field>
        </div>
        <div><Button type="submit" busy={save.isPending}>Change password</Button></div>
      </form>
    </Panel>
  );
}
