"""One AI request that turns a job and the user's resume into a preparation sheet."""


def sheet(ctx, event):
    job, profile = event["job"], event.get("profile")
    if not profile:
        ctx.fail("Upload your resume first.")
    if len(job["description"]) < 300:
        ctx.fail("The full job description is needed first.")
    kind = event["inputs"].get("round", "Any")
    got = ctx.ai(
        "Prepare a candidate for a job interview. Use only what the job post and the resume say. Never add experience, tools, numbers or "
        "results that are not in the resume, and never invent facts about the company. "
        f"The interview round: {kind.lower() if kind != 'Any' else 'not known yet'}. "
        "'questions': 8 questions this employer is likely to ask, specific to the job post. "
        "'examples': 4 short notes, each naming a real piece of the candidate's work from the resume and which question it helps to answer. "
        "'gaps': up to 4 things the post asks for that the resume does not show, each with an honest way to talk about it. "
        "'to_ask': 4 questions the candidate could ask, based on the job post.",
        f"JOB: {job['title']} at {job['company']}\n{job['description'][:9000]}\n\n"
        f"Not shown in the resume: {', '.join(job['missing_skills']) or 'nothing'}\n\nRESUME\n{profile['text'][:9000]}",
        {"questions": "list", "examples": "list", "gaps": "list", "to_ask": "list"},
    )
    parts = (
        ("Questions they may ask", "questions"),
        ("Examples from your work", "examples"),
        ("Gaps to prepare for", "gaps"),
        ("Questions you could ask", "to_ask"),
    )
    text = "\n\n".join(f"{label}\n" + "\n".join(f"- {x}" for x in got[key]) for label, key in parts if got[key])
    return {"message": f"Interview sheet for {job['title']} at {job['company']}", "text": text}
