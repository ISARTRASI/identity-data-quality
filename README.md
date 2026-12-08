# Identity Data Quality Lab

A local portfolio exercise showing how to turn inconsistent application data into testable business rules. It uses fictional identifiers, Python and SQLite. The starter was AI-assisted; this is a learning project, not a bank integration or a production identity system.

## Business rules

| Scenario | Expected behavior |
| --- | --- |
| One fictional customer key arrives in two supported formats | Both map to one customer record. Multiple applications can still belong to that customer. |
| A caller retries an identical request with the same idempotency key | The API returns the original application instead of creating another. |
| The same request key arrives with a different normalized payload | The API rejects the conflict. |
| An operator skips the review step | The API refuses the transition; status and history stay consistent. |
| Application status changes | The status and audit event are committed together. |

```mermaid
flowchart LR
    A[Application request] --> B[Validate and normalize]
    B --> C[Check request key]
    C --> D[Save customer and application]
    D --> E[Operator review]
    E --> F[Update status and audit history]
    F --> G[SQL quality metrics]
```

A customer can have many applications; an application can have many audit events. The quality report flags an application when its current status disagrees with its most recent event.

## Run locally

Requires Python 3.10+ and no third-party packages.

```sh
python3 -m unittest -v
python3 app.py --port 8000
```

Submit a fictional application:

```sh
curl -i http://127.0.0.1:8000/applications \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: demo-key-0001' \
  -d '{"fictional_key":"fiction-0001","product":"demo_credit"}'
```

Expect HTTP 201 the first time and HTTP 200 on an identical retry. With the same key and a different valid product, expect HTTP 409. See [sample requests](samples.json) and [automated tests](test_app.py).

The API binds to localhost and has a demonstration-only operator token. Do not feed real identities or expose the service to the internet.

## Next milestone

Add completeness and review-age metrics on a seeded dataset. Document the denominator and the time boundary, then add tests for missing events and applications exactly at the time cutoff.
