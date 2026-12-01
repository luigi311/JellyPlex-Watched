# README Style Guide for fkurevija Projects

**Version:** 1.0  
**Date:** December 1, 2026  
**Applies to:** Blissful, melodarr, ultimate-music-manager, PingRing, BioShot, JellyPlex-Watched

---

## 1. Badge Section (Mandatory for all repos)

### Format
All badges must be wrapped in `<p align="center">` tags and placed immediately after the main title (before the description paragraph).

```markdown
<p align="center">
  [![CI](https://github.com/fkurevija/REPO/actions/workflows/WORKFLOW/badge.svg)](https://github.com/fkurevija/REPO/actions)
  ![LANGUAGE](https://img.shields.io/badge/...)
  ![License](https://img.shields.io/badge/...)
  [Optional Accent Badge]
</p>
```

### Primary Badges (All Repos Must Have 4)

| Badge | Purpose | Format | Note |
|-------|---------|--------|------|
| **CI/Build** | Link to GitHub Actions workflow | Direct GitHub link, no style param | Clickable to workflow page |
| **Language** | Python/TypeScript/Kotlin | shields.io, `style=for-the-badge`, language-specific color | See color table below |
| **License** | Project license | shields.io, `style=for-the-badge`, color=`blue` | MIT, Unlicense, GPLv3, etc |
| **Release/Coverage** | Latest release OR test coverage | shields.io, `style=for-the-badge`, color=`success` (green) | Optional for Python; required for Kotlin if 75%+ coverage gate |

### Color Specification

| Language | Hex Color | Style Parameter | Example |
|----------|-----------|-----------------|---------|
| Python | `#2D7044` | `style=for-the-badge&logo=python&logoColor=white` | `![Python](https://img.shields.io/badge/python-3.8+-2D7044?style=for-the-badge&logo=python&logoColor=white)` |
| TypeScript | `#3178C6` | `style=for-the-badge&logo=typescript&logoColor=white` | `![TypeScript](https://img.shields.io/badge/typescript-5.0+-3178C6?style=for-the-badge&logo=typescript&logoColor=white)` |
| Kotlin | `#7F52FF` | `style=for-the-badge&logo=kotlin&logoColor=white` | `![Kotlin](https://img.shields.io/badge/kotlin-2.4+-7F52FF?style=for-the-badge&logo=kotlin&logoColor=white)` |
| License | `blue` | `style=for-the-badge` | `![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)` |
| Tests/Coverage | `success` | `style=for-the-badge&logo=pytest&logoColor=white` | `![Tests](https://img.shields.io/badge/tests-100%25-success?style=for-the-badge&logo=pytest&logoColor=white)` |

### Optional Accent Badges (For repos with ≥75% test coverage)

```markdown
![Tests](https://img.shields.io/badge/tests-538_cases-success?style=for-the-badge&logo=pytest&logoColor=white)
![Docker](https://img.shields.io/badge/docker-hub-2496ED?style=for-the-badge&logo=docker&logoColor=white)
```

### Badge Count Requirement

- **Minimum:** 4 badges (CI, Language, License, Release)
- **Maximum:** 5 badges (above + coverage OR Docker)
- **Violation:** Any missing primary badge = **FAIL** gate

---

## 2. Project Title & Description

### Title Format
Single `# Title` on first line after badge section.

```markdown
<p align="center">
  [4 badges]
</p>

# Project Title

Your 1-2 paragraph description here.
```

### Description Length
- **Minimum:** 50 words
- **Maximum:** 300 words
- **Recommended:** 100-150 words
- **Content:** Problem statement + key value proposition + intended users

**Example (Blissful):**
> A hardened fork of Blissful that keeps Lidarr libraries full: automatic gap-fill from YouTube Music, SoundCloud, YouTube and Bandcamp, with 403 mitigation, wanted-album search, stale-torrent cleanup, failed-import recovery, and an observable job queue.

---

## 3. Table of Contents (Conditional)

### When to Include
- README ≥ 300 lines
- More than 5 major sections
- Repo targets non-technical users (installation, configuration)

