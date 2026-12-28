import { ArrowDown, ArrowUp, ExternalLink } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { JobRow } from "../api";
import { Score, StatusTag, ago, safeUrl } from "../ui";

type Key = "company" | "title" | "found_on" | "match_score" | "location" | "status" | "posted_at";
const HEAD: [Key | null, string][] = [["company", "Company"], ["title", "Position"], ["found_on", "Source"], ["match_score", "Match"], ["location", "Location"], [null, "Salary"], [null, "Apply"], [null, "HR contact"], [null, "Resume"], [null, "Letter"], ["status", "Status"]];

export const place = (j: JobRow) => [j.location, j.work_mode && !j.location.toLowerCase().includes(j.work_mode) ? j.work_mode[0].toUpperCase() + j.work_mode.slice(1) : ""].filter(Boolean).join(" · ");

function Files({ id, label }: { id: number | null; label: string }) {
  if (!id) return <span className="muted">–</span>;
  return <span className="cell-links"><a href={`/api/documents/${id}/pdf`} aria-label={`${label} as PDF`}>PDF</a><a href={`/api/documents/${id}/docx`} aria-label={`${label} as Word`}>DOCX</a></span>;
}

function HrContact({ job: { id, contact: c } }: { job: JobRow }) {
  if (!c.email && !c.people.length) return <span className="muted nowrap">{c.checked ? "None found" : "Not checked"}</span>;
  return (
    <>
      {c.email && <Link className="clip block" to={`/jobs/${id}?tab=email`} title={`${c.email.email}, found in the ${c.email.found_in}`}>{c.email.email}</Link>}
      {c.people.slice(0, 1).map((p) => <span key={p.name} className="small muted clip block" title={p.role}>{p.name}{p.role && `, ${p.role}`}</span>)}
    </>
  );
}

/** `ranked` keeps the order it was given until a column is chosen. */
export function JobTable({ jobs, limit = 50, ranked = false }: { jobs: JobRow[]; limit?: number; ranked?: boolean }) {
  const [sort, setSort] = useState<{ key: Key; up: boolean } | null>(ranked ? null : { key: "match_score", up: false });
  const [shown, setShown] = useState(limit);
  const open = useNavigate();
  const rows = useMemo(() => {
    if (!sort) return jobs;
    const value = (j: JobRow) => j[sort.key];
    return [...jobs].sort((a, b) => {
      const x = value(a), y = value(b);
      if (x === y) return b.id - a.id;
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : 1) * (sort.up ? 1 : -1);
    });
  }, [jobs, sort]);
  return (
    <>
      <div className="scroll">
        <table className="jobs">
          <thead><tr>{HEAD.map(([key, label]) => (
            <th key={label} aria-sort={key && sort?.key === key ? (sort.up ? "ascending" : "descending") : undefined}>
              {key ? <button onClick={() => setSort({ key, up: sort?.key === key ? !sort.up : key !== "match_score" })}>{label}{sort?.key === key && (sort.up ? <ArrowUp size={13} /> : <ArrowDown size={13} />)}</button> : label}
            </th>))}</tr></thead>
          <tbody>
            {rows.slice(0, shown).map((j) => (
              <tr key={j.id} className="go" onClick={(e) => { if (!(e.target as HTMLElement).closest("a,button")) open(`/jobs/${j.id}`); }}>
                <td><span className="clip block" title={j.company}>{j.company}</span>{safeUrl(j.contact.careers_url) && <a className="small" href={j.contact.careers_url} target="_blank" rel="noopener noreferrer" aria-label={`${j.company} careers page`}>Careers</a>}</td>
                <td><Link className="title" to={`/jobs/${j.id}`}>{j.title}</Link><span className="small muted">{j.needs_description ? "Needs the full description" : ago(j.posted_at)}</span></td>
                <td data-label="Source" className="source">{j.found_on || <span className="muted">–</span>}</td>
                <td><Score value={j.match_score} /></td>
                <td className="clip" title={place(j)}>{place(j) || <span className="muted">Not stated</span>}</td>
                <td className={j.salary ? "" : "none"}>{j.salary || <span className="muted">Not stated</span>}</td>
                <td>{safeUrl(j.apply_url) ? <a href={j.apply_url} target="_blank" rel="noopener noreferrer" aria-label={`Apply for ${j.title} at ${j.company}`} style={{ whiteSpace: "nowrap" }}>Apply <ExternalLink size={13} style={{ verticalAlign: -2 }} /></a> : <span className="muted">–</span>}</td>
                <td data-label="HR contact" className="hr"><HrContact job={j} /></td>
                <td data-label="Resume" className={j.resume_id ? "" : "none"}><Files id={j.resume_id} label="Resume" /></td>
                <td data-label="Cover letter" className={j.cover_letter_id ? "" : "none"}><Files id={j.cover_letter_id} label="Cover letter" /></td>
                <td><StatusTag status={j.status} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > shown && <div className="pad" style={{ textAlign: "center" }}><button className="btn small" onClick={() => setShown(shown + 100)}>Show more ({rows.length - shown} left)</button></div>}
    </>
  );
}
