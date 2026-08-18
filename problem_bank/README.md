# Stellar Education Labs problem-bank prototype

This directory contains a functional, deliberately small problem-bank vertical
slice for AP Statistics Unit 1. It is separate from the existing Shiny/BKT
applications so the question and evidence records do not inherit the current
model's assumptions.

The prototype supports:

- versioned multiple-choice, numeric, and short-response items;
- a teacher authoring workspace for drafts, datasets, answers, KC tags, and rubrics;
- fine-grained KC tags and criterion-to-KC analytic rubrics;
- immediate deterministic grading for objective items;
- a teacher review queue for short responses;
- append-only grade revisions and replayable evidence events;
- an interpretable **evidence score** (not a mastery probability);
- personalized diagnostic/practice set generation with recorded reasons; and
- a student progress page plus a JSON evidence endpoint.

```mermaid
flowchart LR
    A[Published item revision] --> B[Student attempt]
    B --> C[Final rubric grade]
    C --> D[Immutable KC evidence events]
    D --> E[Learner evidence projection]
    E --> F[Next-set selection]
```

## Run locally

From this directory:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
export DESMOS_API_KEY="your-personalized-desmos-api-key"
python manage.py runserver
```

Open <http://127.0.0.1:8000/> and use one of the seeded accounts:

| Role | Username | Password |
|---|---|---|
| Student with an assigned set | `demo_student` | `demo-pass` |
| New student | `new_student` | `demo-pass` |
| Teacher | `demo_teacher` | `demo-pass` |

These credentials are development fixtures only. Do not deploy them.

### Teacher question-bank workflow

Sign in as `demo_teacher`, choose **Question bank** in the header, then use
**New question**. A new question stays a draft while you:

1. edit the prompt, structured answer, optional dataset, and calculator policy;
2. assign one primary fine-grained KC plus optional secondary/context tags;
3. add analytic rubric criteria and map each criterion to tagged KCs; and
4. review the student preview and publication-readiness checklist.

Publishing locks that exact revision. Use **Create draft revision** to make a
deep editable copy; publishing the replacement retires the earlier version in
the same transaction. Existing assignments and evidence remain pinned to the
older version. Published questions can also be retired from future generation,
while only unassigned drafts can be permanently deleted.

Questions marked as calculator-allowed include a responsive Desmos graphing
calculator. The supplied dataset is preloaded as `L` (or `L_1`, `L_2`, and so
on for multiple series), and the page shows copyable examples for documented
Desmos statistics and graphing functions. The calculator loads only when the
student opens its disclosure. `DESMOS_API_KEY` is required for the embedded
calculator and should be configured in the shell or deployment environment,
not committed to the repository. If it is absent or Desmos cannot load, the
question remains usable and links to the standalone calculator.

The Desmos API key is visible to the browser by design. Before production,
verify the approved deployment domains and commercial-use plan with Desmos.
See the [Desmos API v1.12 documentation](https://www.desmos.com/api/v1.12/docs/index.html)
and [API terms](https://www.desmos.com/api-terms).

For a non-development environment set `PROBLEM_BANK_DEBUG=0`, a long random
`PROBLEM_BANK_SECRET_KEY`, and the comma-separated `PROBLEM_BANK_ALLOWED_HOSTS`.
The production-mode settings enable HTTPS redirect, secure cookies, and HSTS;
terminate TLS at a correctly configured proxy before switching them on.

Run the checks with:

```bash
pytest
python manage.py check
```

## Evidence contract

The bank records fine-KC evidence and projects it to the existing modeling-KC
level. Policy `evidence-v1` counts only an effective finalized grade from a
first, unassisted, non-preview attempt. The score is a neutral smoothed mean:

```text
(1 + weighted demonstrated evidence) / (2 + total evidence weight)
```

The UI always shows the number of independent items and assessment dates. Fewer
than eight independent item families or fewer than two dates is explicitly
labelled as limited evidence. Teacher corrections create a new grade revision
and rebuild the projection from the event log; earlier records remain auditable.

Authenticated students can retrieve the same projection at
`/api/me/evidence/`. A future tracker integration should consume these versioned
events or projections rather than writing directly into the old CSV/BKT path.

## Prototype boundaries

- The seed covers two Unit 1 modeling KCs and eight fine KCs with wholly
  original demo questions. It is not a production item bank.
- SQLite is convenient for the local demo. Use PostgreSQL before testing
  concurrent submissions or graders.
- Short-response grading is teacher-finalized. Any later LLM grader should run
  in shadow/suggestion mode until it is validated on double-scored student work.
- Authentication is Django's basic local auth. Production use needs school
  identity integration, authorization policy, privacy/retention review, audit
  logging, and deployment hardening.
- `ItemRevision` and its published rubric are immutable by design. Revise by
  creating a new version, never by rewriting learner history.

## Recommended next milestones

1. Extend the guided authoring screen into an intake pipeline for file/image
   extraction, asset review, AI-assisted tag/rubric suggestions, and approval.
2. Import the full curriculum framework and build enough parallel item families
   to support exposure control, spacing, and transfer—not just repeated contexts.
3. Add an LLM grader in shadow mode with strict structured output, prompt/model
   versioning, abstention, and evaluation against teacher-double-scored work.
4. Move to PostgreSQL and school identity, then publish evidence events through
   an authenticated, idempotent integration consumed by the progress tracker.
5. Add item-quality analytics (difficulty, discrimination, distractors, time,
   ambiguity reports, and teacher overrides) with wide-uncertainty warnings for
   small cohorts.
