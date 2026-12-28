# Contributing

Thank you for considering a contribution to Career Agent.

## Before opening an issue or pull request

- Search existing issues and pull requests to avoid duplicates.
- For substantial changes, open an issue first to discuss the intended behavior.
- Do not include real resumes, personal data, API keys, OAuth credentials, database exports, or private application records in issues, commits, or test fixtures.
- Keep changes focused and preserve existing behavior unless the change explicitly fixes a documented defect.

## Development setup

Follow the setup instructions in the main [README](README.md). Install backend development dependencies with:

```powershell
python -m pip install -r backend/requirements-dev.txt
```

Install frontend dependencies with:

```powershell
cd frontend
npm ci
```

## Checks before submitting

Run the relevant checks from the repository root:

```powershell
cd backend
python -m ruff check .
python -m pytest -q
cd ../frontend
npm run typecheck
npm run build
```

If a change cannot be tested locally, explain why and identify the checks that remain outstanding in the pull request.

## Pull request expectations

A good pull request should:

1. Explain the problem and the proposed solution.
2. Describe user-visible behavior changes.
3. Include tests for bug fixes and new behavior where practical.
4. Update documentation and configuration examples when needed.
5. Avoid unrelated formatting or dependency changes.
6. Include screenshots for material UI changes, without exposing personal or confidential data.

## Commit messages

Use short, descriptive imperative messages, for example:

- `Add regression coverage for job matching`
- `Document local development setup`
- `Harden plugin configuration validation`

## Security reports

Do not disclose suspected vulnerabilities in public issues. Follow [SECURITY.md](SECURITY.md).
