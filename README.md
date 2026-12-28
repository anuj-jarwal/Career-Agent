# Career Agent

A personal job-search agent that runs on your own computer. You upload your resume once and set your preferences. The agent finds jobs, scores them against your resume, finds out who to contact, writes a tailored resume, cover letter and email for the best ones, and waits for your approval.

## Start

Double-click `start.cmd`, or run `.\start.ps1` in PowerShell. The first start installs what it needs and then opens http://localhost:8000. You need Python 3.12 or newer, and Node.js to build the dashboard.

The first start also creates `backend\.env`. Put your NVIDIA API key in it and restart, or enter the key later in Settings. See [Keys and passwords](#keys-and-passwords).

1. Create your account. It protects the app on this computer.
2. **Profile**: upload your resume (PDF or DOCX) and correct anything the agent misread. Everything it writes later comes from this page.
3. **Preferences**: job titles, places, country, salary and how picky to be. Turn on automatic searching here if you want it. It runs while the app is open.
4. **Overview**: press *Find jobs now*. A first search takes a few minutes.
5. **Approvals**: read each application, edit it if you like, then send it or open the employer's form.

## Jobs, dates and contacts

Every search looks only for jobs posted in the last 24 hours, and **Overview** and **Jobs** list only those. Jobs you saved, shortlisted, applied to, have waiting for approval or were rejected from stay in their own views (Shortlisted, Applied and so on) whatever their age. Dates come from each source. A job whose source gives no date is never counted as recent, so it is not listed unless you act on it.

The job sources are free: Himalayas, Remotive, Remote OK, Jobicy, We Work Remotely, Working Nomads, Jobspresso, Remote First Jobs, NoDesk, Youth4work (India), Hacker News "Who is hiring", Arbeitnow and company career pages need no key, and Adzuna and Jooble need a free one. JSearch is the one paid source, kept because it brings Naukri posts. LinkedIn jobs come from the Apify plugin (paid per run) or your LinkedIn job-alert emails.

Every job shows the company's website and careers page, the direct application link, and any HR address or recruiter that is published, each with where it was found. "None found" means the agent looked and found nothing it could confirm. Some sites do not let it read them. A search checks 40 employers, best matches first, and the rest follow in the next search or when you open the job.

*Prepare application* also writes an email from your resume, the job description and the company's details. You can preview, edit and copy it on the job's **Email** tab. When a verified address exists, the recipient and the attachments are filled in. Otherwise the recipient stays empty.

## Plugins and workflows

The **Plugins** page adds job sources and actions, and chains actions into workflows such as "when a job matches 80% or more, send it to Slack". Four plugins come with the app, all off at first:

| Plugin | What it does |
|---|---|
| Apify | Adds the LinkedIn jobs found by one of your Apify Actors or tasks. Apify charges your credits for each run, so the plugin is only for LinkedIn: the app reads company career sites and free job boards itself. Needs an Apify API token, a LinkedIn jobs Actor that needs no LinkedIn sign-in, and "Allow Actors that collect from LinkedIn" turned on in the plugin's settings, because LinkedIn's terms forbid automated collection. The app itself never opens linkedin.com |
| Webhook | Sends a job to Slack, Discord, Zapier, Make, n8n or your own service |
| Job feed | Adds jobs from an RSS, Atom or JSON feed to every search |
| Interview prep | Writes likely questions, examples from your own work, and gaps to prepare for |

You can add others from a ZIP file, or press *New plugin* to start your own. [plugins/README.md](plugins/README.md) is the developer guide.

A plugin that uses a service, or the AI model, is turned on only after it connects: it signs in with the settings you give it, and if that fails you see why and it stays off. Saving its settings connects again. A plugin shows what it can use before you turn it on, runs in its own process, never receives your keys or database, and stops working if its files change until you turn it on again. This is not an airtight sandbox, so add only plugins you trust. Any plugin action marked as able to contact people asks you every time.

## Connect more (optional)

All of these are set up on the **Settings** page, which shows the exact steps and the redirect address to copy.

| Connection | What it adds | What you need |
|---|---|---|
| Gmail | Sends emails you approve, tracks replies and interviews, reads LinkedIn, Indeed and Naukri job-alert emails | A free Google Cloud OAuth client |
| JSearch | Naukri posts, plus LinkedIn, Indeed and Glassdoor copies, from Google for Jobs. The one paid source, kept for Naukri | A RapidAPI key; free up to a small monthly allowance, paid beyond it |
| Adzuna | Strong coverage of India, the UK and the US | A free app ID and key |
| Jooble | Local job portals | A free key |
| Wikidata | Official sites of more employers, so more career pages and published HR addresses | An email address or web page of yours, sent to Wikimedia with each lookup |
| LinkedIn sign-in | Confirms your name, email and photo, which is all LinkedIn shares | A LinkedIn developer app |

Without Gmail, every email can still be opened in your own mail app with the files attached.

While a Google OAuth app is in "Testing" mode, Google ends its access after 7 days, so you will need to press *Connect* again. Publishing the app in the Google console removes that limit.

## MongoDB (optional)

With MongoDB connected, every change is copied to your own database within seconds. You can then restore everything on another computer, and search jobs by meaning, for example "keeping servers reliable, on call".

1. In [MongoDB Atlas](https://cloud.mongodb.com/), create a cluster. The free one is enough.
2. Under *Database Access*, add a user with a password and the role "Read and write to any database".
3. Under *Network Access*, add your current IP address.
4. On the cluster, choose *Connect*, then *Drivers*, and copy the connection string. Put the password in place of `<db_password>`.
5. Run this, paste the connection string, and restart the app:

```powershell
.\mongodb connect
```

| Command | What it does |
|---|---|
| `connect` | Tests the connection string and saves it in `backend\.env` |
| `status` | Shows the connection and the size of each collection |
| `check` | Compares every record and file on both sides |
| `sync` | Sends waiting changes now |
| `restore` | Fills a new, empty app from MongoDB. It never overwrites existing data |

- **The app keeps working from its local database**, so it is fast and works offline. Changes made while MongoDB cannot be reached are kept and sent later.
- **Collections:** one per table, each with validation rules and indexes, plus `job_vectors` for search by meaning, `app_info`, and your resumes and documents in GridFS (`files`). They are created on the first connection.
- **What is copied:** your account with its scrambled password, profile, resume text, jobs, applications, emails, documents and history. Your saved keys, tokens and sign-in sessions are never copied.
- **One database belongs to one copy of the app.** A second copy refuses to write to it. After a restore, the new computer takes over and the old one stops copying.
- **Two different credentials:** `MONGODB_URI` is the connection string and opens the database. `VOYAGE_API_KEY` is a model API key (it starts with `al-`) and only turns on search by meaning. Until you add a payment method in Atlas, that key allows a few requests a minute, so new jobs are added to the search gradually.

## Keys and passwords

Every key and password the backend needs is read from one file, `backend\.env`. [backend/.env.example](backend/.env.example) lists each setting with a placeholder. Only `NVIDIA_API_KEY` is required.

- **Never commit it.** `.gitignore` leaves out `.env` files, except the example. If a key does reach Git or a chat, replace it at its provider. Deleting the file afterwards is not enough.
- **Check where the folder is.** Git ignores the file, but OneDrive, Dropbox and similar do not: inside a synced folder, `backend\.env` is uploaded with everything else. To keep it on this computer only, move it out, tell the app where it is, and start the app from a new window:

  ```powershell
  Move-Item backend\.env "$env:LOCALAPPDATA\CareerAgent\backend.env"
  [Environment]::SetEnvironmentVariable("CAREER_AGENT_ENV_FILE", "$env:LOCALAPPDATA\CareerAgent\backend.env", "User")
  ```

- **Order:** a key entered on the Settings page is used first, then a Windows environment variable of the same name, then `backend\.env`. Settings-page keys are stored encrypted in the database.
- **Where keys never go:** the dashboard and API say only whether a key is set. Log lines are cleaned of every private value before they are written, and plugins cannot read the file.

## What it will not do

- **Apply or send anything by itself.** Each email needs its own approval, tied to the exact text you saw. If the text changes, approval is needed again. Employer forms are opened for you, and you press submit.
- **Make things up about you.** Employers, titles, dates and qualifications are copied by code. Rewritten lines are checked against your resume for new skills, numbers, results, seniority and years, and go back to your wording if they fail.
- **Guess email addresses.** An address is shown only if it is published in the job post or on the company's own site, with a link to where it was found. An address is used for an application only if it is meant for recruitment, is given in the job post or belongs to the company's domain, is not a free account such as Gmail, and its domain accepts mail.
- **Scrape LinkedIn, Indeed, Naukri, Foundit or Wellfound.** They forbid it and have no search API for individuals. Their jobs arrive through the sources above, through job-alert emails, or by pasting a job on the Jobs page. LinkedIn messages and connection requests are drafted for you to send.

## Your data

Everything is in `%LOCALAPPDATA%\CareerAgent`, outside this folder, so OneDrive does not sync it: the database, your files, logs, and plugins you add. The exception is `backend\.env`, explained under [Keys and passwords](#keys-and-passwords). Keys saved in Settings are encrypted with a master key that Windows ties to your user account. To back up, connect MongoDB, or copy that folder while the app is stopped. Keys saved in Settings must be entered again on another computer.

Your resume text and job posts are sent to NVIDIA's API for analysis and writing. Your email address, phone number and links are removed first. With MongoDB connected, your data also goes to your own MongoDB database, and job posts and search words go to its model service.

## How it works

```
Dashboard (React)  ->  API (FastAPI)  ->  Workflow engine (14 steps, resumable)
                                            |- Resume analyst      profile, strengths, gaps
                                            |- Job scout           sources, duplicates, freshness, location
                                            |- Match judge         score, evidence, missing skills
                                            |- Company researcher  website, contacts, verification
                                            |- Resume tailor  \    every claim checked against the resume
                                            |- Letter writer  /
                                            |- Inbox tracker       replies, interviews, follow-ups
                                            |- Workflow runner     your workflows, built-in actions, plugins
                                          SQLite, PDF/DOCX renderer, NVIDIA API, Gmail, LinkedIn
```

| Folder | Contents |
|---|---|
| `backend/app/agents` | The specialised agents |
| `backend/app/workflow/engine.py` | The steps, retries, recovery and schedule |
| `backend/app/llm` | NVIDIA client (retries, fallback model, rate limit) and `guard.py`, the truthfulness checks |
| `backend/app/sources` | One module per kind of job source |
| `backend/app/contacts.py` | Looks up employers and their published contacts |
| `backend/app/automation.py`, `backend/app/events.py` | Workflows and the events that start them |
| `backend/app/plugins` | Loads, checks and runs plugins |
| `plugins` | The plugins that come with the app, and the developer guide |
| `backend/app/outbox.py` | The only code that can send an email |
| `backend/app/documents` | Reading resumes, writing PDF and DOCX |
| `backend/app/mongo` | The MongoDB copy: connection, collections, change recording, restore, search by meaning |
| `backend/app/config.py` | Every setting, read from `backend/.env` |
| `backend/app/security.py` | Passwords, sessions, encrypted keys, log cleaning, audit log |
| `frontend/src` | The dashboard |

A run that stops halfway, because of a network problem or a restart, continues from the step it reached. The **Activity** page keeps the history of searches, runs, approvals, emails and AI usage.

## Development

```powershell
.\start.ps1 -Update                      # after changing code: reinstall, rebuild, start
$py = "$env:LOCALAPPDATA\CareerAgent\venv\Scripts\python.exe"
& $py -m pip install -r backend\requirements-dev.txt
cd backend; & $py -m pytest -n 4; & $py -m ruff check .
```

Set `CAREER_AGENT_DATA` to another folder to try things without touching your real data. Tests ignore `backend\.env`, so they never use a real key.