### Format (Collapsible)
```markdown
<details>
  <summary>Table of Contents</summary>
  <ol>
    <li><a href="#section-name">Section Name</a></li>
    <li><a href="#another-section">Another Section</a></li>
  </ol>
</details>
```

### Section Headers Must Match TOC
Every `##` header in the README must appear in the TOC (excluding "License" at EOF).

**Verification Gate:**
```bash
grep '^## ' README.md | sed 's/^## //' | sort > headers.txt
grep -oE '\(#[^)]+\)' README.md | sed 's/#//; s/).*//' | sort > toc.txt
diff headers.txt toc.txt
# Should output: (no diff)
```

---

## 4. Installation Section (Mandatory)

### Title
Use either `## Installation` or `## Getting Started` (not both; prefer "Installation").

### Required Subsections

#### 4.1 Prerequisites
```markdown
### Prerequisites

- Item 1 (e.g., Python 3.8+, Docker, Android 10+)
- Item 2
- Item 3 (at least 3 items)
```

#### 4.2 Quick Start or Basic Installation
3-5 numbered steps covering:
1. Clone repo
2. Install dependencies
3. Configure (if needed)
4. Run/Start
5. Verify

**Minimum Length:** 50 words  
**Verification Gate:** `grep -A 20 '### Prerequisites' README.md | wc -w` ≥ 50

#### 4.3 Docker (Conditional)
If repo supports Docker, include subsection with:
- Docker Hub image name
- Sample `docker run` or `docker compose up` command
- Link to Docker Compose file (if present)

#### 4.4 Additional Installation Methods (Optional)
- Build from source
- NixOS/Homebrew/apt
- Cloud platforms (TrueNAS, etc)

---

## 5. Troubleshooting Section (Conditional)

### When to Include
- Installation has ≥3 common failure points
- Configuration involves external services (APIs, authentication)
- Repo targets non-technical users

### Format: FAQ or Table
**FAQ Format:**
```markdown
## Troubleshooting

### Q: Error message when installing?
**A:** This happens when [cause]. Fix: [3-step solution]

### Q: Can't connect to service?
**A:** [Root cause]. Try: [solution]
```

**Table Format:**
```markdown
| Symptom | Cause | Solution |
|---------|-------|----------|
| Installation fails with "X not found" | Dependency missing | Run `brew install X` or see Prerequisites |
| Service returns 403 | API rate limit | Increase timeout in config.yaml |
```

**Minimum Length:** 100 words  
**Minimum Issues Covered:** 3

---

## 6. License Section (Mandatory)

### Placement
Final section of README (after Troubleshooting, Contributing, etc).

### Format
```markdown
## License

Distributed under the [LICENSE_NAME]. See [LICENSE](LICENSE) for details.

**TL;DR:** [1-2 sentence summary of rights]
```

### Examples

**MIT:**
```markdown
## License

Distributed under the MIT License. See [LICENSE](LICENSE) for details.

**TL;DR:** Use freely for any purpose, including commercial. Include a copy of the license.
```

**GPLv3:**
```markdown
## License

This project is currently under the GNU General Public License v3.0. See [LICENSE](LICENSE) for details.

**TL;DR:** Use freely but share any modifications under the same license.
```

---

## 7. AI Disclosure (Mandatory)

### Placement
Before License section (optional: immediately after Title if significant).

### Format
```markdown
## 🤖 AI Disclosure

Portions of this codebase, documentation, or tests were generated or refactored with the assistance of AI tools (e.g. GitHub Copilot, Claude, ChatGPT). All AI-generated outputs have been reviewed, tested, and verified by human maintainers.
```

### Note
If your project is **not** AI-generated, this section is optional. If some code/docs ARE AI-generated, **this disclosure is mandatory** (legal requirement for transparency).

---

## 8. Markdown Link Format (Mandatory)

### Rules
1. **Use inline links for all badges and navigation.**
   ```markdown
   [![CI](https://github.com/fkurevija/REPO/actions/workflows/tests.yml/badge.svg)](https://github.com/fkurevija/REPO/actions)
   ![Python](https://img.shields.io/badge/...)
   ```

