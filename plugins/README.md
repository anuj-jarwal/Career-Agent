# Writing a plugin

A plugin is a folder with two files: `plugin.json` says what it adds and what it needs, and `plugin.py` does the work. A plugin can add:

- **Actions**, which run for one job. The user starts them from the job's Plugins tab, or uses them as steps in a workflow.
- **Job sources**, which run with every search. Their jobs are filtered, scored and prepared like all others.
- **Workflow templates**, which chain actions and start on an event.

The plugins in this folder come with the app and are good starting points: `apify` (signs in to a service with a token), `webhook` (calls an outside service), `job-feed` (a job source) and `interview-prep` (uses the AI model).

## Start

1. In the app, open **Plugins** and choose **New plugin**. This writes a small working plugin into your plugins folder, whose path is shown on the page.
2. Edit the two files.
3. Turn the plugin on. A plugin that uses a service connects first, and stays off until that works. Whenever you change a file, the plugin stops until you turn it on again.

To share a plugin, zip its folder. Others add it with **Add from ZIP**.

## plugin.json

```json
{
  "api": 1,
  "id": "my-notes",
  "name": "My notes",
  "version": "1.0.0",
  "description": "Saves a job to my notes service.",
  "settings": [
    { "key": "token", "label": "API token", "secret": true, "required": true }
  ],
  "access": { "hosts": ["api.example.com"] },
  "connection": { "function": "check" },
  "actions": [
    {
      "id": "save",
      "label": "Save to my notes",
      "function": "save",
      "inputs": [{ "key": "tag", "label": "Tag" }]
    }
  ]
}
```

The folder must have the same name as `id`. A misspelt key is reported as an error.

