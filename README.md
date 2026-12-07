# Paper Queue

Paper Queue is a private research reading list for the DSAI 523 Cloud Computing and Distributed Systems mini-project. Search Crossref, import a paper by DOI, add reading notes, and track your progress. Reimporting an existing paper returns the saved copy and preserves your notes and status.

[Deployed HTTPS API](https://paper-queue-api-joe6hugpiq-ew.a.run.app/)

## Architecture

```text
Terminal smoke test or API client
              |
              | HTTPS and bearer token
              v
Google Cloud Run functions, running Flask
              |                     |
              | runtime IAM         | REST over HTTPS
              v                     v
Firestore in Native mode          Crossref
```

Cloud Run functions terminates HTTPS. The Flask routes authorize each API request. The dedicated runtime service account uses Application Default Credentials with `roles/datastore.user`. Firestore stores accounts, session digests, and account-scoped papers. Crossref is called server-side for both search and first import. Cloud Build builds the application and Artifact Registry holds its image.

## API

Send JSON to routes with a body. Private routes require `Authorization: Bearer <token>`. All API responses disable caching. Error responses contain `error` and `status`. Authentication failures also supply `WWW-Authenticate: Bearer`.

| Method and path | Action | Success |
| --- | --- | --- |
| `GET /` | Check that the process is serving | `200` |
| `POST /api/auth/register` | Create an account with `username` and `password` | `201` |
| `POST /api/auth/login` | Return a one-hour bearer token | `200` |
| `POST /api/auth/logout` | Revoke the current bearer token | `204` |
| `GET /api/search?q=serverless%20computing` | Search Crossref, with optional `rows` from 1 to 10 | `200` |
| `POST /api/papers` | Import by DOI | `201` new, `200` existing |
| `GET /api/papers` | List the current account's papers, with optional `status` filter | `200` |
| `GET /api/papers/{id}` | Retrieve one saved paper | `200` |
| `PATCH /api/papers/{id}` | Update `status`, `notes`, or both | `200` |
| `DELETE /api/papers/{id}` | Remove one saved paper | `204` |

To search, call `GET /api/search?q=serverless%20computing&rows=1` with a bearer token. The response contains `query` and `items`. Each item includes `doi`, `title`, `authors`, `year`, `url`, and `source`.

To import, send `{"doi":"10.1038/nphys1170"}` to `POST /api/papers`. A new import returns `201` with a `Location` header, the Crossref fields, a paper ID, status `to_read`, an empty note, and timestamps. Repeating the call returns the stored record with `200`. Other valid statuses are `reading` and `read`.

Accounts use salted scrypt password hashes. Login returns the token once and stores a SHA-256 digest with the session's expiration. A logout revokes that digest. Flask derives the account from the session and always constructs the paper path under `accounts/{username}/papers`. A lookup of another account's paper returns the same `404` as a missing record. The create-only Firestore write prevents an import from overwriting existing notes, including when two requests arrive together.

## Run locally

Requirements are Python 3.13 and a Google Cloud project with an existing Firestore Native database. Sign in locally with Application Default Credentials if you want local routes to use that database.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
gcloud auth application-default login
$env:GOOGLE_CLOUD_PROJECT = '<your-project-id>'
& .\.venv\Scripts\python.exe -m flask --app main run --port 8080
```

Set `CROSSREF_MAILTO` to an approved public contact if you want to use the Crossref polite pool. Without it, the demo uses the public API with an identifying user agent.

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
  --allow-unauthenticated --service-account=$Runtime --memory=512Mi --max-instances=2 `
  --update-env-vars "BUILD_SHA=$Commit"
$BaseUrl = gcloud functions describe paper-queue-api --gen2 --project=$ProjectId `
  --region=$Region --format='value(serviceConfig.uri)'
```

Public ingress permits requests to reach Flask. Application routes enforce bearer tokens and ownership. Use the Cloud Run service URL printed by the final command as the base URL so relative `Location` headers work directly. The public health response reports the deployed Git commit.

## Verify and demonstrate

```powershell
& .\.venv\Scripts\python.exe -m unittest -v
& .\.venv\Scripts\python.exe scripts\smoke_test.py --base-url $BaseUrl --pause
```

Omit `--pause` for a continuous acceptance run. The script uses disposable accounts. It prints methods, paths, statuses, and selected reading data. It removes the test papers and revokes the tokens at the end.

| Course item | Evidence to show |
| --- | --- |
| REST CRUD | Import, list, read, patch, delete, and confirm the deleted ID returns `404`. |
| External REST service | A live search returns Crossref titles and DOI values. The API fetches metadata from Crossref on first import. |
| External cloud database | During the paused demo, open Firestore and inspect the matching `accounts/{username}/papers/{id}` document after a patch. |
| Code and README documentation | Review the documented route modules, API contract, and deploy and verification steps. |
| Option 2, HTTPS | Open the Cloud Run HTTPS URL and perform the live requests over TLS. |
| Option 2, hashed authentication | Show the scrypt call and token digest lookup in `auth.py`, wrong-password rejection, and revocation at logout. |
| Option 2, account access management | Alice's note survives an attempted edit by Bob. Bob can save the same DOI in a separate queue. |

## Files and references

- `main.py` wires the Flask application, JSON errors, and Cloud Run functions entry point.
- `db.py` shares the Firestore SDK client. `auth.py` implements accounts and bearer tokens.
- `papers.py` implements account-scoped CRUD. `crossref.py` handles the provider and DOI normalization.
- `scripts/smoke_test.py` drives the live checks. `test_api.py` and `test_health.py` verify local API contracts.
- The password workflow follows the [Flask tutorial](https://flask.palletsprojects.com/en/stable/tutorial/views/) pattern. Paper Queue uses its own Firestore-backed bearer session and document ownership implementation.
- The deployment and SDK usage follow [Google Cloud's Flask quickstart](https://docs.cloud.google.com/run/docs/quickstarts/build-and-deploy/deploy-python-service) and [Firestore Python examples](https://github.com/GoogleCloudPlatform/python-docs-samples/blob/main/firestore/cloud-client/snippets.py). Metadata comes from the [Crossref REST API](https://api.crossref.org/).
