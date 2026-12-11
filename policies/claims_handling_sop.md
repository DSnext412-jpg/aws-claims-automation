# Claims Handling Standard Operating Procedure

Document: SOP-CLM-07 | Version 6.1 | Owner: Claims Operations
Applies to all automated and assisted claim handling. Illustrative content for
the POC.

## 1. Intake and triage

### SOP-1.1 Automated first pass

Every claim document is classified, key fields are extracted, and a coverage
triage is drafted. Automation may only propose a decision; a human owns the
final coverage decision for anything flagged for review.

### SOP-1.2 Straight-through processing criteria

A claim may be auto-approved only when all critical fields are present, every
extracted value is grounded in the document, the summary passes validation, and
no fraud indicator is present. The POC threshold for straight-through
processing is a minimum validation score of 0.85.

## 2. Human review triggers

### SOP-2.1 Mandatory review

The following always require adjuster review: missing policy number, missing or
implausible claimant name, missing incident date, claim amount above delegated
authority, conflicting dates, a coverage position of not covered, and any model
output that fails JSON parsing or safety checks.

### SOP-2.2 Fraud indicators

Adjusters should look for duplicate invoices, repair estimates far above market
value, incidents reported long after the event, staged accident patterns and
inconsistent descriptions between the form and the evidence.

## 3. Data protection

### SOP-3.1 Personal data minimisation

Only claim fields required for assessment are extracted. National identifiers,
contact details and payment data must be redacted before summaries are shown to
third parties or stored in analytics datasets. Retention is seven years.

### SOP-3.2 Audit trail

Every automated decision must record the model identifier, prompt version,
document hash, validation outcome and reviewer action. Prompts and models are
versioned; changing either requires re-running the regression suite.

## 4. Service levels

### SOP-4.1 Turnaround targets

First response within 4 business hours, decision within 2 business days for
straight-through claims and 5 business days for referred claims. Travel medical
reimbursements are targeted at 10 business days.

## 5. Model and vendor management

### SOP-5.1 Model change control

A model may only be promoted to production after passing the evaluation
harness on the golden claim set, with no regression in critical-field accuracy
and no increase in unsafe output. Production traffic is sampled monthly and
reviewed by the claims QA team.