| Key | Meaning |
| --- | --- |
| `api` | Always `1` |
| `settings` | Fields the user fills in once. `type` is `text`, `long_text`, `url`, `number`, `checkbox` or `choice` (with `choices`). `secret` fields are stored encrypted and are never shown again. |
| `access` | Everything the plugin may use. The user reads this list before turning it on. |
| `connection` | `function`, which signs in and checks that the service answers, and an optional `note` shown before connecting. Needed when `access.hosts` is not empty. See [Connecting](#connecting). |
| `actions` | `id`, `label`, `description`, `function`, `inputs` (same form as settings), `needs_job` (default `true`), `reaches_people` |
| `sources` | `id`, `label`, `function`, `note` |
| `workflows` | Templates: `name`, `trigger`, `min_match`, `title_words`, `steps`. A step has `action` (`plugin-id.action-id`), `inputs` and `ask_first`. |

### access

| Key | What it allows |
| --- | --- |
| `hosts` | Web requests to these hosts: `api.example.com`, `*.example.com`, or `setting:url` for an address the user enters in the setting `url` |
| `profile` | The resume contents, without email, phone and links |
| `application` | The drafted email and cover letter for the job |
| `ai` | The user's AI model, up to 10 requests each time the plugin runs |

### reaches_people

Set `"reaches_people": true` on any action that can contact someone: an email, a message, a form that is submitted, a post. The app then asks the user every time before the action runs, also inside workflows. The app promises its user that nobody is contacted without approval, so a plugin that leaves this out breaks that promise.

## plugin.py

### Connecting

A plugin that uses a service is turned on only after it has connected. The app runs the function named in `connection` when the user turns the plugin on, when they save its settings, and when they press *Test connection*:

```python
def check(ctx, info):
    me = ctx.http.get("https://api.example.com/me", headers={"Authorization": f"Bearer {ctx.settings['token']}"})
    if me.status in (401, 403):
        ctx.fail("The service did not accept the API token. Copy it again and save it in the settings.")
    return f"Signed in as {me.raise_for_status().json()['name']}"
```

Return one line that says what worked, or call `ctx.fail` with what is wrong and how to fix it. Until the check passes, the plugin stays off, or stops running if it was on, and the user sees your message. Sign in and read something small: a check runs often and is stopped after 45 seconds. If it has to send something, such as a test message, say so in `connection.note`.

A plugin with `access.ai` is checked too: the app asks the AI model one short question before turning it on.

### An action

```python
def save(ctx, event):
    job = event["job"]
    ctx.http.post(
        "https://api.example.com/notes",
        headers={"Authorization": f"Bearer {ctx.settings['token']}"},
        json={"text": f"{job['title']} at {job['company']}", "tag": event["inputs"].get("tag", "")},
    ).raise_for_status()
    return {"message": "Saved", "text": "", "data": {}}
```

`message` is one line, `text` is optional and longer, and `data` is optional and is passed to the next steps of a workflow.

`event` contains:

| Key | Contents |
| --- | --- |
| `job` | `id`, `title`, `company`, `location`, `work_mode`, `status`, `match_score`, `apply_url`, `description`, `skills`, `salary`, `posted_at`, `sources`, `verdict`, `matched_skills`, `missing_skills`, `contacts` |
| `inputs` | The values for the action's own fields |
| `trigger` | The event that started it, or `manual` |
| `previous` | Results of the earlier steps: `action`, `message`, `text`, `data` |
| `context` | Extra facts about the event |
| `profile` | With `access.profile`: `text`, `skills`, `current_role`, `total_years` |
| `application` | With `access.application`: `email_subject`, `email_body`, `cover_letter` |

`job["contacts"]` contains `website`, `careers_url`, `email` (`None` when no verified address is published) and `people`.

### A job source

```python
def search(ctx, query):
    rows = ctx.http.get("https://api.example.com/jobs", params={"q": query["titles"][0]}).raise_for_status().json()
    return [
        {
            "title": r["title"],
            "company": r["company"],
            "url": r["url"],
            "description": r["body"],
            "posted_at": r["date"],
        }
        for r in rows
    ]
```

`query` has `titles`, `keywords`, `locations`, `country`, `work_modes` and `max_age_days`, which is always 1: every search covers the last 24 hours. A job needs `title`, `company` and `url`. It can also have `description`, `location`, `posted_at`, `remote`, `apply_url`, `company_url` and `salary`. Leave `posted_at` out when you do not know it: such a job is never counted as recent, so it is not listed unless the user acts on it.

### ctx

| Call | Result |
| --- | --- |
| `ctx.settings` | The plugin's settings, secrets included |
| `ctx.http.get(url, params=, headers=)`, `.post(url, json=, data=, headers=)`, `.put`, `.patch`, `.delete` | A response with `.status`, `.ok`, `.headers`, `.text`, `.json()` and `.raise_for_status()` |
| `ctx.ai(instructions, text, fields)` | A dictionary with your `fields`, for example `{"summary": "text", "steps": "list"}`. Types: `text`, `list`, `number`, `yes_no` |
| `ctx.folder` | A private folder that keeps files between runs |
| `ctx.log(message)` | Adds a line to the log shown with the result |
| `ctx.fail(message)` | Stops, and shows this message to the user |

## Events for workflows

`job.found`, `job.scored`, `job.shortlisted`, `application.ready`, `application.submitted`, `job.interview`, `job.rejected`, `search.finished`

`min_match` needs a score, so use it from `job.scored` onwards. `search.finished` is not about one job, so only actions with `"needs_job": false` can follow it. A workflow runs once for each job and event. A status that a workflow sets does not start another workflow.

The app adds three actions of its own: `core.prepare`, `core.contacts` and `core.set-status` (`{"status": "Saved"}`, `"Shortlisted"` or `"Not interested"`).

## Limits

- Each call runs in its own process and is stopped after 90 seconds. Time spent waiting for `ctx.ai` does not count.
- Up to 200 web requests for each call, 5 MB for each response. Requests use https; `http://localhost:<port>` works when it is in `hosts`.
- LinkedIn, Indeed, Naukri, Foundit, Wellfound and other portals whose terms forbid automation cannot be opened.
- Plugins may contain Python source and data, but no programs. They can use Python's standard library and `defusedxml`, for reading XML safely.

## What the protection does and does not do

A plugin runs in a separate process without the app's database, keys or environment. The app makes its web requests, and only to hosts in its access list. File access outside its own folder, direct connections and other programs are refused.

This stops mistakes and ordinary overreach. It is not an airtight sandbox: Python code that is written to break out may succeed. Turn on only plugins whose author you trust, or whose code you have read.
