# JellyPlex-Watched Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| Current `main` | ✅ |
| Older releases | ❌ (upgrade to current `main`) |

## Reporting a Vulnerability

Please do not open public issues for security vulnerabilities. Instead:

1. Open a private advisory via GitHub Security Advisories on this repository, or
2. Email the maintainer directly.

Include:
- A description of the issue and affected component(s)
- Steps to reproduce
- Suggested fix or mitigation, if you have one

We will acknowledge receipt within 72 hours and provide a fix timeline.

## Configuration Security

- Never commit `config.yaml` or `.env` containing real tokens. Use environment variables (`JPW_*`) for secrets in Docker and production deployments.
- Plex token authentication requires a `baseurl`; account authentication may omit it.
- Keep `dryrun: true` (the default) until you have verified configuration against non-production libraries.
