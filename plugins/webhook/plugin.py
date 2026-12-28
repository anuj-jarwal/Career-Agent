"""Posts one job to an address the user chose."""


def check(ctx, info):
    """Sends one test message, so the user sees where jobs will arrive."""
    text = "Career Agent is connected. Jobs you send from the app will arrive here."
    style = ctx.settings["format"]
    if style == "JSON":
        body = {"event": "test", "message": text}
    else:
        body = {"text": text} if style == "Slack" else {"content": text, "allowed_mentions": {"parse": []}}
    sent = ctx.http.post(ctx.settings["url"], json=body)
    if sent.status in (401, 403, 404, 410):
        ctx.fail(
            f"The address refused the test message (HTTP {sent.status}). Copy the webhook address again from the service."
        )
    sent.raise_for_status()
    return "Sent a test message to the webhook address."


def send(ctx, event):
    job, note = event["job"], event["inputs"].get("note", "")
    contact = job["contacts"]["email"] or {}
    facts = {
        "event": event["trigger"],
        "note": note,
        "title": job["title"],
        "company": job["company"],
        "location": job["location"],
        "match": job["match_score"],
        "status": job["status"],
        "salary": job["salary"],
        "posted_at": job["posted_at"],
        "apply_url": job["apply_url"],
        "careers_url": job["contacts"]["careers_url"],
        "hr_email": contact.get("email", ""),
    }
    style = ctx.settings["format"]
    if style == "JSON":
        body = facts
    else:
        bold = "*" if style == "Slack" else "**"
        lines = [f"{bold}{job['title']}{bold} at {job['company']}"]
        details = [
            job["location"],
            f"{job['match_score']}% match" if job["match_score"] is not None else "",
            job["salary"],
        ]
        lines += [", ".join(d for d in details if d), note, job["apply_url"]]
        text = "\n".join(line for line in lines if line)
        body = {"text": text} if style == "Slack" else {"content": text[:1900], "allowed_mentions": {"parse": []}}
    ctx.http.post(ctx.settings["url"], json=body).raise_for_status()
    return {"message": f"Sent {job['title']} at {job['company']}"}