2. **Never use reference-style links for badges.**
   ❌ Bad:
   ```markdown
   [![CI][ci-badge]][ci-url]
   
   [ci-badge]: https://github.com/.../badge.svg
   [ci-url]: https://github.com/.../actions
   ```
   
   ✅ Good:
   ```markdown
   [![CI](https://github.com/.../badge.svg)](https://github.com/.../actions)
   ```

3. **Reference-style links allowed for documentation/external links only** (not at repo root; keep below major sections if used).

---

## 9. Consistency Checklist

Before committing README changes, verify:

- [ ] 4-5 badges present in `<p align="center">` wrapper
- [ ] All shields.io badges use `style=for-the-badge`
- [ ] No `style=flat-square` badges remain
- [ ] CI badge is clickable (GitHub Actions link)
- [ ] Language badge uses correct hex color (`#2D7044`, `#3178C6`, `#7F52FF`)
- [ ] License badge exists (color=`blue`)
- [ ] Project title is `# Title` (single `#`)
- [ ] Project description is 50-300 words
- [ ] Installation section has Prerequisites subsection
- [ ] Installation section has Quick Start (3-5 steps)
- [ ] Table of Contents (if ≥300 lines) has all section headers
- [ ] All `##` headers in TOC match actual section headers
- [ ] Troubleshooting section present (if applicable)
- [ ] License section at EOF with link to LICENSE file
- [ ] AI Disclosure present (if applicable)
- [ ] All markdown links are inline (no reference-style at EOF)
- [ ] No trailing whitespace or line-ending issues
- [ ] `markdownlint` passes (zero MD001-MD051 errors)

---

## 10. Verification Commands

### Lint Check
```bash
npm install -g markdownlint-cli
markdownlint README.md
# Expected output: (no errors)
```

### Badge Count
```bash
grep -E '!\[|!\[' README.md | wc -l
# Expected output: 4 or 5
```

### Badge Style Uniformity
```bash
grep -c 'style=for-the-badge' README.md  # Should be ≥4
grep -c 'style=flat-square' README.md  # Should be 0
```

### TOC Completeness
```bash
# Extract headers and TOC entries
HEADERS=$(grep '^##' README.md | sed 's/^## //' | sort)
TOCS=$(grep -oE '\(#[^)]+\)' README.md | sed 's/#//; s/).*//' | sort -u)
if [ "$HEADERS" = "$TOCS" ]; then echo "PASS: TOC complete"; else echo "FAIL: TOC mismatch"; fi
```

### Installation Section Minimum Length
```bash
sed -n '/^## Installation/,/^## /p' README.md | wc -w
# Expected output: ≥ 100 words
```

---

## 11. Per-Repo Deviations (Exceptions)

### Blissful (Python)
- May include `![Docker](https://img.shields.io/badge/docker-hub-2496ED?style=for-the-badge&logo=docker)` badge (5th badge) due to Docker Compose deployment
- Has extensive inline screenshots; this is encouraged

### melodarr (Python/TypeScript)
- Currently uses reference-style badge links at EOF; migrate to inline format per Section 8
- Has detailed reverse-proxy documentation; keep this

### ultimate-music-manager (Python)
- Currently has **zero badges**; must add 4 primary badges
- Comprehensive phase documentation (Phases 01-07); keep detailed structure
- May include "Coverage badge" if CI workflow calculates coverage

### PingRing (Kotlin)
- Now uses `style=for-the-badge`; consistent with all repos ✓
- Has detailed docs/ folder; external documentation is excellent; keep links

### BioShot (Kotlin)
- Currently lacks Troubleshooting section; add after Testing section
- Currently uses mixed badge styles; standardize to `style=for-the-badge`
- Installation section is too brief (11 lines); expand to 50-100 words

### JellyPlex-Watched (Python)
- Currently has **1 badge only**; must add 4 primary badges
- Lacks formal TOC; add collapsible `<details>` TOC after badges
- Configuration section is extensive (54-402 lines); this is good; keep it

---

## 12. Future Updates

If you update this style guide:
1. Increment version number (top of file)
2. Update "Date" field
3. Document breaking changes in a "Changelog" section
4. Re-run verification gates on all 6 repos
5. Update Contributor docs (if public)

---

**Approved by:** README Consistency Audit (2026-12-01)  
**Next Review:** 2027-Q1 or after major project restructure
