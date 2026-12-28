# Career Agent

A local-first personal job-search assistant. It helps organize job discovery, compare opportunities with a resume and preferences, research employers, prepare application materials, and keep user approval in the loop.

> **Safety by design:** the application is intended to prepare and organize job-search work. Review generated content and approve external communications before they are sent. Never commit credentials, personal resumes, or private application data to this repository.

## Highlights

- Resume-based job matching and evidence-oriented fit assessment.
- Job discovery from configured sources, with freshness and location preferences.
- Employer research and verification of published contact information.
- Drafting of tailored resumes, cover letters, and outreach messages for user review.
- Workflow execution with resumable runs and activity history.
- Optional integrations for email, job sources, webhooks, interview preparation, and MongoDB synchronization.
- React and TypeScript dashboard backed by a FastAPI service.

## Technology

| Layer | Stack |
|---|---|
| Frontend | React, TypeScript, Vite, React Router, TanStack Query |
| Backend | Python 3.12+, FastAPI, Pydantic, SQLAlchemy |
| Data | SQLite by default; optional MongoDB integration |
| Testing and quality | pytest, pytest-xdist, Ruff, TypeScript compiler |
| Integrations | NVIDIA API, Gmail OAuth, job-source APIs, optional plugins |

## Quick start

### Prerequisites

- Python 3.12 or newer.
- Node.js and npm.
- An NVIDIA API key for AI-powered analysis and writing.

### Windows

1. Clone this repository.
2. Open PowerShell in the repository directory.
3. Run:

   ```powershell
   .\start.cmd
   ```

   Or run `.`start.ps1` from PowerShell (without the extra backticks).
4. On first start, configure the NVIDIA API key in `backend\.env` or through the application Settings page.
5. Open [http://localhost:8000](http://localhost:8000).

The startup script installs dependencies and builds the dashboard when required. See [Keys and passwords](#configuration-and-secrets) before adding credentials.

## Configuration and secrets

- Start from [backend/.env.example](backend/.env.example).
- Keep real values in `backend/.env` or in the app's encrypted Settings storage.
- Never commit `.env` files, API keys, OAuth secrets, database credentials, personal resumes, generated application documents, or production data.
- If a credential is exposed, revoke or rotate it at its provider. Removing it from the latest commit does not invalidate a leaked secret.
- Use a separate test environment and test credentials for development.

## Development

### Backend

From the repository root, create and activate a virtual environment, then install development dependencies:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend/requirements-dev.txt
```

Run tests and lint checks:

```powershell
cd backend
python -m pytest
python -m ruff check .
```

### Frontend

```powershell
cd frontend
npm ci
npm run typecheck
npm run build
```

### Local application

The supported Windows startup and update workflow is provided by `start.cmd`, `start.ps1`, and the scripts in `scripts/`. Use the scripts' documented options rather than manually changing production data or secrets.

## Repository layout

```text
backend/
  app/
    agents/       Resume, job discovery, matching, research, and writing agents
    api/          FastAPI route modules
    documents/    Resume parsing and document rendering
    integrations/External account integrations
    llm/          Model client and output guardrails
    mongo/        Optional MongoDB synchronization
    plugins/      Plugin runtime and management
    sources/      Job-source adapters
    workflow/     Workflow orchestration and recovery
  tests/          Backend automated tests
frontend/
  src/
    components/   Reusable dashboard components
    pages/        Application pages
plugins/          Bundled plugin implementations
scripts/          Local development and database scripts
```

## Continuous integration

GitHub Actions runs backend tests, Ruff linting, frontend type checking, and a production frontend build on pushes and pull requests targeting `main`. The workflow uses clean dependency installs and does not require production API credentials.

## Plugins and integrations

Optional integrations are configured from the application Settings and Plugins pages. Review a plugin's source and permissions before enabling it. Plugins may make network requests or interact with external services; only install and enable plugins you trust.

See [plugins/README.md](plugins/README.md) for plugin development guidance.

## Data and privacy

The application stores local data outside the source tree by default. Review the configuration and application documentation before using real personal information. Do not upload personal resumes, job application records, tokens, or database exports to public issues or pull requests.

## Contributing

Bug reports, focused improvements, and documentation updates are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Security

Please do not report suspected vulnerabilities in public issues. Follow the private reporting guidance in [SECURITY.md](SECURITY.md).

## License

No license has been added. Unless and until a license is selected and included, the repository is not granting permission to reuse, modify, or redistribute its code beyond rights provided by applicable law.
