# CorpusDesk

CorpusDesk is a private workspace for scholarly literature, built for the DSAI 523 Cloud Computing and Distributed Systems mini-project. Search Crossref, screen a journal, review a DOI shortlist, organize your reading with statuses, notes, and tags, and export BibTeX citations or a CSV of your queue. Each saved paper keeps its abstract, citation count, and topics, so a library of hundreds of papers stays searchable by full text. Collections, a drag-and-drop board, bulk actions, and optional Claude summaries help you work through it. Saved searches rerun every morning on Google Cloud Scheduler and collect newly registered papers in an inbox. Reimporting a paper preserves your notes, tags, and reading status. Accounts are protected by hashed passwords, expiring tokens, a failed-login lockout, password change, sign-out everywhere, and self-service account deletion. Administrators get a separate view of accounts, lockouts, and an audit log.

[Open CorpusDesk](https://paper-queue-api-joe6hugpiq-ew.a.run.app/app) · [Deployed service health](https://paper-queue-api-joe6hugpiq-ew.a.run.app/)

## For the instructor: try it yourself

1. Open [CorpusDesk](https://paper-queue-api-joe6hugpiq-ew.a.run.app/app) and choose **Create an account**. Pick any username (3–30 letters, digits, or underscores) and a password of at least 10 characters that does not contain the username.
2. Log in. Your library is empty and private to you. Press **Load sample papers** to import eight well-known papers on cloud systems, AI, and data science, or search Crossref yourself.
3. Things to try:
   - open **Details** on a paper for its abstract, citations, topics, and citations to copy;
   - add tags and notes;
   - press **B** for the board and drag cards between columns;
   - search your library;
   - save a search under **Saved searches**, then come back the next morning to see what Cloud Scheduler found.

   Press **?** for help. The **API inspector** on the right shows every REST call with its status code.
4. Sessions last one hour; log in again afterwards. **Account** lets you change the password or delete the account with all of its data.

## Screen a journal or review a shortlist

After logging in, open **Screen a journal**, look up its title, and select the journal by its ISSN. Enter a topic, publication date range, or comma-separated title phrases to exclude. CorpusDesk searches up to 20 journal articles in Crossref for that screening run. Read the candidate metadata and use the DOI links to check the papers before selecting what to save. Topic relevance comes from Crossref's metadata search, and title exclusions apply to the returned results.

To use a shortlist from a research agent, ask for one bare DOI or `doi.org` link per line. Paste up to 10 in **Review a DOI shortlist**, preview the matches and any lookup errors, then select the papers to save. Preview reuses your saved bibliographic metadata and looks up new DOIs in Crossref. Both modes keep candidates separate from your reading queue until you choose **Save selected**. A paper already in your queue keeps its reading status and notes.

## Organize your queue

Each saved paper has a reading status, private notes, and up to 8 tags such as `thesis` or `chapter-2`. Above the queue, a progress bar shows how much of it you have read. Filter the queue by text, status, or tag, sort it by save date, update date, title, or publication year, and export the papers currently shown as a CSV file. CSV cells that a spreadsheet would run as a formula are prefixed with an apostrophe. Press `/` to jump to search. The interface follows the system light or dark theme and honours reduced-motion settings.

Open **Account** in the header to see when the session ends, change the password, sign out of every session, or delete the account with all of its papers.

## Build a searchable library

- **Details.** Each card's **Details** button opens the paper with its abstract, citation count, topics, a free full-text link when OpenAlex knows one, an APA citation, and BibTeX. The abstract comes from Crossref at import. When Crossref has none, CorpusDesk asks [OpenAlex](https://openalex.org/) the first time you open the paper and stores the result.
- **Search your library.** The queue search box looks through titles, authors, tags, topics, journals, notes, abstracts, and AI summaries. Every word must match. Results are ranked by where they match (a title hit outranks an abstract hit) and show a highlighted snippet.
- **Collections.** Group papers for a chapter, course, or project. A paper can be in several collections, and deleting a collection never deletes its papers.
- **Board and bulk actions.** Switch to **Board** (or press `B`) and drag cards between To read, Reading, and Read. Tick several papers to change their status, tag them, file them, export them, or delete them together. A deletion waits 8 seconds with an **Undo** button before it reaches the server.
- **Progress.** A weekly chart shows how many papers you finished in the last 8 weeks, with a table version for screen readers.
- **Guidance.** A getting-started checklist follows your first steps, every control has a tooltip, and **?** opens help with the keyboard shortcuts (`/` Crossref search, `F` library search, `B` board, `?` help, `Esc` close).

## Saved searches and the new-papers inbox

Save a topic under **Saved searches**, or press **Watch this search** under Crossref results. CorpusDesk runs it at once against the last 30 days, then Google Cloud Scheduler reruns every saved search each morning at 07:00 Istanbul time. Each run asks Crossref for the most relevant journal articles, proceedings papers, and preprints registered since the previous run. Papers you have not seen, saved, or dismissed collect under **New papers**. **+ Save** moves one into your queue, **Dismiss** removes it for good, and **Run now** checks immediately.

Each reader can keep 10 saved searches and 100 waiting papers. The scheduled route, `POST /api/internal/watches/run`, accepts only a Google-signed OIDC identity token issued to the dedicated `paper-queue-scheduler` service account for this service's URL. Any other caller gets `401` or `403`. It runs the least recently checked searches first within a two-minute budget, shares the same Crossref cache and slots as interactive searches, and writes one audit-log entry per run, which administrators see in the admin panel.

## AI summaries (optional)

When the deployment has an Anthropic API key, **Details** offers **Summarize abstract** and **Summarize a PDF**. Claude (`claude-opus-5-5` by default, `SUMMARY_MODEL` to change it) returns a structured summary: main idea, methods, key findings, limitations, takeaways, and keywords. The summary is saved with the paper and becomes part of library search. An uploaded PDF (up to 10 MB) is sent to Claude for that request only and is never stored.

Each reader can request 10 summaries a day (`SUMMARY_DAILY_LIMIT`) and the whole service 100 (`SUMMARY_GLOBAL_DAILY_LIMIT`), so cost has a fixed ceiling. The system prompt tells Claude to treat paper text as data, not instructions, and the reply must match a JSON schema before it is stored. Without a key the buttons are disabled and the rest of CorpusDesk works unchanged.

## Administrator view

An account with `role: "admin"` sees an **Admin** badge and panel. It shows totals (accounts, active sessions, saved papers, new sign-ups, locked usernames, summaries today), a table of accounts with their paper and session counts, current lockouts, and an audit log. An administrator can sign a reader out everywhere, disable or re-enable an account, clear a lockout, or delete an account after re-entering their own password. Readers' papers, notes, and summaries are never shown.

No API route can grant the role. A project owner runs `scripts/set_role.py` with their own Google Cloud credentials. The admin routes re-read the role from Firestore on every request, so revoking it takes effect immediately. A reader who calls an admin route gets `403`, and the attempt is written to the audit log.

## Architecture

```text
Browser app, terminal smoke test, or API client      Cloud Scheduler (daily, OIDC token)
              |                                                  |
              | HTTPS and bearer token                           | HTTPS
              v                                                  v
Google Cloud Run functions, running Flask <-----------------------+
              |                     |
              | runtime IAM         | REST over HTTPS
              v                     v
Firestore in Native mode          Crossref, OpenAlex, and (optional) the Claude API
```

Cloud Run functions terminates HTTPS. The Flask routes authorize each private API request. The dedicated runtime service account uses Application Default Credentials with `roles/datastore.user`. Firestore stores accounts, session digests, account-scoped papers and collections, usage counters, and the audit log. Flask calls Crossref for search, first import, and BibTeX exports, OpenAlex for abstracts, citation counts, and topics, and the Claude API for summaries. The Anthropic key reaches the function from Secret Manager. Cloud Build builds the application and Artifact Registry holds its image.

## Firestore data model

| Document path | Stored fields |
| --- | --- |
| `accounts/{username}` | `password_hash` (salted scrypt), `created_at`, `last_login_at`, `password_changed_at` after a change, and optionally `role: "admin"` and `disabled: true` |
| `sessions/{token_digest}` | `user` (normalized username), `expires_at`. The document ID is the 64-character hex SHA-256 digest of the bearer token. |
| `accounts/{username}/papers/{id}` | `doi`, `title`, `authors`, `year`, `url`, `source`, `status`, `notes`, `tags`, `collections` (IDs), `created_at`, `updated_at`, and `read_at` when first marked read. Library fields: `abstract` with `abstract_source`, and from OpenAlex `openalex_id`, `citations`, `oa_url`, `topics`, `enriched_at`. An AI `summary` map holds the summary sections, `source`, `model`, and `created_at`. The ID is the hex SHA-256 digest of the username, a zero byte, and the normalized DOI. |
| `accounts/{username}/collections/{id}` | `name`, `created_at` |
| `accounts/{username}/watches/{id}` | A saved search: `name`, `query`, `created_at`, `last_run_at`, `last_found`, `runs`, `last_error`, and `seen` (up to 300 DOIs already suggested) |
| `accounts/{username}/alerts/{id}` | A newly found paper: the Crossref fields, `watch_id`, `watch_name`, `found_at`. The ID equals the paper ID the DOI would get when saved. |
| `login_failures/{username}-{window}` | `count` of failed password checks in one 15-minute window, `expires_at` at the end of that window. |
| `usage_counters/{name}-{date}` | Daily AI summary `count` per reader (`summaries-{username}`) and for the service (`summaries-all`), `expires_at` two days later. |
| `audit_log/{auto id}` | `at`, `actor`, `action` (`disable`, `enable`, `sign-out`, `delete`, `unlock`, or `denied`), `target` |

Flask takes the account name from the session and scopes every queue operation to that account's paper subcollection. A create-only Firestore write prevents concurrent imports from overwriting existing notes. Flask rejects tokens as soon as their one-hour sessions expire. Logout deletes the current session immediately. Firestore TTL policies on `sessions.expires_at`, `login_failures.expires_at`, and `usage_counters.expires_at` clean up expired documents asynchronously.

## API

Send JSON to routes with a body. Private routes require `Authorization: Bearer <token>`. All API responses disable caching. Error responses contain `error` and `status`. Authentication failures also supply `WWW-Authenticate: Bearer`.

| Method and path | Action | Success |
| --- | --- | --- |
| `GET /` | Check that the process is serving | `200` |
| `GET /app` | Open the browser interface | `200` |
| `POST /api/auth/register` | Create an account with `username` and `password` | `201` |
| `POST /api/auth/login` | Return a one-hour bearer token | `200` |
| `POST /api/auth/logout` | Revoke the current bearer token | `204` |
| `GET /api/auth/session` | Show the signed-in username, token expiry, `role` (`reader` or `admin`), and enabled `features` | `200` |
| `POST /api/auth/logout-all` | Revoke every token of the current account | `204` |
| `POST /api/auth/password` | Change the password with `current_password` and `new_password`, then revoke every token | `204` |
| `DELETE /api/auth/account` | Delete the account, its papers, and its tokens after confirming `password` | `204` |
| `GET /api/search?q=serverless%20computing` | Search Crossref, with optional positive `rows` capped at 10 | `200` |
| `GET /api/journals?q=systems%20and%20software` | Find journals by title and list their ISSNs | `200` |
| `GET /api/journals/{issn}/works` | Screen the journal using optional `q`, `from`, `to`, and `exclude` | `200` |
| `POST /api/papers/preview` | Resolve a list of up to 10 DOI inputs and report per-item errors and duplicates | `200` |
| `POST /api/papers` | Import by DOI | `201` new, `200` existing |
| `GET /api/papers` | List the current account's papers, with optional `status`, `tag`, and `collection` filters. With `q`, run a ranked full-text search and add `score` and a `match` snippet to each item. Abstracts and summaries are left out of lists. | `200` |
| `GET /api/papers/{id}` | Retrieve one saved paper | `200` |
| `GET /api/papers/{id}/bibtex` | Download an `application/x-bibtex` attachment for a paper saved in the current account | `200` |
| `PATCH /api/papers/{id}` | Update `status`, `notes`, `tags`, `collections`, or a combination | `200` |
| `DELETE /api/papers/{id}` | Remove one saved paper | `204` |
| `POST /api/papers/{id}/enrich` | Add the OpenAlex abstract (when missing), citation count, open-access link, and topics | `200` |
| `POST /api/papers/{id}/summary` | Summarize with Claude from the saved abstract (empty or JSON body) or from a PDF (`multipart/form-data` field `pdf`) | `200` |
| `DELETE /api/papers/{id}/summary` | Remove the stored summary | `204` |
| `GET /api/summaries/usage` | Show whether summaries are enabled and how many remain today | `200` |
| `GET /api/collections` | List the account's collections | `200` |
| `POST /api/collections` | Create a collection with `name` | `201` with `Location` |
| `PATCH /api/collections/{id}` | Rename a collection | `200` |
| `DELETE /api/collections/{id}` | Delete a collection and remove it from its papers, which stay saved | `204` |
| `GET /api/watches` | List the account's saved searches | `200` |
| `POST /api/watches` | Save a search with `query` and an optional `name`, then run it once; the body reports `new_alerts` and any `run_error` | `201` with `Location` |
| `POST /api/watches/{id}/run` | Run one saved search now | `200` |
| `DELETE /api/watches/{id}` | Delete a saved search and the unsaved papers it found | `204` |
| `GET /api/alerts` | List newly found papers, newest first | `200` |
| `DELETE /api/alerts/{id}` | Dismiss one newly found paper | `204` |
| `POST /api/internal/watches/run` | Rerun every saved search; Cloud Scheduler only, with a Google OIDC token | `200` |
| `GET /api/admin/overview` | Administrator totals | `200` |
| `GET /api/admin/users` | Accounts with role, status, paper and session counts, and dates | `200` |
| `PATCH /api/admin/users/{username}` | Disable (also revoking sessions) or re-enable a reader with `{"disabled": true}` | `200` |
| `POST /api/admin/users/{username}/logout` | Revoke every session of a reader | `204` |
| `DELETE /api/admin/users/{username}` | Delete a reader and their data after the administrator's own `password` | `204` |
| `GET /api/admin/lockouts` | List usernames locked by failed sign-ins | `200` |
| `DELETE /api/admin/lockouts/{username}` | Clear a lockout | `204` |
| `GET /api/admin/audit` | The newest audit entries, `limit` up to 50 | `200` |
| `GET /api/stats` | Count the current account's papers as `{"to_read":0,"reading":0,"read":0}` | `200` |

### Error responses

| HTTP status | When it applies |
| --- | --- |
| `400 Bad Request` | Invalid JSON or invalid fields, such as an unrecognized reading status, a malformed DOI or tag, an unknown collection, missing search terms, an upload that is not a PDF, or a new password that is too short or contains the username. |
| `401 Unauthorized` | Incorrect login credentials or a missing, invalid, expired, or revoked bearer token. |
| `403 Forbidden` | The current password sent to confirm a password change or account deletion is wrong (the session stays valid), a reader called an administrator route, or a disabled account tried to sign in. |
| `404 Not Found` | The route, paper, collection, or account is missing, the requested paper belongs to another account, or Crossref cannot find the DOI. |
| `405 Method Not Allowed` | The route does not support the requested method. The response includes `Allow`. |
| `409 Conflict` | The username or collection name already exists, the 50-collection limit is reached, a competing operation removed a record during import, a summary was requested for a paper without an abstract or PDF, or an administrator tried to change their own or another administrator's account. |
| `413 Content Too Large` | A request body exceeds 32 KiB, or a PDF upload exceeds 10 MB. |
| `415 Unsupported Media Type` | A route that accepts JSON receives an unsupported content type. |
| `422 Unprocessable Content` | Claude could not read the PDF or declined to summarize it. |
| `429 Too Many Requests` | Five password checks for one username failed in the current 15-minute window, or the daily AI summary limit is reached. `Retry-After` gives the seconds to wait. |
| `500 Internal Server Error` | An unexpected application failure occurred. |
| `502 Bad Gateway` | Crossref, OpenAlex, or Claude returned unexpected, invalid, or truncated data. |
| `503 Service Unavailable` | Crossref, OpenAlex, or Claude timed out, failed, or rate-limited the request, every Crossref slot stayed busy for 10 seconds, or AI summaries are not configured. `Retry-After` gives a suggested wait in seconds. |

To search, call `GET /api/search?q=serverless%20computing&rows=1` with a bearer token. The response contains `query` and `items`. Each item includes `doi`, `title`, `authors`, `year`, `url`, and `source`.

For journal screening, use `GET /api/journals/0164-1212/works?q=microservices&from=2020-01-01&to=2025-12-31`. Review the returned `items` before saving their DOIs through the import endpoint. `from` and `to` use `YYYY-MM-DD`. For a DOI shortlist, send `{"dois":["10.1038/nphys1170","https://doi.org/10.1016/j.jss.2023.111670"]}` to `POST /api/papers/preview`. The response includes `items`, `errors` with the original input and an error message, and a `duplicates` count. Preview creates no paper records.

To import, send `{"doi":"10.1038/nphys1170"}` to `POST /api/papers`. A new import returns `201` with a `Location` header, the Crossref fields, a paper ID, status `to_read`, an empty note, and timestamps. Repeating the call returns the stored record with `200`. Other valid statuses are `reading` and `read`.

Login returns the bearer token once. The browser keeps it in memory for the current page and shows method, path, HTTP status, and timing in the API inspector. The BibTeX endpoint checks ownership before contacting Crossref for a citation.

## Security

| Threat | Control | Where |
| --- | --- | --- |
| Eavesdropping or downgrade | Cloud Run serves only HTTPS and redirects HTTP. Every response sends `Strict-Transport-Security`. | Cloud Run, `main.py` |
| Stolen password database | Passwords are stored only as salted scrypt hashes. Login spends the same scrypt work for unknown usernames. | `auth.py` |
| Stolen session database | Tokens are random 256-bit values returned once. Firestore stores only their SHA-256 digest and a one-hour expiry. | `auth.py` |
| Password guessing | Five failed checks per username in a 15-minute window return `429` with `Retry-After`. Passwords need 10-128 characters and must not contain the username. | `auth.py` |
| Lost or shared device | Logout, sign out everywhere, and password change revoke tokens immediately. | `auth.py` |
| Access to another reader's data | The username comes only from the server-side session. Every paper path is built under `accounts/{username}`, and another reader's paper returns the same `404` as a missing one. | `papers.py` |
| Destructive account actions | Password change and account deletion require the current password. A wrong password returns `403`. | `auth.py` |
| Cross-site scripting and clickjacking | The browser renders all data as text, never as HTML. A strict Content-Security-Policy allows only same-origin scripts and styles. `X-Frame-Options` and `frame-ancestors` block framing. | `web/corpusdesk/`, `main.py` |
| Token leakage in the browser | The token stays in page memory only, not in storage or cookies. The API inspector hides authentication responses, request bodies, and headers. `Referrer-Policy: no-referrer` and `Cache-Control: no-store` apply. | `web/corpusdesk/app.js`, `main.py` |
| Spreadsheet formula injection | CSV export prefixes cells that start with `=`, `+`, `-`, `@`, tab, or carriage return. | `web/corpusdesk/app.js` |
| Malformed input and oversized requests | JSON bodies are limited to 32 KiB. Routes validate types, lengths, DOIs, ISSNs, tags, and dates. Crossref calls use fixed hosts, timeouts, and no redirects. | `main.py`, `papers.py`, `crossref.py` |
| Resource exhaustion and runaway cost | Cloud Run caps the service at 5 instances of 20 concurrent requests. Crossref calls share a fixed number of slots per instance, so a burst of users cannot flood the provider. | Cloud Run, `crossref.py` |
| Privilege escalation | Admin routes require `role: "admin"` read from Firestore on every request. No route can grant the role, administrators cannot change other administrators or themselves, and deleting an account needs the administrator's own password. Refused attempts and every admin action go to `audit_log`. | `auth.py`, `admin.py` |
| Disabled or compromised reader | Disabling an account revokes its sessions and blocks sign-in with `403`. | `admin.py`, `auth.py` |
| Prompt injection through paper text | Paper text goes to Claude as untrusted data under a fixed system prompt. The reply must match a JSON schema, and each field is length-limited and rendered as text. | `summaries.py` |
| AI cost abuse | Daily per-reader and service-wide summary limits, counted in Firestore before Claude is called. PDFs are limited to 10 MB and the summary route alone accepts large bodies. | `summaries.py` |
| Forged scheduled runs | The scheduler route verifies Google's signature, the audience (this service's URL), and that the token belongs to `paper-queue-scheduler`. That account holds no project roles. | `watches.py`, Cloud Scheduler |
| Secret handling | The Anthropic key is stored in Secret Manager and exposed only to the runtime service account, never to the browser or the repository. | Secret Manager |
| Database exposure | Only the dedicated runtime service account holds `roles/datastore.user`. It uses no user-managed key, and anonymous Firestore requests return `403`. | Google Cloud IAM |

The lockout counts guesses per username, so an attacker can lock a known username for up to 15 minutes. This trade-off is common for small services. A larger deployment would add per-client limits at a gateway.

## Many simultaneous readers

Each Cloud Run instance serves up to 20 requests at once on gunicorn threads, and Cloud Run starts up to 5 instances. Account, queue, and session routes only touch Firestore, so they run in parallel. Firestore `create()` is atomic: two simultaneous registrations of one username yield one `201` and one `409`, and two simultaneous imports of one DOI yield one `201` and one `200` with the same record.

Crossref limits each anonymous client to one request at a time, or three in the polite pool. `crossref.py` keeps readers within that limit:

- **Shared metadata cache.** Search results, journal lists, and DOI metadata are public, so each instance keeps them for 10 minutes in a bounded in-memory cache of 512 entries. Callers receive copies. Notes, statuses, and other account data are never cached.
- **One fetch per key.** When several readers miss the cache for the same DOI or query at once, one of them calls Crossref and the rest reuse its answer.
- **Upstream slots.** Each instance allows 1 Crossref request at a time, or 3 when `CROSSREF_MAILTO` is set. `CROSSREF_CONCURRENCY` overrides this from 1 to 10. A request that waits 10 seconds for a slot gets `503` with `Retry-After: 5`.
- **Short retry.** A Crossref `429` with a wait of up to 2 seconds is retried once. Longer waits return `503` with `Retry-After`.

`scripts/load_test.py` checks this against a deployment. It runs many disposable readers through registration, sign-in, search, a simultaneous double import of the same DOI, an update, and a listing. It checks that each reader sees only its own paper and note. Then it deletes every account it created.

```powershell
& .\.venv\Scripts\python.exe scripts\load_test.py --base-url $BaseUrl --users 10
```

Measured against the live service on 7 December 2026 from a single client machine:

| Deployment | Readers | Requests | Errors | Median | 95th percentile |
| --- | --- | --- | --- | --- | --- |
| Before: 2 instances, 1 request each, no cache | 10 | 91 | one `503` on a Crossref search | 1,620 ms | 4,283 ms |
| After: 5 instances, 20 requests each, shared cache and slots | 10 | 91 | none | 386 ms | 1,548 ms |
| After | 25 | 226 | none | 345 ms | 3,132 ms |

## Run locally

Requirements are Python 3.13 and a Google Cloud project with an existing Firestore Native database. Sign in locally with Application Default Credentials if you want local routes to use that database.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
gcloud auth application-default login
$env:GOOGLE_CLOUD_PROJECT = '<your-project-id>'
& .\.venv\Scripts\python.exe -m flask --app main run --port 8080
```

Set `CROSSREF_MAILTO` to an approved public contact if you want to use the Crossref polite pool, which also raises the Crossref slots per instance from 1 to 3. Without it, the demo uses the public API with an identifying user agent.

## Deploy on Google Cloud

Set `$ProjectId` to a billing-enabled project you can deploy to, and `$Region` to the intended Cloud Run functions region. Enable Cloud Run, Cloud Functions, Cloud Build, Artifact Registry, Firestore, and IAM. Create a Firestore Native database if the project has none. Confirm the default Cloud Build identity and give it `roles/run.builder` if required by the project. Create `paper-queue-run` and give that service account `roles/datastore.user`.

Run from the repository root:

```powershell
$ProjectId = '<your-project-id>'
$Region = 'europe-west1'
$Runtime = "paper-queue-run@$ProjectId.iam.gserviceaccount.com"
$Commit = (git rev-parse HEAD).Trim()
gcloud functions deploy paper-queue-api --gen2 --project=$ProjectId --region=$Region `
  --runtime=python313 --source=. --entry-point=paper_queue_http --trigger-http `
  --allow-unauthenticated --service-account=$Runtime --cpu=1 --memory=1Gi `
  --concurrency=20 --max-instances=5 --timeout=180 `
  --update-env-vars "BUILD_SHA=$Commit,THREADS=20,SCHEDULER_SERVICE_ACCOUNT=$Scheduler,SCHEDULER_AUDIENCE=$BaseUrl"
```

`$Scheduler` is `paper-queue-scheduler@$ProjectId.iam.gserviceaccount.com` and `$BaseUrl` is the service URL. On a first deploy, leave out the two scheduler variables, read the URL, then deploy again with them:

```powershell
$BaseUrl = gcloud functions describe paper-queue-api --gen2 --project=$ProjectId `
  --region=$Region --format='value(serviceConfig.uri)'
```

Create the daily job for saved searches. The scheduler account needs no project role, because the application itself verifies its identity token.

```powershell
gcloud services enable cloudscheduler.googleapis.com --project=$ProjectId
gcloud iam service-accounts create paper-queue-scheduler --project=$ProjectId `
  --display-name='CorpusDesk saved-search scheduler'
gcloud scheduler jobs create http corpusdesk-saved-searches --project=$ProjectId --location=$Region `
  --schedule='0 7 * * *' --time-zone='Europe/Istanbul' --http-method=POST `
  --uri="$BaseUrl/api/internal/watches/run" --attempt-deadline=180s `
  --oidc-service-account-email=$Scheduler --oidc-token-audience=$BaseUrl
gcloud scheduler jobs run corpusdesk-saved-searches --project=$ProjectId --location=$Region  # run once now
```

Public ingress permits requests to reach Flask. Application routes enforce bearer tokens and ownership. Use the Cloud Run service URL printed by the final command as the base URL so relative `Location` headers work directly. The public health response reports the deployed Git commit.

The Cloud Run resource is named `paper-queue-api` because the project was first deployed as Paper Queue. The public app is CorpusDesk.

Enable expiration cleanup for the session, failed-login, and usage-counter collection groups in the default Firestore database.

```powershell
gcloud firestore fields ttls update expires_at --collection-group=sessions --enable-ttl --project=$ProjectId
gcloud firestore fields ttls update expires_at --collection-group=login_failures --enable-ttl --project=$ProjectId
gcloud firestore fields ttls update expires_at --collection-group=usage_counters --enable-ttl --project=$ProjectId
```

To turn on AI summaries, store an Anthropic API key in Secret Manager, let only the runtime account read it, and redeploy with the same command plus `--set-secrets`. Paste the key at the prompt rather than on the command line.

```powershell
gcloud services enable secretmanager.googleapis.com --project=$ProjectId
Read-Host 'Anthropic API key' -MaskInput | gcloud secrets create anthropic-api-key --data-file=- --project=$ProjectId
gcloud secrets add-iam-policy-binding anthropic-api-key --project=$ProjectId `
  --member="serviceAccount:$Runtime" --role=roles/secretmanager.secretAccessor
# Add to the deploy command above:  --set-secrets=ANTHROPIC_API_KEY=anthropic-api-key:latest
```

Make an existing account an administrator, or turn it back into a reader:

```powershell
& .\.venv\Scripts\python.exe scripts\set_role.py $ProjectId <username> admin
& .\.venv\Scripts\python.exe scripts\set_role.py $ProjectId <username> reader
```

## Verify and demonstrate

```powershell
& .\.venv\Scripts\python.exe -m unittest -v
& .\.venv\Scripts\python.exe scripts\smoke_test.py --base-url $BaseUrl --pause
& .\.venv\Scripts\python.exe scripts\load_test.py --base-url $BaseUrl --users 10
```

Omit `--pause` for a continuous acceptance run. Add `--intake` to check that journal lookup and a mixed DOI shortlist return candidates without adding them to the reading queue. The script creates two disposable accounts and prints methods, paths, statuses, and trimmed JSON samples of paper metadata and queue counts. It also checks tags, the failed-login lockout, password change, sign out everywhere, and account deletion. On a successful run it deletes both test accounts with their papers and sessions, leaving only an expiring failed-login counter.

| Course item | Evidence to show |
| --- | --- |
| REST CRUD | Import, list, read, patch, delete, and confirm the deleted ID returns `404`. |
| External REST service | A live search returns Crossref titles and DOI values. The API also screens journal metadata, previews DOI shortlists, and fetches metadata on first import. |
| External cloud database | At the Firestore pause, open the matching `accounts/{username}/papers/{id}` document and show the saved note and status. |
| Code and README documentation | Review the documented route modules, API contract, and deploy and verification steps. |
| Option 2, HTTPS | Open the Cloud Run HTTPS URL and perform the live requests over TLS. |
| Option 2, hashed authentication | Show the scrypt call and token digest lookup in `auth.py`, wrong-password rejection, the `429` lockout after five failures, and revocation at logout. |
| Option 2, account access management | Bob gets `404` for Alice's paper and its citation. His separate queue has its own counts. A password change or sign out everywhere revokes every token. Account deletion requires the password and removes all of the account's data. |
| Option 2, application roles | Sign in as an administrator to show the badge, account table, lockout unlock, and audit log. Then show a reader getting `403` from `/api/admin/overview` and that refusal appearing in the audit log. |
| Option 3, approved extras | Saved searches run daily by Cloud Scheduler with a verified OIDC token, the searchable library with OpenAlex enrichment and collections, Claude summaries with daily quotas (enabled when an API key is set), and the administrator view with its audit log. |
| Option 2, database role-based access | Show the runtime service account's `roles/datastore.user` grant in Google Cloud IAM. It uses its attached identity without a user-managed key. Anonymous Firestore access returns `403`. [Firestore IAM roles](https://docs.cloud.google.com/firestore/native/docs/security/iam) |

The Firestore IAM grant controls which cloud identity can access the database. Flask checks each user's session and restricts every paper lookup to that user's queue.

### Optional recording walkthrough

This sequence takes about 14 minutes. Open Firestore and sign in with a disposable browser account at `"$BaseUrl/app"` before recording. Start the smoke test with `--pause`.

| Time | What to show |
| --- | --- |
| 0:00–1:00 | Introduce CorpusDesk, the group number, and each member's full name and student ID. Open the browser app over HTTPS, then compare the root health response's commit to `git log -1 --format=%H`. |
| 1:00–3:30 | Screen a journal or run a regular Crossref search. Use the browser inspector to show a candidate's DOI, title, authors, and year. |
| 3:30–6:30 | Step through import `201` with `Location`, the saved paper and BibTeX `200`, and the notes and status update. |
| 6:30–8:30 | At the smoke test's Firestore pause after the update, show its paper document, notes, and status. Show the account subcollection and the session document ID format and expiry. Resume to show the repeat import returning `200` with the preserved note and the count moving from `to_read` to `reading`. |
| 8:30–12:00 | Show the HTTPS origin and security headers, the scrypt and digest calls in `auth.py`, wrong-password rejection, Bob's cross-account `404` responses, and both queues' counts. Show the lockout `429`, the password change revoking both sessions, and account deletion. Open the browser's **Account** panel. Briefly show the runtime account's Firestore role on the IAM page. |
| 12:00–13:30 | Sign in as the administrator: show the overview, the reader's `403` in the audit log, and unlock or disable a test account. Open a paper's **Details** to show the OpenAlex abstract and a stored summary, then search the library for a phrase from it. |
| 13:30–14:15 | Show the README API and data-model tables and the source modules for the documented behavior. |

## Files and references

- `main.py` wires the Flask application, JSON errors, and Cloud Run functions entry point.
- `db.py` shares the Firestore SDK client. `auth.py` implements accounts and bearer tokens.
- `papers.py` implements account-scoped CRUD and shortlist routes. `crossref.py` handles provider calls, abstracts, and DOI normalization. `openalex.py` adds citations, topics, open-access links, and missing abstracts.
- `watches.py` implements saved searches, the new-papers inbox, and the Cloud Scheduler route.
- `library.py` implements collections and ranked library search. `summaries.py` calls Claude with daily quotas. `admin.py` implements the administrator routes and audit log.
- `web/corpusdesk/` contains the same-origin browser workspace: `app.js` for the queue, `intake.js` for journal and shortlist review, `account.js` for the account and security panel, `library.js` for search, collections, bulk actions, the board, and the weekly chart, `details.js` for the paper dialog and summaries, `admin.js` for the administrator panel, `watches.js` for saved searches and the sample library, and `guide.js` for the checklist, help, and shortcuts.
- `scripts/set_role.py` grants or revokes the administrator role. `fake_firestore.py` is an in-memory Firestore stand-in used by `test_library.py`, `test_admin.py`, and `test_summaries.py`; it is not deployed.
- `scripts/smoke_test.py` drives the live checks, and `scripts/load_test.py` runs many readers at once. The `test_*.py` modules verify local API contracts and browser asset serving. `test_security.py` covers the lockout, account security routes, tags, and response headers. `test_capacity.py` covers the shared cache, single fetches, Crossref slots, and the rate-limit retry.
- The password workflow follows the [Flask tutorial](https://flask.palletsprojects.com/en/stable/tutorial/views/) pattern. CorpusDesk uses its own Firestore-backed bearer session and document ownership implementation.
- The deployment and SDK usage follow [Google Cloud's Flask quickstart](https://docs.cloud.google.com/run/docs/quickstarts/build-and-deploy/deploy-python-service) and [Firestore Python examples](https://github.com/GoogleCloudPlatform/python-docs-samples/blob/main/firestore/cloud-client/snippets.py). Metadata comes from the [Crossref REST API](https://api.crossref.org/) and the [OpenAlex API](https://docs.openalex.org/). Summaries use the [Claude API](https://docs.claude.com/) through the official `anthropic` Python SDK.
