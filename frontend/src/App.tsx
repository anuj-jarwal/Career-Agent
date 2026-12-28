import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Briefcase, CircleCheck, FileUser, Inbox, LayoutDashboard, LogOut, Puzzle, Settings, SlidersHorizontal, UserSearch } from "lucide-react";
import { Component, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { api, type Dashboard, type Run } from "./api";
import { ActivityPage } from "./pages/Activity";
import { Approvals } from "./pages/Approvals";
import { InboxPage } from "./pages/Inbox";
import { JobPage } from "./pages/Job";
import { Jobs } from "./pages/Jobs";
import { LinkedIn } from "./pages/LinkedIn";
import { Overview } from "./pages/Overview";
import { Plugins } from "./pages/Plugins";
import { Preferences } from "./pages/Preferences";
import { Profile } from "./pages/Profile";
import { SettingsPage } from "./pages/Settings";
import { Button, Failed, Field, Loading, Note, useAction } from "./ui";

interface AuthState { setup_required: boolean; user: { email: string } | null }

/** Polls quickly while the agent works and slowly otherwise. */
export const useRun = () =>
  useQuery({ queryKey: ["run"], queryFn: () => api<Run | null>("/runs/latest"), refetchInterval: (q) => (isActive(q.state.data) ? 1500 : 20000) });
export const isActive = (run?: Run | null) => run?.status === "running" || run?.status === "queued";

export function App() {
  const cache = useQueryClient();
  const auth = useQuery({ queryKey: ["auth"], queryFn: () => api<AuthState>("/auth/state") });
  useEffect(() => {
    const out = () => cache.setQueryData(["auth"], { setup_required: false, user: null });
    window.addEventListener("signed-out", out);
    return () => window.removeEventListener("signed-out", out);
  }, [cache]);
  if (auth.isPending) return <Loading />;
  if (auth.error) return <Failed error={auth.error} retry={() => auth.refetch()} />;
  if (!auth.data.user) return <SignIn setup={auth.data.setup_required} />;
  return <Shell email={auth.data.user.email} />;
}

function SignIn({ setup }: { setup: boolean }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api(setup ? "/auth/setup" : "/auth/login", { body: { email, password } });
      cache.clear();
      await cache.invalidateQueries();
      window.location.reload();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };
  return (
    <main className="gate">
      <form onSubmit={submit}>
        <div className="row"><img src="/icon.svg" width={34} height={34} alt="" /><h1>{setup ? "Create your account" : "Sign in"}</h1></div>
        {setup && <p className="muted">This account protects your resume and connected services. It is stored on this computer only, and there is no password reset by email, so keep the password somewhere safe.</p>}
        {error && <Note tone="bad">{error}</Note>}
        <Field label="Email"><input type="email" autoComplete="username" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <Field label="Password" hint={setup ? "At least 10 characters" : undefined}>
          <input type="password" autoComplete={setup ? "new-password" : "current-password"} required minLength={setup ? 10 : 1} value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Button type="submit" className="primary" busy={busy}>{setup ? "Create account" : "Sign in"}</Button>
      </form>
    </main>
  );
}

/** Keeps the menu usable when one page fails to draw. */
class PageGuard extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError = (error: Error) => ({ error });
  render() {
    return this.state.error ? <Failed error={this.state.error} retry={() => this.setState({ error: null })} /> : this.props.children;
  }
}

const NAV = [
  ["/", "Overview", LayoutDashboard], ["/jobs", "Jobs", Briefcase], ["/approvals", "Approvals", CircleCheck], ["/inbox", "Inbox", Inbox],
  ["/profile", "Profile", FileUser], ["/preferences", "Preferences", SlidersHorizontal], ["/linkedin", "LinkedIn", UserSearch],
  ["/plugins", "Plugins", Puzzle], ["/activity", "Activity", Activity], ["/settings", "Settings", Settings],
] as const;

function Shell({ email }: { email: string }) {
  const run = useRun();
  const cache = useQueryClient();
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard") });
  const logout = useAction(() => api("/auth/logout", { method: "POST" }), { onSuccess: () => window.location.assign("/") });
  const { pathname } = useLocation();
  // Braces matter: scrollTo returns a promise in current browsers, and an effect may only return a function.
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);

  // Refresh the rest of the app whenever a step finishes.
  const progress = run.data ? `${run.data.id}:${run.data.status}:${run.data.steps.filter((s) => s.status === "done" || s.status === "partial").length}` : "";
  useEffect(() => {
    if (progress) cache.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "run" && q.queryKey[0] !== "auth" });
  }, [progress, cache]);

  const waiting = (dash.data?.stats.pending ?? 0) + (dash.data?.waiting_steps ?? 0);
  return (
    <div className="shell">
      <nav className="rail" aria-label="Main">
        <div className="brand"><img src="/icon.svg" alt="" /><span>Career Agent</span></div>
        {NAV.map(([to, label, Icon]) => (
          <NavLink key={to} to={to} end={to === "/"}><Icon size={18} />{label}{to === "/approvals" && waiting > 0 && <span className="count">{waiting}</span>}</NavLink>
        ))}
        <div className="foot">
          <span className="small muted clip" title={email}>{email}</span>
          <Button className="small" icon={<LogOut size={15} />} onClick={() => logout.mutate()}>Sign out</Button>
        </div>
      </nav>
      <main className="main">
        <PageGuard key={pathname}>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/jobs/:id" element={<JobPage />} />
          <Route path="/approvals" element={<Approvals />} />
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="/preferences" element={<Preferences />} />
          <Route path="/linkedin" element={<LinkedIn />} />
          <Route path="/plugins" element={<Plugins />} />
          <Route path="/activity" element={<ActivityPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        </PageGuard>
      </main>
    </div>
  );
}
