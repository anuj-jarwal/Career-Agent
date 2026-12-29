# Security Policy

## Supported versions

Security fixes are applied to the current default branch. This project does not currently publish a formal supported-version matrix.

## Reporting a vulnerability

Please do not report suspected vulnerabilities in public GitHub issues or discussions.

Use GitHub's **Report a vulnerability** option on the repository's Security tab to submit a private vulnerability report. Include:

- A clear description and potential impact.
- Steps to reproduce or a proof of concept that does not expose real user data.
- Affected files, endpoints, or versions.
- Any suggested mitigation, if known.

Please allow maintainers reasonable time to investigate and prepare a fix before public disclosure.

## Handling secrets and personal data

- Never commit API keys, OAuth secrets, passwords, session tokens, private keys, or production database URLs.
- Never attach real resumes, contact details, application records, or database backups to public issues.
- If a secret is exposed, revoke or rotate it immediately at the issuing provider.
- Keep test fixtures synthetic and avoid logging credentials or personal data.

## Security expectations

Contributions should preserve authentication, authorization, input validation, safe file handling, secret redaction, and user approval boundaries for external actions. Report security-sensitive changes clearly in pull requests.
