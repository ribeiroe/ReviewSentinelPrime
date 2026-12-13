# Review Sentinel Prime – QA Automation Suite

## Overview
This folder contains the automated test suite for **Review Sentinel Prime (RSP)**, a locally-run Flask web app for systematic literature reviews.

The suite covers:
- Page-route smoke tests
- REST API key CRUD (IEEE, Scopus, Inspec, ScienceDirect, Springer, PubMed, Web of Science) and EBSCO credentials
- Saved-search CRUD lifecycle
- POST /search with mocked external APIs + dedup/filter logic
- ZIP export correctness
- AI screening provenance, reviewer–AI agreement and assessment templates
- Run-scoped full-text and two-reviewer screening, adjudication and exports, including exclusions with several criterion codes (primary code and all codes)
- AI agent screening with a fake model server: the two agents, the re-check of joint exclusions, the optional verifier, calibration, audit, screening rules and worked examples
- Review Protocol import from .md, .txt and .docx files
- Language detection used by the fixed language rule
- PRISMA guidance and consistency checks (Node.js tests)
- Connector paging, retries (429/5xx/timeouts), truncation and the per-database coverage log for IEEE, Scopus, Springer, arXiv and OpenAlex (mocked APIs); exclude-term matching; year range at the database
- Helper function unit tests
- Negative / edge-case / security tests

---

## Prerequisites

| Requirement | Version |
|-------------|---------|
| Python      | ≥ 3.12  |
| Node.js     | Required for the JavaScript guidance tests |

Install the application dependencies and the test dependencies in your chosen Python environment. The PowerShell runner uses `venv/` if present, otherwise the available system Python.

---

## Installation

```powershell
# From the repo root
.\venv\Scripts\Activate.ps1

pip install -r qa\requirements-test.txt
```

On macOS/Linux, use the `.venv` that `run.sh` creates:

```bash
# From the repo root
source .venv/bin/activate
pip install -r requirements.txt -r qa/requirements-test.txt
```

---

## Running the Tests

### Option A – PowerShell runner (recommended)

```powershell
# Run from the repo root
.\qa\run_tests.ps1
```

This script:
1. Activates the venv
2. Installs `pytest` and `pytest-html`
3. Runs the full suite
4. Writes timestamped HTML + JUnit XML reports to `results/reports/`

### Option B – Run pytest directly

```powershell
# From inside the qa/ folder
cd C:\...\ReviewSentinel\qa
pytest --html=results/reports/report.html --self-contained-html --junit-xml=results/reports/junit.xml -v
```

### Option C – pytest on macOS/Linux

```bash
# From the repo root, with the virtual environment active
cd qa
pytest
```

### PRISMA guidance tests

The PowerShell runner invokes pytest only. Run the JavaScript tests separately from the repository root:

```powershell
node --test qa\tests\test_prisma_guidance.cjs   # macOS/Linux: qa/tests/test_prisma_guidance.cjs
```

---

## Project Structure

```
qa/
├── tests/
│   ├── conftest.py              # Shared pytest fixtures
│   ├── test_routes.py           # Page-route smoke tests
│   ├── test_api_keys.py         # API key CRUD tests
│   ├── test_saved_searches.py   # Saved-search CRUD tests
│   ├── test_search_endpoint.py  # POST /search tests (mocked APIs)
│   ├── test_export.py           # ZIP export tests
│   ├── test_ai_provenance.py    # AI screening provenance / agreement tests
│   ├── test_connector_coverage.py # Connector paging/retry/coverage + date-limit tests
│   ├── test_full_text.py        # Full-text and two-reviewer screening tests
│   ├── test_agent_screening.py  # AI agent screening (agents, re-check, verifier, calibration, audit)
│   ├── test_protocol_import.py  # Review Protocol import from documents
│   ├── test_language_detection.py # Language detection for the fixed language rule
│   ├── test_prisma_guidance.cjs # PRISMA guidance and consistency checks
│   ├── test_helpers.py          # build_query / build_arxiv_query unit tests
│   └── test_edge_cases.py       # Negative / boundary / security tests
├── test_data/
│   └── fixtures.py              # Reusable test data constants
├── results/
│   ├── raw/                     # Raw output artefacts (screenshots, etc.)
│   └── reports/                 # HTML + JUnit XML reports
├── bugs/
│   ├── BUG_TEMPLATE.md          # Bug report template
│   └── BUG-001-IndexError-empty-hal-abstract.md  # Recorded defect
├── docs/
│   └── README.md                # This file
├── pytest.ini                   # pytest configuration
└── run_tests.ps1                # Windows PowerShell runner
```

---

## Reports

After a test run two report files are generated inside `results/reports/`:

| File | Format | Purpose |
|------|--------|---------|
| `report_YYYYMMDD_HHmmss.html` | HTML | Human-readable, drill-down per test |
| `junit_YYYYMMDD_HHmmss.xml` | JUnit XML | CI/CD pipeline integration |

Open the HTML report in any browser:
```powershell
Start-Process results\reports\report_*.html
```

---

## Adding New Tests

1. Create `tests/test_<feature>.py`
2. Import `client` fixture from `conftest.py` (auto-discovered by pytest)
3. Follow the Given/When/Then docstring convention used in existing tests
4. Register any new markers in `pytest.ini`

---

## Bug Reporting

Copy `bugs/BUG_TEMPLATE.md`, rename to `bugs/BUG-NNN-short-title.md`, and fill in all sections including root cause analysis and fix verification.

---

## Design Decisions

- **Mocked provider responses**: Search and connector tests mock external HTTP calls where needed.
- **Isolated data dir**: The `client` fixture redirects the application's main run and configuration paths to a temporary directory.
- **Session-scoped client**: The Flask test client is session-scoped (created once per pytest run) for speed; the temp directory is also session-scoped.
- **Given/When/Then docstrings**: Many tests use this format for readability and traceability.
