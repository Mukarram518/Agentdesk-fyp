\# AgentDesk — API Design



\*\*Project:\*\* AgentDesk

\*\*Document:\*\* API Design

\*\*Version:\*\* 1.0

\*\*Status:\*\* Approved Development Baseline

\*\*Related Documents:\*\*



\* `00\_MASTER\_DEVELOPMENT\_BLUEPRINT.md`

\* `01\_PROJECT\_SCOPE.md`

\* `02\_ARCHITECTURE.md`

\* `03\_TECH\_STACK.md`

\* `04\_DATABASE\_DESIGN.md`



\---



\## 1. Purpose



This document defines the API architecture and communication contracts for AgentDesk.



The API is responsible for communication between:



\* Next.js frontend

\* Web chat widget

\* Voice simulator

\* FastAPI backend

\* AI orchestrator

\* Agent services

\* PostgreSQL database

\* Redis/background workers

\* Google Calendar

\* WhatsApp Business Cloud API

\* AI providers

\* Speech-to-text and text-to-speech providers

\* File storage



The API must follow the architecture defined in the SRS, SDD, Master Development Blueprint, Architecture Design, and Database Design.



This document is an implementation guide.



\---



\# 2. API Architecture



AgentDesk uses a REST API for normal application operations and WebSockets for real-time voice communication.



```text

&#x20;                   ┌─────────────────────┐

&#x20;                   │     Next.js Web      │

&#x20;                   └──────────┬──────────┘

&#x20;                              │

&#x20;                              │ HTTPS REST

&#x20;                              ▼

&#x20;                   ┌─────────────────────┐

&#x20;                   │    FastAPI API      │

&#x20;                   │      /api/v1        │

&#x20;                   └──────────┬──────────┘

&#x20;                              │

&#x20;             ┌────────────────┼────────────────┐

&#x20;             │                │                │

&#x20;             ▼                ▼                ▼

&#x20;       Application        Orchestrator      Services

&#x20;         Services             │                │

&#x20;             │                │                │

&#x20;             └────────┬───────┴────────┬───────┘

&#x20;                      │                │

&#x20;                      ▼                ▼

&#x20;                PostgreSQL           Redis

&#x20;                  + pgvector

```



External systems:



```text

FastAPI

&#x20; │

&#x20; ├── LLM Provider

&#x20; ├── Embedding Provider

&#x20; ├── Deepgram

&#x20; ├── ElevenLabs

&#x20; ├── Google Calendar

&#x20; ├── WhatsApp

&#x20; ├── Email Provider

&#x20; └── S3-compatible Storage

```



\---



\# 3. API Base URL



All normal application endpoints use:



```text

/api/v1

```



Example:



```text

GET /api/v1/auth/me

GET /api/v1/business

GET /api/v1/conversations

POST /api/v1/knowledge

```



The production API base URL is environment-dependent.



Example:



```text

https://api.example.com/api/v1

```



The frontend must obtain the API base URL from environment configuration.



It must not hard-code production URLs inside components.



\---



\# 4. API Versioning



The initial API version is:



```text

v1

```



Base path:



```text

/api/v1

```



Breaking API changes require a new version.



Example:



```text

/api/v2

```



Non-breaking additions may remain within `v1`.



Examples of non-breaking changes:



\* adding an optional response field

\* adding a new endpoint

\* adding an optional request parameter



Breaking changes include:



\* removing an existing field

\* changing the meaning of an existing field

\* changing required request parameters

\* changing response structure incompatibly



\---



\# 5. Transport Requirements



Normal API communication must use HTTPS in production.



Requirements:



\* HTTPS

\* TLS

\* JSON request/response bodies

\* UTF-8 encoding

\* REST conventions

\* WebSockets for voice streaming

\* multipart/form-data for file uploads



Development may use:



```text

http://localhost

```



Production must use:



```text

https://

```



\---



\# 6. Authentication



AgentDesk supports:



1\. Email/password authentication

2\. Google sign-in



Authentication is handled by the backend.



The frontend must never directly authenticate against the database.



\---



\# 7. Session Behavior



The backend creates an authenticated session after successful login.



Production authentication should use secure cookies or an equivalent secure access/refresh-token architecture.



For cookie-based authentication:



```text

HttpOnly

Secure

SameSite

```



must be configured appropriately.



Authentication credentials must never be stored in:



\* localStorage

\* source code

\* GitHub

\* frontend environment variables exposed to the browser



\---



\# 8. Authentication Endpoints



\## 8.1 Register



```http

POST /api/v1/auth/register

```



Request:



```json

{

&#x20; "email": "owner@example.com",

&#x20; "password": "StrongPassword123!"

}

```



Response:



```json

{

&#x20; "user": {

&#x20;   "id": "uuid",

&#x20;   "email": "owner@example.com",

&#x20;   "verified": false

&#x20; }

}

```



Validation:



\* valid email

\* password policy

\* duplicate email detection

\* password securely hashed using approved password hashing

\* never store plaintext passwords



\---



\## 8.2 Login



```http

POST /api/v1/auth/login

```



Request:



```json

{

&#x20; "email": "owner@example.com",

&#x20; "password": "StrongPassword123!"

}

```



Response:



```json

{

&#x20; "user": {

&#x20;   "id": "uuid",

&#x20;   "email": "owner@example.com"

&#x20; }

}

```



Authentication session/token is established by the backend.



\---



\## 8.3 Logout



```http

POST /api/v1/auth/logout

```



Response:



```json

{

&#x20; "success": true

}

```



The backend invalidates or clears the authenticated session.



\---



\## 8.4 Current User



```http

GET /api/v1/auth/me

```



Response:



```json

{

&#x20; "id": "uuid",

&#x20; "email": "owner@example.com",

&#x20; "verified": true

}

```



\---



\## 8.5 Google Authentication



```http

GET /api/v1/auth/google

```



The backend initiates Google OAuth.



Callback:



```http

GET /api/v1/auth/google/callback

```



The backend:



1\. validates the OAuth response

2\. identifies the owner

3\. creates or retrieves the account

4\. establishes the application session

5\. redirects to the frontend



Google credentials/tokens must never be exposed unnecessarily to the browser.



\---



\# 9. Current Business / Tenant Resolution



AgentDesk is multi-tenant.



Every authenticated owner operates within an authorized business context.



The backend must determine the current business from authenticated server-side state.



The frontend must not be trusted to provide an arbitrary `business\_id`.



Unsafe pattern:



```text

GET /api/v1/businesses/{business\_id}/leads

```



where authorization is not checked.



The backend must always verify:



```text

authenticated user

&#x20;       ↓

authorized business

&#x20;       ↓

requested resource

```



A business ID supplied by the frontend may be used as a reference only after authorization.



\---



\# 10. Tenant Isolation Rule



Every tenant-sensitive query must be scoped to the authorized business.



Example:



```text

SELECT leads

WHERE business\_id = current\_authorized\_business

```



Never:



```text

SELECT leads

```



followed by frontend filtering.



Tenant isolation must be enforced server-side.



This applies to:



\* knowledge

\* conversations

\* messages

\* leads

\* appointments

\* analytics

\* agent configuration

\* uploaded files

\* integrations

\* RAG retrieval



\---



\# 11. Standard Response Format



Successful responses should use predictable JSON structures.



Simple response:



```json

{

&#x20; "data": {}

}

```



List response:



```json

{

&#x20; "data": \[],

&#x20; "pagination": {

&#x20;   "page": 1,

&#x20;   "page\_size": 20,

&#x20;   "total": 100,

&#x20;   "total\_pages": 5

&#x20; }

}

```



Mutation response:



```json

{

&#x20; "data": {},

&#x20; "message": "Operation completed successfully"

}

```



The implementation may simplify responses for specific endpoints where appropriate, but response structures must remain consistent within the API.



\---



\# 12. Error Response Format



Errors should follow a consistent structure.



Example:



```json

{

&#x20; "error": {

&#x20;   "code": "VALIDATION\_ERROR",

&#x20;   "message": "The request contains invalid data.",

&#x20;   "details": {

&#x20;     "email": "Invalid email address."

&#x20;   }

&#x20; }

}

```



Errors must not expose:



\* stack traces

\* database credentials

\* API keys

\* provider secrets

\* internal filesystem paths

\* SQL statements

\* sensitive debugging information



\---



\# 13. Standard HTTP Status Codes



AgentDesk uses standard HTTP status codes.



| Status | Meaning                                  |

| ------ | ---------------------------------------- |

| 200    | Successful request                       |

| 201    | Resource created                         |

| 202    | Accepted for background processing       |

| 204    | Successful request with no response body |

| 400    | Invalid request                          |

| 401    | Authentication required/failed           |

| 403    | Authenticated but not authorized         |

| 404    | Resource not found                       |

| 409    | Conflict                                 |

| 413    | Request/file too large                   |

| 415    | Unsupported media type                   |

| 422    | Validation error                         |

| 429    | Rate limit exceeded                      |

| 500    | Internal server error                    |

| 502    | External provider failure                |

| 503    | Service temporarily unavailable          |



\---



\# 14. Pagination



Large collections must use pagination.



Default:



```text

page=1

page\_size=20

```



Example:



```http

GET /api/v1/conversations?page=1\&page\_size=20

```



The backend must enforce a maximum page size.



Example:



```text

maximum = 100

```



The exact value may be configured without changing the API architecture.



\---



\# 15. Filtering



Endpoints may support filters where useful.



Example:



```http

GET /api/v1/leads?status=hot

```



Conversation example:



```http

GET /api/v1/conversations?channel=whatsapp

```



Date filtering:



```http

GET /api/v1/conversations?from=2026-09-01\&to=2026-09-30

```



All filters must be validated.



\---



\# 16. Sorting



Supported collection endpoints may allow controlled sorting.



Example:



```http

GET /api/v1/leads?sort=created\_at\&order=desc

```



The backend must use an allowlist of sortable fields.



The frontend must not be able to inject arbitrary SQL through sort parameters.



\---



\# 17. Idempotency



Operations that may be retried must support idempotency where necessary.



Examples:



\* appointment creation

\* external webhook processing

\* message processing

\* external integration operations



Example header:



```text

Idempotency-Key: unique-request-id

```



The backend may store idempotency records where required.



Webhook processing must be idempotent.



\---



\# 18. Authentication API Group



```text

/api/v1/auth

```



Endpoints:



```text

POST /register

POST /login

POST /logout

GET  /me

GET  /google

GET  /google/callback

```



\---



\# 19. Business API



Base:



```text

/api/v1/businesses

```



## List & Create Business



```http

GET /api/v1/businesses

POST /api/v1/businesses

```



## Get / Update Current Business & Booking Settings



```http

GET   /api/v1/businesses/current

PATCH /api/v1/businesses/current

GET   /api/v1/businesses/current/notification-settings

PATCH /api/v1/businesses/current/notification-settings

POST  /api/v1/businesses/current/notification-email/send-verification

POST  /api/v1/businesses/current/notification-email/verify

```



Editable business configuration fields include:



* `name`: business display name
* `timezone`: IANA timezone string (default `"Asia/Karachi"`, validated via `zoneinfo`)
* `operating_hours`: structured weekday JSONB schedule (via `/current/booking-settings`)
* `default_appointment_duration_minutes`: positive integer duration in minutes (`1`–`1440`, default `30`)
* `notification_email`: separately configurable owner alert recipient email (independent of AgentDesk login email and Google Calendar account). Defaults/suggests owner login email; alternative emails require verification via `/current/notification-email/send-verification` and `/current/notification-email/verify` before alert delivery is enabled.



The backend determines the authorized business (`require_business_owner` for settings mutations) and never trusts a client-supplied `business_id`.



\## Public Widget Identity \& Allowed Origins (Owner-Only)



```http

GET   /api/v1/businesses/current/widget

PUT   /api/v1/businesses/current/widget

PATCH /api/v1/businesses/current/widget

POST  /api/v1/businesses/current/widget/rotate

```



\* Protected strictly by owner-only authorization (`require_business_owner`) using server-side session business resolution (never trusting client-supplied `business_id`).

\* `public_widget_id` is a server-generated, unique, **non-secret** public identifier for locating the business widget; it is not an authentication credential.

\* `widget_token_version` (starting at `1`) is a monotonic positive integer used for public token revocation/version validation.

\* `allowed_origins` stores up to 20 unique normalized HTTP/HTTPS origins (`normalize_origin()`); malformed entries, wildcards (`*`), `null`, paths, queries, fragments, and unsupported schemes are rejected with HTTP 422. An empty list (`[]`) is valid and denies public widget access by default.

* `POST /api/v1/businesses/current/widget/rotate` atomically generates a new `public_widget_id` and increments `widget_token_version` in a single database transaction, returning the new identifier and version without exposing signing secrets.



## Public Shareable Chat Link & First-Party Hosted Session



```http

Next.js Route:  GET  /chat/{public_widget_id}

Next.js API:    POST /api/public-chat/session

Internal API:   GET  /api/v1/internal/widget/embed-config

Internal API:   POST /api/v1/internal/widget/hosted-session

Public Chat:    POST /api/v1/chat/messages

```



* `/chat/{public_widget_id}` renders inside the isolated public `(widget)` frontend route group without owner session cookies. Next.js SSR fetches sanitized display configuration (`business_name`, `chat_enabled`, `greeting`, `language_priority`) via HMAC-authenticated `GET /api/v1/internal/widget/embed-config` and never exposes `allowed_origins`, `business_id`, or secrets to the browser.

* `POST /api/public-chat/session` enforces same-origin validation on Next.js and exchanges `public_widget_id` through HMAC-authenticated `POST /api/v1/internal/widget/hosted-session` for a short-lived signed `X-Widget-Token` with `is_hosted_link=True` bound strictly to the trusted first-party frontend origin and `widget_token_version`.

* Third-party website embedding (`POST /api/v1/chat/widget/session` and `/widget/embed`) continues to require explicit per-business `allowed_origins` entries (deny-by-default).



\---



\# 20. Agent Configuration API



Base:



```text

/api/v1/agents

```



\## Get Configuration



```http

GET /api/v1/agents/config

```



\## Update Configuration



```http

PUT /api/v1/agents/config

PATCH /api/v1/agents/config

```



Example:



```json

{

&#x20; "voice\_enabled": true,

&#x20; "chat\_enabled": true,

&#x20; "lead\_enabled": true,

&#x20; "voice\_id": "provider-voice-id",

&#x20; "tone": "friendly",

&#x20; "greeting": "Hello! How can I help you?",

&#x20; "language\_priority": \[

&#x20;   "ur",

&#x20;   "en"

&#x20; ]

}

```



The backend validates allowed values.



The AI system must never use configuration belonging to another business.



\---



\# 21. Knowledge Base API



Base:



```text

/api/v1/knowledge

```



\## List Knowledge Entries



```http

GET /api/v1/knowledge

```



\## Create FAQ



```http

POST /api/v1/knowledge

```



Request:



```json

{

&#x20; "question": "What time do you open?",

&#x20; "answer": "We open at 9 AM.",

&#x20; "tags": \[

&#x20;   "hours"

&#x20; ],

&#x20; "language": "en"

}

```



The backend:



1\. validates input

2\. creates the knowledge record

3\. generates embedding

4\. stores the vector

5\. marks embedding status appropriately



\---



\## Get Knowledge Entry



```http

GET /api/v1/knowledge/{knowledge\_id}

```



\## Update Knowledge Entry



```http

PATCH /api/v1/knowledge/{knowledge\_id}

```



If content changes:



```text

embedding\_stale = true

```



The embedding must then be regenerated.



\## Delete Knowledge Entry



```http

DELETE /api/v1/knowledge/{knowledge\_id}

```



\---



\# 22. Knowledge File Upload



```http

POST /api/v1/knowledge/files

```



Content type:



```text

multipart/form-data

```



Allowed document types:



```text

PDF

DOCX

```



Maximum file size:



```text

5 MB

```



Processing flow:



```text

Upload

&#x20; ↓

Validate

&#x20; ↓

Store

&#x20; ↓

Extract text

&#x20; ↓

Clean text

&#x20; ↓

Chunk

&#x20; ↓

Generate embeddings

&#x20; ↓

Store vectors

&#x20; ↓

Mark processing complete

```



Large processing operations may return:



```http

202 Accepted

```



with a processing status.



\---



\# 23. Knowledge File Status



```http

GET /api/v1/knowledge/files/{file\_id}

```



Possible statuses:



```text

uploaded

processing

ready

failed

```



The frontend can poll this endpoint for processing status.



Background processing should be used where appropriate.



\---



\# 24. Chat API



The chat system supports:



\* public embeddable web chat widget (`is\_preview=false`)

\* dashboard chat preview (`is\_preview=true`)



\## Dashboard Preview Token



```http

POST /api/v1/chat/preview-token

```



Owner/admin session-authenticated endpoint returning `{"token": "jwt", "expires\_at": "iso8601"}` (`is\_preview=true`, bound to `business\_id` and `user\_id`). Regular business `member` roles receive HTTP `403`.



\## Submit Chat Message Turn



```http

POST /api/v1/chat/messages

```



* **Headers**: `X-Widget-Token: <jwt>` (primary) or `Authorization: Bearer <jwt>` (query parameter tokens are rejected with `401`). Public tokens also require a matching HTTP `Origin` header (`403` on missing/mismatched origin; no `Referer` fallback).

* **Request** (`ChatMessageRequest`, `extra="forbid"`):



```json

{

&#x20; "conversation\_id": "uuid | null",

&#x20; "message": "What services do you provide?",

&#x20; "request\_id": "uuid"

}

```



  * `message`: 1–2000 trimmed characters.

  * `request\_id`: client-generated UUIDv4 enforced for idempotency per `(business\_id, request\_id)`.



* **Response (`200`, `ChatMessageResponse`)**:



```json

{

&#x20; "conversation\_id": "uuid",

&#x20; "message": {

&#x20;   "id": "uuid",

&#x20;   "role": "assistant",

&#x20;   "content": "We provide...",

&#x20;   "created\_at": "2026-12-01T12:00:00Z"

&#x20; }

}

```



The backend verifies the widget JWT, enforces multi-dimension Redis rate limits, coordinates per-request distributed locking, runs the AI orchestrator cleanly outside long DB transactions, and persists the turn idempotently.



\---



\# 25. Web Chat Widget



The embeddable web widget communicates with:



```text

/api/v1/chat

```



The widget must not receive:



\* database credentials

\* internal provider keys

\* owner session tokens

\* private business configuration



A public widget session must use a controlled business-specific identifier/token mechanism.



The backend determines which business the widget belongs to from trusted configuration.



\## Public Widget Session Exchange (Phase 7A.2.3)



```http

POST /api/v1/chat/widget/session

```



Exchanges a non-secret `public\_widget\_id` and a valid HTTP `Origin` header for a short-lived, origin-bound public widget JWT (`is\_preview=False`).



\* Request: `{"public\_widget\_id": "uuid"}` (`extra="forbid"`; rejects `business\_id`, `user\_id`, or unexpected fields with `422`).

\* Origin requirement: requires a valid HTTP/HTTPS `Origin` header (`403` on missing, empty, `null`, wildcard `*`, malformed, or Referer-only requests).

\* Eligibility checks: business must exist and be active (`404` otherwise), normalized `Origin` must be present in `allowed\_origins` (`403` otherwise), and `agent\_config.chat\_enabled` must be `true` (`403` otherwise).

\* Response (`200`): `{"token": "jwt", "expires\_at": "iso8601"}` where the JWT carries `origin`, `token\_version`, `is\_preview=false`, and no `user\_id`.

\* Rate limiting: atomic Redis Lua fixed-window checks per client IP (`WIDGET\_SESSION\_RATE\_LIMIT\_IP=10` / `60s`) and per `public\_widget\_id` (`WIDGET\_SESSION\_RATE\_LIMIT\_WIDGET=30` / `60s`), returning `429` with `Retry-After` on limit exceedance and failing closed with `503` if Redis is unavailable.

\* Phase 7B parent-loader flow: the customer website loader (`widget-loader.js`, running in an origin listed in `allowed\_origins`) calls `POST /api/v1/chat/widget/session` with `credentials: "omit"` to obtain the origin-bound public JWT before sending chat turns.



\## Chat Message \& Preview Token Rate Limiting (Phase 7A.3.1)



\* `POST /api/v1/chat/messages`: after widget token & origin verification and before acquiring distributed locks or calling `ChatService`, an atomic multi-dimension Redis Lua limiter checks all applicable counters before incrementing:

  \* Public tokens (`is\_preview=False`): Client IP burst (`CHAT\_RATE\_LIMIT\_IP\_BURST=5` / `CHAT\_RATE\_LIMIT\_BURST\_WINDOW\_SECONDS=10`), Client IP sustained (`CHAT\_RATE\_LIMIT\_IP\_SUSTAINED=20` / `60s`), Business sustained (`CHAT\_RATE\_LIMIT\_BUSINESS\_SUSTAINED=120` / `60s`), and Public business origin (`CHAT\_RATE\_LIMIT\_ORIGIN\_SUSTAINED=60` / `60s`, keyed by `business\_id` + verified `origin`).

  \* Preview tokens (`is\_preview=True`): Client IP burst, Client IP sustained, and Business sustained (skips the public-origin bucket).

  \* Idempotent retries (`request\_id` replays) consume rate-limit quota consistently because the check executes before `DistributedLock` and database lookups, preventing retry storms from consuming lock or PostgreSQL capacity.

\* `POST /api/v1/chat/preview-token`: after user authentication (`get\_current\_user`), business resolution, and owner/admin role verification (`401`/`403` preserved), enforces an atomic `60s` Redis Lua limiter across Client IP (`CHAT\_PREVIEW\_RATE\_LIMIT\_IP=15`), authenticated `user.id` (`CHAT\_PREVIEW\_RATE\_LIMIT\_USER=10`), and verified `business.id` (`CHAT\_PREVIEW\_RATE\_LIMIT\_BUSINESS=30`).

\* Both endpoints return `429` with `Retry-After` when exceeded, fail closed with sanitized `503` (`Retry-After: 5`) without in-memory fallback when Redis is unavailable, and resolve client IP via `TRUSTED\_PROXY\_IPS` policy (ignoring arbitrary `X-Forwarded-For` by default).



\## Route-Scoped Widget CORS \& Parent-Loader Transport (Phase 7A.3.2)



\* **Middleware (`RouteScopedCORSMiddleware`)**: separates credentialed dashboard CORS from non-credentialed public widget CORS with zero conflicting CORS layers:

  \* **Dashboard \& management routes** (`/api/v1/auth/\*`, `/api/v1/businesses/\*`, `/api/v1/knowledge/\*`, `/api/v1/agents/\*`, `/api/v1/chat/preview-token`): allow only configured `CORS\_ORIGINS` with `Access-Control-Allow-Credentials: true`; third-party customer origins never receive `Access-Control-Allow-Origin` or credentialed access.

  \* **Public widget transport routes** (`POST /api/v1/chat/widget/session`, `POST /api/v1/chat/messages`): configured `CORS\_ORIGINS` retain credentialed access for dashboard preview (`credentials: "include"`), while valid normalized third-party origins (HTTPS in production; HTTPS or localhost HTTP in dev/test via `validate\_public\_origin\_policy`) receive exact reflected `Access-Control-Allow-Origin` + `Vary: Origin`, `Access-Control-Max-Age` (`WIDGET\_CORS\_MAX\_AGE\_SECONDS=600`), **no** `Access-Control-Allow-Credentials`, `Access-Control-Allow-Methods: POST, OPTIONS`, and `Access-Control-Allow-Headers: Authorization, Content-Type, X-Widget-Token`.

\* **Preflight vs `POST` authorization**: `OPTIONS` preflight requests omit JSON bodies and JWT header values, so middleware cannot enforce per-business `allowed\_origins` during preflight. Preflight permission only permits browser SOP transport; every `POST` still enforces `allowed\_origins`, signed JWT signature and `origin`, `widget\_token\_version`, active status, `chat\_enabled`, and rate limits.

\* **Phase 7B parent-page loader flow**: the embed loader runs in the customer website's origin, calls `/api/v1/chat/widget/session` and `/api/v1/chat/messages` with `credentials: "omit"` (retaining the JWT in parent memory), mounts the hosted iframe without exposing the JWT, and communicates via `postMessage` validating `event.origin`, `event.source`, and exact `targetOrigin`.



\## Public Widget Embed Configuration (Phase 7B.1.1)



```http

GET /api/v1/chat/widget/embed-config?public\_widget\_id=<uuid>

```



Returns the sanitized public display and CSP bootstrap configuration for an active business's hosted widget without requiring an owner session.



\* Query parameter: `public\_widget\_id` (`uuid.UUID`, required; invalid UUID returns `422`).

\* Rate limiting (executed before DB lookup): atomic Redis Lua fixed-window checks per trusted client IP (`WIDGET\_EMBED\_CONFIG\_RATE\_LIMIT\_IP=60` / `60s`, key `rate\_limit:widget\_embed\_config:ip:{ip}`) and per widget (`WIDGET\_EMBED\_CONFIG\_RATE\_LIMIT\_WIDGET=120` / `60s`, key `rate\_limit:widget\_embed\_config:widget:{public\_widget\_id}`). Returns `429` with `Retry-After` on overflow and fails closed with sanitized `503` (`Retry-After: 5`) if Redis is unavailable.

\* Active/disabled handling: unknown or inactive businesses return HTTP `404`. Active businesses with `chat\_enabled=False` return `200` with `chat\_enabled=False` so `frontend/proxy.ts` emits `Content-Security-Policy: frame-ancestors 'none'` and `X-Frame-Options: DENY`. Missing `AgentConfig` applies documented defaults (`chat\_enabled=True`, `greeting=None`, `language\_priority=["en", "ur"]`).

\* Response (`200`, `PublicWidgetEmbedConfigResponse`, `extra="forbid"`): `{"business\_name": str, "chat\_enabled": bool, "greeting": str | null, "language\_priority": [str], "allowed\_origins": [str]}`. Never exposes `business\_id`, `public\_widget\_id`, `widget\_token\_version`, signing secrets, owner info, or customer/conversation data. `allowed\_origins` is normalized for server-side CSP `frame-ancestors` construction and must not be forwarded unnecessarily into public client component props.

\* Hosted frontend route & authenticated CSP proxy (Steps 7B.1.2–7B.1.4): `GET /widget/embed?widgetId=<uuid>&parentOrigin=<origin>` lives under Next.js `app/(widget)/` with an anonymous, transparent layout separated from `(dashboard)/` authentication providers (`AuthProvider`/`BusinessProvider`). `frontend/proxy.ts` calls the dedicated internal endpoint `GET /api/v1/internal/widget/embed-config?public\_widget\_id=<uuid>` (signing `v1\nGET\n/api/v1/internal/widget/embed-config\n<uuid>\n<unix-ts>\n<nonce>` via HMAC-SHA256 using server-only `INTERNAL\_WIDGET\_CONFIG\_SECRET`, sending `X-AgentDesk-Internal-Timestamp`, `X-AgentDesk-Internal-Nonce`, and `X-AgentDesk-Internal-Signature` with `cache: "no-store"` and `credentials: "omit"`). It validates the backend response (`frontend/lib/widget/csp.ts`), requires `chat\_enabled=True` and an exact normalized match for `parentOrigin`, and responds with `Cache-Control: no-store` plus HTTP `Content-Security-Policy: frame-ancestors <verified-origin>` (no `X-Frame-Options` conflict) — failing closed to `frame-ancestors 'none'` and `X-Frame-Options: DENY` on missing secret, error, timeout, missing/invalid parameter, or disallowed origin.



\## Internal Widget Embed Configuration Endpoint (Phase 7B.1.4)



```http

GET /api/v1/internal/widget/embed-config?public\_widget\_id=<uuid>

```



Hidden from OpenAPI (`include\_in\_schema=False`) and excluded from public widget CORS permissions; used strictly by `frontend/proxy.ts`:



\* **Authentication**: HMAC-SHA256 (`INTERNAL\_WIDGET\_CONFIG\_SECRET`, min 32 chars, server-only in both Next.js and FastAPI) over `v1\nGET\n/api/v1/internal/widget/embed-config\n<canonical-uuid>\n<unix-timestamp>\n<nonce>`, constant-time comparison, `±60s` timestamp skew, and atomic Redis nonce replay protection (`internal\_widget\_config:nonce:{nonce}`, `SET ... NX EX 120`, HTTP `401` on replay, `503` on missing secret or Redis outage).

\* **Isolated Internal Rate Limit**: Applied only after auth and replay checks pass using `MULTI\_WINDOW\_RATE\_LIMIT\_LUA` keyed per widget (`rate\_limit:widget\_embed\_config:internal:widget:{public\_widget\_id}`, `INTERNAL\_WIDGET\_CONFIG\_RATE\_LIMIT\_WIDGET=120` / `60s`), never using the shared Next.js IP bucket or `X-Forwarded-For`, leaving the public `/api/v1/chat/widget/embed-config` endpoint (`60/60s` IP + `120/60s` widget) completely unchanged.

\* **Response**: Reuses `ChatService.get\_public\_embed\_config()` and returns `PublicWidgetEmbedConfigResponse` (`200`) or `404` for unknown/inactive widgets.



\## Public Embed JavaScript Loader Endpoint (Phase 7B.2)



```http

GET /widget-loader.js

```



Public installation snippet for business websites:



```html

<script

  src="https://YOUR_AGENTDESK_DOMAIN/widget-loader.js"

  data-widget-id="PUBLIC_WIDGET_ID"

  async

></script>

```



\* **Response Headers**: `Content-Type: application/javascript; charset=utf-8`, `X-Content-Type-Options: nosniff`, `Cache-Control: public, max-age=300`. Self-contained vanilla JS IIFE with zero React or secret material; `/widget-loader.js` is statically prerendered by `next build` with `NEXT\_PUBLIC\_API\_URL` baked at build time (rebuild Next.js whenever `NEXT\_PUBLIC\_API\_URL` changes).

\* **Runtime Initialization & Mount**: Synchronously reads `document.currentScript` (`src` and `data-widget-id`), validates UUID format, derives the iframe origin strictly via `new URL(script.src).origin` (never from custom data attributes or hardcoded domains), preserves `window.location.origin` as `parentOrigin`, prevents duplicate launchers for the same widget ID via a Symbol-keyed `Map` registry, attaches a Shadow DOM root, renders a floating 56x56 launcher and responsive panel (380x600 desktop / 100dvh safe-area mobile), and mounts one persistent `<iframe>` pointing to `<derived-origin>/widget/embed?widgetId=<uuid>&parentOrigin=<encoded-origin>` with `sandbox="allow-scripts allow-same-origin"` and `referrerPolicy="no-referrer"`.

\* \*\*Boundary\*\*: Loader runtime handles launcher/iframe lifecycle, safe fallback states, runtime `postMessage` bridge (`Step 7B.3.2`), parent-owned backend transport (`Step 7B.3.3`), hosted iframe customer chat UI (`Step 7B.4`), and verified cross-origin HTTP + Chromium integration (`Step 7B.5`).



\## Public Widget `postMessage` Protocol \& Verified Context Handoff (Phase 7B.3.1)



\* **Verified Server-to-RSC Context Header**: After authenticating with `GET /api/v1/internal/widget/embed-config`, `frontend/proxy.ts` strips any client-supplied `x-agentdesk-verified-widget-context` header and attaches a base64url JSON payload signed via `v1\nwidget-page-context\n<base64url>` HMAC-SHA256 (`INTERNAL\_WIDGET\_CONFIG\_SECRET`, 30s TTL + nonce). `app/(widget)/widget/embed/page.tsx` verifies this header inside `<Suspense>` via `await headers()` without trusting raw query parameters or exposing `allowed\_origins`, signatures, nonces, JWTs, or secrets to client props or browser response headers.

\* **Versioned Bridge Envelope**: `{"source": "agentdesk-widget", "version": 1, "type": <event>, "payload": <object>}` (max `16 KB` UTF-8, exact key matching, rejects secret/transport keys):

  \* *Iframe → Parent*: `AGENTDESK\_READY` (`{widgetId, instanceId, challenge}`), `AGENTDESK\_SEND\_MESSAGE` (`{clientMessageId, message}` 1..2000 trimmed chars), `AGENTDESK\_RETRY\_REQUEST` (`{clientMessageId}`), `AGENTDESK\_CLEAR\_CONVERSATION` (`{}`), `AGENTDESK\_CLOSE\_REQUEST` (`{}`).

  \* *Parent → Iframe*: `AGENTDESK\_CHALLENGE` (`{widgetId, instanceId, challenge}`), `AGENTDESK\_INIT` (`{widgetId, instanceId, isOpen}`), `AGENTDESK\_OPEN` (`{isOpen: true}`), `AGENTDESK\_CLOSE` (`{isOpen: false}`), `AGENTDESK\_CHAT\_REPLY` (`{clientMessageId, conversationId, message: {id, role: "assistant", content, createdAt}}`), `AGENTDESK\_CHAT\_ERROR` (`{clientMessageId, code, message, retryable}` across `UNAUTHORIZED | FORBIDDEN | UNAVAILABLE | RATE\_LIMITED | INVALID\_INPUT | NETWORK\_ERROR | TIMEOUT | INTERNAL\_ERROR`, max 500 chars). Display fields (`businessName`, `greeting`, `languagePriority`, `chatEnabled`) remain exclusively on HMAC-verified Server Component props rendered inside the iframe.

  \* *Runtime Bridge (Phase 7B.3.2)*: `frontend/lib/widget/loader-script.ts` and `frontend/lib/widget/use-widget-bridge.ts` (`PublicWidgetEmbedShell`) implement the bidirectional `window` `postMessage` handshake (`AGENTDESK\_CHALLENGE` → `AGENTDESK\_READY` → `AGENTDESK\_INIT`), monotonic `generation` / `instanceId` isolation, and open/close sync (`AGENTDESK\_OPEN`, `AGENTDESK\_CLOSE`, `AGENTDESK\_CLOSE\_REQUEST`).

  \* *Parent-Owned Session & Chat Transport (Phase 7B.3.3)*: `widget-loader.js` (`route.ts` → `buildWidgetLoaderScript({ apiBaseUrl })` from `resolveServerBackendBaseUrl()`) acquires/reuses/refreshes origin-bound public JWTs in closure memory via `POST /api/v1/chat/widget/session` (`{ public\_widget\_id }`, `credentials: "omit"`, `cache: "no-store"`), submits turns via `POST /api/v1/chat/messages` (`X-Widget-Token`, `{ conversation\_id, message, request\_id: clientMessageId }`), preserves active `conversationId` and failed requests per instance for explicit `AGENTDESK\_RETRY\_REQUEST` (preserving `request\_id` without automatic duplicate sends on network/timeout errors), clears local state on `AGENTDESK\_CLEAR\_CONVERSATION` (preserving valid sessions, no server deletion call), aborts pending requests on `dispose()`, and emits validated `AGENTDESK\_CHAT\_REPLY` or curated `AGENTDESK\_CHAT\_ERROR` messages without ever sharing the JWT with the iframe.

  \* *Hosted Iframe Customer Chat UI (Phase 7B.4 & 7B.5)*: `PublicWidgetEmbedShell.tsx` and `widget-chat-store.ts` render the responsive, accessible English/Urdu customer chat UI over `useWidgetBridge()` using solely server-verified props (`businessName`, `greeting`, `languagePriority`, `chatEnabled`, `verifiedParentOrigin`). `/widget/embed` calls `await connection()` inside `<Suspense>` so per-request HMAC timestamp checks run strictly at request time under Next.js 16 Cache Components. The UI generates CSPRNG UUIDv4 `clientMessageId` values per new message, sends via a button-driven composer compatible with `sandbox="allow-scripts allow-same-origin"` (no native HTML form submission), prevents duplicate concurrent sends, correlates `AGENTDESK\_CHAT\_REPLY` / `AGENTDESK\_CHAT\_ERROR` strictly by `clientMessageId`, reuses the exact original `clientMessageId` for retries, ignores late/duplicate/unrelated replies, renders RTL/LTR per message via `detectTextDirection()`, and never accesses JWTs, `conversationId`, `window.postMessage`, or direct backend `fetch`.



\---



\# 26. Conversation API



Base:



```text

/api/v1/conversations

```



\## List Conversations



```http

GET /api/v1/conversations

```



Supported filters:



```text

channel

language

status

date range

```



\## Get Conversation



```http

GET /api/v1/conversations/{conversation\_id}

```



\## Get Messages



```http

GET /api/v1/conversations/{conversation\_id}/messages

```



The backend must verify that the conversation belongs to the authorized business.



\---



\# 27. Conversation Detail



Example response:



```json

{

&#x20; "data": {

&#x20;   "id": "uuid",

&#x20;   "channel": "whatsapp",

&#x20;   "language": "ur",

&#x20;   "status": "completed",

&#x20;   "started\_at": "2026-09-29T10:00:00Z",

&#x20;   "ended\_at": "2026-09-29T10:08:00Z",

&#x20;   "outcome": "lead\_created",

&#x20;   "summary": "Customer asked about pricing and requested a callback.",

&#x20;   "messages": \[]

&#x20; }

}

```



\---



\# 28. Lead API



Base:



```text

/api/v1/leads

```



\## List Leads



```http

GET /api/v1/leads

```



Filters:



```text

status

score

date range

```



\## Get Lead



```http

GET /api/v1/leads/{lead\_id}

```



\## Update Lead Status



```http

PATCH /api/v1/leads/{lead\_id}

```



Request:



```json

{

&#x20; "status": "contacted"

}

```



Approved lowercase lead statuses (consistent across PostgreSQL, backend schemas, API, and frontend):



```text

new

contacted

qualified

converted

lost

```



The implementation uses this single approved five-status enum consistently (`lost` replaces any historical `closed` wording).



\---



\# 29. Lead Scoring



The lead agent may classify leads as:



```text

hot

warm

cold

```



Scoring must be generated by the lead subsystem according to documented business logic.



The frontend must not calculate or override the authoritative lead score.



The backend stores the result.



\---



\# 30. Lead Export



```http

GET /api/v1/leads/export

```



The endpoint generates CSV output containing only data belonging to the authorized business.



Export must respect:



\* authentication

\* tenant isolation

\* authorization

\* rate limits

\* safe content handling (UTF-8 CSV encoding with formula-injection neutralization)



\---



\# 31. Appointment API



Canonical base:



```text

/api/v1/appointments

```



*(All appointment routes use `/api/v1/appointments`; any legacy `/bookings` naming is deprecated.)*



Owner dashboard endpoints (`GET /`, `GET /{appointment_id}`, `POST /`, `PATCH /{appointment_id}`, `POST /{appointment_id}/cancel`, `GET /availability`) require authenticated business-owner authorization (`require_business_owner`) scoped to the server-resolved business.



## List Appointments (Owner)



```http

GET /api/v1/appointments

```



Supports tenant-scoped filtering (`status`, `date_from`, `date_to`), sorting (`scheduled_at`, `created_at`), and pagination (`limit`, `offset`), returning total count and appointment items.



## Get Appointment Detail (Owner)



```http

GET /api/v1/appointments/{appointment_id}

```



Returns a single business-scoped appointment or `404` without cross-tenant existence leakage.



## Get Availability



```http

GET /api/v1/appointments/availability

```



Example:



```text

GET /api/v1/appointments/availability?date=2026-10-01

```



Computes candidate slots for the requested date using the business's configured IANA `timezone` (default `Asia/Karachi`), structured weekday `operating_hours`, `duration_minutes` (default `30`), and active blocking PostgreSQL appointments (`pending`, `confirmed`, `rescheduled`). `cancelled` and `completed` appointments do **not** block availability. In Phase 9 this operates completely without Google Calendar; in Phase 10, connected Google Calendar busy intervals are additionally checked when configured.



\## Create Appointment



```http

POST /api/v1/appointments

```



Request:



```json

{

  "customer_name": "Ali",

  "customer_phone": "+923001234567",

  "customer_email": "ali@example.com",

  "scheduled_at": "2026-10-01T14:00:00+05:00",

  "duration_minutes": 30,

  "service": "Consultation"

}

```



* Validation: `customer_name` is required; at least one of `customer_phone` or `customer_email` is required and validated using the shared backend contact validator (`validate_contact`). `duration_minutes` defaults to the business configuration (`30`).
* Initial status: `confirmed` (after confirmation; owner API may optionally create `pending`).
* Overlap prevention: Backend executes inside PostgreSQL with transactional overlap checks and database-level exclusion constraint enforcing **one active appointment at a time per business**.

Backend flow (Phase 9 local-first; optional Phase 10 calendar sync):



```text

Validate payload & contact details

  ↓

Resolve authorized business, timezone & operating hours

  ↓

Re-check slot availability & acquire transactional overlap guard

  ↓

Persist local Appointment (google_event_id = null in Phase 9)

  ↓

[Phase 10 optional, if Google Calendar connected]: Create Google Calendar event & store google_event_id

```



\---



\# 32. Update / Reschedule Appointment



```http

PATCH /api/v1/appointments/{appointment_id}

```



Example (reschedule):



```json

{

  "scheduled_at": "2026-10-01T15:00:00+05:00",

  "duration_minutes": 30

}

```



May also transition permitted owner lifecycle statuses (e.g., `pending` -> `confirmed`, `confirmed`/`rescheduled` -> `completed`).



The backend must verify:



\* business-owner authorization (`require_business_owner`) and tenant ownership (`business_id`)

\* permitted status transition rules (only `confirmed` appointments may change `scheduled_at` or `duration_minutes` via `confirmed` -> `rescheduled`; `pending` -> `confirmed`/`cancelled`; `rescheduled` -> `cancelled`/`completed`; `cancelled` and `completed` allow no outbound or same-status transitions)

\* new slot falls within configured `operating_hours` and has no overlapping active appointments (`pending`, `confirmed`, `rescheduled`)

\* `[Phase 10 optional]` Google Calendar sync when connected



\---



\# 33. Cancel Appointment



```http

POST /api/v1/appointments/{appointment_id}/cancel

```



Transitions `pending`, `confirmed`, or `rescheduled` appointments to `cancelled`, immediately freeing the time slot for availability, and `[Phase 10 optional]` cancels any linked Google Calendar event if connected.



\---



\# 34. Google Calendar Integration (Phase 10 — Optional)



Base:



```text

/api/v1/integrations/google-calendar

```



Phase 9 requires **zero** Google account or Google Calendar integration. When implemented in **Phase 10**:



* Provides an **in-app Connect / Disconnect** workflow per business (`GET /connect`, `GET /callback`, `GET /status`, `POST /disconnect`), strictly gated by business-owner authorization (`require_business_owner`).
* Allows each business owner to authorize **their preferred Google account**, which does **not** have to match their AgentDesk login email (and is completely separate from Google Sign-In).
* Completely **independent from Email notifications** (connected Google Calendar credentials never send lead/appointment emails and never alter `notification_email`).
* Refresh tokens must be encrypted at rest server-side and never returned in API responses or logs.



\## Start OAuth



```http

GET /api/v1/integrations/google-calendar/connect

```



\## OAuth Callback



```http

GET /api/v1/integrations/google-calendar/callback

```



\## Integration Status



```http

GET /api/v1/integrations/google-calendar/status

```



\## Disconnect



```http

POST /api/v1/integrations/google-calendar/disconnect

```



\---



\# 35. WhatsApp Integration



Base:



```text

/api/v1/integrations/whatsapp

```



\## Configuration



```http

GET /api/v1/integrations/whatsapp

```



\## Connect/Configure



```http

POST /api/v1/integrations/whatsapp

```



\## Status



```http

GET /api/v1/integrations/whatsapp/status

```



Credentials must be stored securely.



Secrets must never appear in API responses.



\---



\# 36. WhatsApp Webhook



Webhook path:



```text

/api/v1/webhooks/whatsapp

```



Typical operations:



```http

GET  /api/v1/webhooks/whatsapp

POST /api/v1/webhooks/whatsapp

```



GET may be used for provider webhook verification.



POST receives incoming webhook events.



Processing:



```text

Receive webhook

&#x20;      ↓

Verify signature/authenticity

&#x20;      ↓

Check event ID/idempotency

&#x20;      ↓

Identify business

&#x20;      ↓

Create/update conversation

&#x20;      ↓

Send message to orchestrator

&#x20;      ↓

Process agent response

&#x20;      ↓

Send response through WhatsApp

```



Webhook events must be idempotent.



Duplicate events must not create duplicate conversations, messages, leads, or appointments.



\---



\# 37. Orchestrator Internal API



The orchestrator is primarily an internal application service.



It should not be unnecessarily exposed as a public endpoint.



Conceptual operation:



```text

process\_turn()

```



Input:



```json

{

&#x20; "business\_id": "uuid",

&#x20; "conversation\_id": "uuid",

&#x20; "channel": "web",

&#x20; "message": "What time do you open?",

&#x20; "language": "en"

}

```



Processing:



```text

Language Detection

&#x20;       ↓

Intent Detection

&#x20;       ↓

Business Brain

&#x20;       ↓

RAG Retrieval

&#x20;       ↓

Conversation Context

&#x20;       ↓

Agent Selection

&#x20;       ↓

Tool Permission Check

&#x20;       ↓

LLM

&#x20;       ↓

Tool Execution if required

&#x20;       ↓

Response Validation

&#x20;       ↓

Persist Message

&#x20;       ↓

Return Response

```



The orchestrator must enforce tenant isolation.



\---



\# 38. Internal Tool API



AI agents must not directly access:



\* PostgreSQL

\* Redis

\* Google Calendar

\* WhatsApp

\* arbitrary HTTP endpoints



Instead they request approved backend tools.



Examples:



```text

search\_knowledge

get\_business\_info

check\_calendar\_availability

create\_calendar\_event

reschedule\_calendar\_event

cancel\_calendar\_event

create\_lead

update\_lead

```



Tool execution flow:



```text

AI requests tool

&#x20;      ↓

Backend validates tool name

&#x20;      ↓

Validate arguments

&#x20;      ↓

Validate business/tenant

&#x20;      ↓

Validate authorization

&#x20;      ↓

Execute tool

&#x20;      ↓

Return safe result

```



The LLM never receives unrestricted system access.



\---



\# 39. Voice WebSocket API



Voice communication uses WebSockets.



Conceptual endpoint:



```text

/ws/v1/voice

```



Production example:



```text

wss://api.example.com/ws/v1/voice

```



The browser voice simulator connects to the backend.



Flow:



```text

Browser Microphone

&#x20;      ↓

WebSocket

&#x20;      ↓

FastAPI Voice Gateway

&#x20;      ↓

Deepgram STT

&#x20;      ↓

Orchestrator

&#x20;      ↓

LLM / Tools / RAG

&#x20;      ↓

ElevenLabs TTS

&#x20;      ↓

WebSocket

&#x20;      ↓

Browser Audio

```



\---



\# 40. Voice WebSocket Message Types



Client → server:



```text

start

audio

stop

```



Server → client:



```text

session\_started

transcript

assistant\_text

audio

error

session\_ended

```



Example start message:



```json

{

&#x20; "type": "start",

&#x20; "language": "ur"

}

```



Example transcript:



```json

{

&#x20; "type": "transcript",

&#x20; "text": "Aap kab open hotay hain?"

}

```



Example assistant response:



```json

{

&#x20; "type": "assistant\_text",

&#x20; "text": "Hum subah 9 bajay open hotay hain."

}

```



Audio frames must use the agreed binary/audio protocol.



The exact codec and frame format must be documented before implementation.



\---



\# 41. Voice Session Security



Every voice session must be associated with an authorized business context.



The WebSocket must not accept arbitrary business IDs without validation.



The backend must validate:



\* authenticated owner where required

\* allowed widget/simulator session

\* business context

\* agent enabled state

\* allowed voice configuration



\---



\# 42. Analytics API



Base:



```text

/api/v1/analytics

```



\## Dashboard Summary



```http

GET /api/v1/analytics/summary

```



\## Time Series



```http

GET /api/v1/analytics/timeseries

```



\## Top Intents



```http

GET /api/v1/analytics/intents

```



Analytics may include:



\* calls

\* chats

\* leads

\* bookings

\* top intents



All analytics queries must be tenant-scoped.



\---



\# 43. Dashboard API



The dashboard may aggregate information from multiple API groups.



Example:



```http

GET /api/v1/dashboard/summary

```



Possible response:



```json

{

&#x20; "data": {

&#x20;   "conversations": 120,

&#x20;   "new\_leads": 15,

&#x20;   "appointments": 8,

&#x20;   "active\_agents": 3

&#x20; }

}

```



Dashboard endpoints must not bypass service-layer rules merely for convenience.



\---



\# 44. API Layering



Every endpoint follows:



```text

Router

&#x20; ↓

Schema Validation

&#x20; ↓

Application Service

&#x20; ↓

Repository

&#x20; ↓

Database

```



For AI operations:



```text

Router

&#x20; ↓

Application Service

&#x20; ↓

Orchestrator

&#x20; ↓

Agent

&#x20; ↓

Tool

&#x20; ↓

Provider / Repository

```



Routers must remain thin.



\---



\# 45. Repository Responsibility



Repositories are responsible for data access.



Example:



```text

LeadRepository

ConversationRepository

KnowledgeRepository

AppointmentRepository

BusinessRepository

```



Repositories must not contain:



\* HTTP request handling

\* LLM prompts

\* UI logic

\* provider orchestration



\---



\# 46. Service Responsibility



Services contain application/business logic.



Examples:



```text

BusinessService

KnowledgeService

ConversationService

LeadService

BookingService

IntegrationService

```



Services coordinate:



\* validation

\* authorization context

\* repositories

\* external providers

\* transactions



\---



\# 47. Schema Validation



FastAPI/Pydantic schemas validate:



\* required fields

\* field types

\* lengths

\* enums

\* formats

\* nested structures

\* allowed values



Examples:



```text

Email

Phone

UUID

DateTime

Language

Channel

Status

```



Never trust frontend validation alone.



\---



\# 48. Input Security



API input must be treated as untrusted.



Protection must include:



\* validation

\* size limits

\* content-type validation

\* rate limiting

\* authorization

\* safe database queries

\* safe provider calls



The API must protect against:



\* SQL injection

\* XSS through stored content

\* malicious file uploads

\* oversized requests

\* unauthorized resource access

\* prompt injection through business/customer content



\---



\# 49. File Upload Security



File upload endpoints must enforce:



```text

Maximum size = 5 MB

Allowed formats = PDF, DOCX

```



The backend should validate:



1\. extension

2\. MIME type

3\. file signature/content where practical

4\. file size



Files should be stored outside the application source directory.



Uploaded documents must never be executed as code.



\---



\# 50. RAG API Boundary



RAG retrieval is an internal service.



Conceptual operation:



```text

retrieve\_context(

&#x20;   business\_id,

&#x20;   query,

&#x20;   top\_k

)

```



The query must always include tenant scope.



Conceptually:



```text

business\_id = authorized\_business\_id

```



before vector search.



Unsafe:



```text

vector similarity search across all businesses

```



Safe:



```text

vector similarity search

WHERE business\_id = authorized\_business\_id

```



\---



\# 51. External Provider Failures



External APIs may fail.



Examples:



\* LLM unavailable

\* Deepgram timeout

\* ElevenLabs timeout

\* Google Calendar failure

\* WhatsApp failure



The backend should return safe errors.



Example:



```json

{

&#x20; "error": {

&#x20;   "code": "EXTERNAL\_SERVICE\_UNAVAILABLE",

&#x20;   "message": "The requested service is temporarily unavailable."

&#x20; }

}

```



Do not expose provider credentials or raw internal provider errors to users.



Retries should be implemented only where safe.



\---



\# 52. Rate Limiting



Rate limits must be applied to sensitive and expensive endpoints.



Examples:



\* login

\* registration

\* password-related operations

\* chat

\* voice sessions

\* file uploads

\* CSV exports

\* webhooks where appropriate



Rate limits should be configurable by environment.



\---



\# 53. CORS



CORS must allow only approved frontend origins.



Development may allow:



```text

http://localhost:3000

```



Production must use the actual approved frontend domain.



Do not use:



```text

Access-Control-Allow-Origin: \*

```



for authenticated sensitive APIs unless explicitly justified.



\---



\# 54. Security Headers



Production API/frontend configuration should use appropriate security headers.



Relevant controls include:



\* HTTPS

\* HSTS

\* content-type protection

\* frame protection

\* content security policy where applicable

\* secure cookies



Exact frontend headers may be configured separately in the Next.js deployment.



\---



\# 55. OpenAPI Documentation



FastAPI automatically provides OpenAPI documentation.



Development documentation may be available through:



```text

/docs

```



and:



```text

/openapi.json

```



Production exposure should be evaluated according to the deployment/security configuration.



The OpenAPI specification must reflect actual implemented endpoints.



Do not manually document endpoints that do not exist.



\---



\# 56. API Testing



Every API module should have tests for:



\### Authentication



\* registration

\* duplicate account

\* login

\* invalid password

\* logout

\* authenticated user



\### Authorization



\* unauthorized access

\* cross-tenant access

\* invalid business context

\* protected resources



\### Knowledge



\* create FAQ

\* update FAQ

\* delete FAQ

\* file validation

\* file size limit

\* embedding processing



\### Conversations



\* create conversation

\* add message

\* retrieve conversation

\* tenant isolation



\### Leads



\* create lead

\* retrieve lead

\* update status

\* export



\### Appointments



\* availability

\* creation

\* rescheduling

\* cancellation

\* calendar failure



\### Integrations



\* OAuth callback

\* integration status

\* webhook verification

\* duplicate webhook



\### AI



\* orchestrator routing

\* RAG tenant isolation

\* tool authorization

\* invalid tool arguments



\### Voice



\* WebSocket connection

\* session lifecycle

\* invalid session

\* provider failure



\---



\# 57. API Test Security Requirement



At minimum, automated tests must prove that:



```text

Business A cannot access Business B data.

```



This must be tested for:



\* conversations

\* messages

\* leads

\* appointments

\* knowledge

\* analytics

\* agent configuration

\* files



Tenant isolation is a release requirement.



\---



\# 58. Example: Web Chat Flow



```text

1\. User opens AgentDesk widget

2\. Widget establishes a controlled chat session

3\. User sends message

4\. POST /api/v1/chat/messages

5\. Backend identifies business

6\. Conversation is loaded/created

7\. Message is stored

8\. Orchestrator processes message

9\. Language is detected

10\. Relevant RAG context is retrieved

11\. Agent determines required action

12\. Tool is called if required

13\. Response is generated

14\. Response is validated

15\. Assistant message is stored

16\. Response is returned to widget

```



\---



\# 59. Example: WhatsApp Flow



```text

WhatsApp

&#x20;  ↓

Webhook

&#x20;  ↓

Signature verification

&#x20;  ↓

Idempotency check

&#x20;  ↓

Business identification

&#x20;  ↓

Conversation lookup/create

&#x20;  ↓

Store incoming message

&#x20;  ↓

Orchestrator

&#x20;  ↓

RAG / Agent / Tools

&#x20;  ↓

Generate response

&#x20;  ↓

Store response

&#x20;  ↓

WhatsApp API

&#x20;  ↓

Customer

```



\---



\# 60. Example: Appointment Flow



```text

Customer:

"I want an appointment tomorrow at 3 PM."



&#x20;       ↓



BookingAgent (`chat_enabled=True`)



&#x20;       ↓



check_appointment_availability (business timezone & operating hours, 30-min default)



&#x20;       ↓



Available?



&#x20;  ┌────┴────┐

&#x20;  │         │

&#x20; Yes        No

&#x20;  │         │

&#x20;  ↓         ↓

create_appointment   Suggest

(confirmed locally)  alternatives

&#x20;  │

&#x20;  ↓

[Phase 10 optional]: Google Calendar event -> google_event_id

&#x20;  │

&#x20;  ↓

Confirm to Customer

```



\---



\# 61. Example: Lead Flow



```text

Customer conversation

&#x20;       ↓

Buying intent detected

&#x20;       ↓

Lead information collected

&#x20;       ↓

Name

Contact

Need

&#x20;       ↓

Lead score

&#x20;       ↓

LeadService saves & commits lead

&#x20;       ↓

ARQ owner notification job queued (post-commit; failure does not roll back lead)

```



The lead creation operation must be tenant-scoped.



\---



\# 62. API and AI Separation



AI-generated output must not automatically perform privileged operations.



For example:



```text

LLM says:

"Create appointment for 5 PM."

```



This does not directly create an appointment.



Instead:

```text
LLM
 ↓
Tool request (`create_appointment`, etc.)
 ↓
Backend validation (customer details, timezone, operating hours, ownership)
 ↓
PostgreSQL availability & transactional overlap check (+ optional Phase 10 Google Calendar sync)
 ↓
Create appointment
```



The backend remains the authority.



\---



\# 63. Sensitive API Data



API responses must minimize sensitive data.



Never return:



\* password hashes

\* Google refresh tokens

\* API keys

\* WhatsApp secrets

\* provider credentials

\* internal security tokens



Encrypted values should remain encrypted and inaccessible to normal API consumers.



\---



\# 64. Logging



API logs should include useful operational information such as:



```text

request ID

endpoint

HTTP method

status code

duration

business context where appropriate

error code

```



Do not log:



\* passwords

\* access tokens

\* API keys

\* OAuth refresh tokens

\* complete sensitive customer conversations unless explicitly required and protected



\---



\# 65. Request IDs



API requests should have a request/correlation ID.



Example:



```text

X-Request-ID

```



If provided by a trusted upstream service, it may be propagated safely.



Otherwise, the backend may generate one.



This helps trace:



```text

Frontend

&#x20;↓

API

&#x20;↓

Service

&#x20;↓

Orchestrator

&#x20;↓

Provider

```



\---



\# 66. API Timeout Rules



External calls must have explicit timeouts.



No external provider request should wait indefinitely.



Applicable services include:



\* LLM

\* Deepgram

\* ElevenLabs

\* Google Calendar

\* WhatsApp

\* email

\* object storage



Timeout behavior must produce a controlled application error.



\---



\# 67. Background Processing



Long-running operations should not block normal HTTP requests.



Examples:



\* document extraction

\* embedding generation

\* analytics snapshots

\* certain notifications

\* retryable external operations



Flow:



```text

API

&#x20;↓

Queue

&#x20;↓

Worker

&#x20;↓

Processing

&#x20;↓

Database status update

```



Redis may support queue/background processing according to the approved architecture.



\---



\# 68. API Performance



Target behavior follows the project performance requirements.



Important targets include:



\* voice p95 response under approximately 1.5 seconds where practical

\* WhatsApp/web chat p95 under approximately 5 seconds

\* dashboard interactive under approximately 3 seconds



The implementation should measure actual performance rather than claiming the target is met without testing.



\---



\# 69. API Documentation Rules



Whenever an endpoint is implemented, document:



```text

Method

Path

Authentication

Purpose

Request

Response

Errors

Authorization

Side effects

```



If implementation changes an approved API contract, update the API documentation.



\---



\# 70. API Change Policy



Do not change an API contract casually.



Before making a breaking change:



1\. identify affected frontend/backend components

2\. update this document

3\. update OpenAPI

4\. update tests

5\. update related documentation

6\. migrate consumers

7\. verify backwards compatibility where required



\---



\# 71. Antigravity Implementation Rules



Antigravity must follow these API rules.



\### Rule 1 — Follow the documentation



Use:



```text

00\_MASTER\_DEVELOPMENT\_BLUEPRINT.md

01\_PROJECT\_SCOPE.md

02\_ARCHITECTURE.md

03\_TECH\_STACK.md

04\_DATABASE\_DESIGN.md

05\_API\_DESIGN.md

```



as the source of truth.



\### Rule 2 — Do not redesign



Do not introduce a different API architecture without explicit approval.



\### Rule 3 — Do not bypass service layers



Do not place business logic directly inside route handlers.



\### Rule 4 — Validate everything



All external input must be validated.



\### Rule 5 — Enforce tenant isolation



Never trust frontend-provided tenant identifiers.



\### Rule 6 — Protect secrets



Never expose credentials through API responses or source code.



\### Rule 7 — Test API behavior



Every new endpoint requires appropriate tests.



\### Rule 8 — Preserve existing behavior



Do not modify unrelated endpoints while implementing a feature.



\### Rule 9 — No duplicate APIs



Do not create multiple endpoints performing the same responsibility without documented reason.



\### Rule 10 — Update documentation



If an approved API contract changes, update this document.



\---



\# 72. Definition of Done — API



An API feature is complete only when:



\* endpoint is implemented

\* request schema exists

\* response schema is defined

\* validation exists

\* authentication is handled

\* authorization is handled

\* tenant isolation is enforced

\* service layer is used

\* repository layer is used where database access is required

\* external provider errors are handled

\* tests exist

\* OpenAPI is accurate

\* no secrets are exposed

\* existing functionality remains intact



\---



\# 73. API Release Gate



Before release, verify:



```text

\[ ] Authentication works

\[ ] Authorization works

\[ ] Tenant isolation tests pass

\[ ] Validation works

\[ ] Error responses are safe

\[ ] Rate limits exist where required

\[ ] File limits are enforced

\[ ] Webhook signatures are verified

\[ ] Webhook idempotency works

\[ ] External provider failures are handled

\[ ] API documentation is accurate

\[ ] Tests pass

\[ ] No secrets are committed

```



\---



\# 74. Final API Architecture



AgentDesk API follows:



```text

Next.js / Web Widget

&#x20;       │

&#x20;       │ HTTPS REST

&#x20;       ▼

&#x20;    FastAPI

&#x20;       │

&#x20;       ▼

&#x20;   API Routers

&#x20;       │

&#x20;       ▼

Application Services

&#x20;       │

&#x20;  ┌────┴─────┐

&#x20;  │          │

Repositories  Orchestrator

&#x20;  │          │

&#x20;  ▼          ▼

PostgreSQL   Agents

\+ pgvector    │

&#x20;  │          ▼

&#x20;  │         Tools

&#x20;  │          │

&#x20;  │          ▼

&#x20;  │       Providers

&#x20;  │

&#x20;  ▼

&#x20;Redis / Workers

```



Real-time voice:



```text

Browser

&#x20;  │

&#x20;WebSocket

&#x20;  ▼

FastAPI Voice Gateway

&#x20;  │

&#x20;  ▼

Deepgram

&#x20;  │

&#x20;  ▼

Orchestrator

&#x20;  │

&#x20;  ▼

LLM / Tools / RAG

&#x20;  │

&#x20;  ▼

ElevenLabs

&#x20;  │

&#x20;  ▼

Browser

```



External messaging:



```text

WhatsApp

&#x20;  ↓

Verified Webhook

&#x20;  ↓

FastAPI

&#x20;  ↓

Conversation

&#x20;  ↓

Orchestrator

&#x20;  ↓

Agent / Tools / RAG

&#x20;  ↓

WhatsApp

```



\---



\# 75. Final Rule



The AgentDesk API is a controlled boundary between the user interface, AI systems, business logic, data, and external services.



The API must remain:



\* secure

\* tenant-isolated

\* validated

\* testable

\* versioned

\* documented

\* provider-independent

\* consistent with the approved architecture



\*\*The frontend requests actions.

The backend authorizes actions.

The services execute business logic.

The repositories access data.

The AI requests tools.

The backend validates and executes tools.\*\*



No component may bypass these boundaries without explicit architectural approval.



---

## Phase 17 Stage 2 — Notifications & Alert Preferences API (`/api/v1/notifications`)

All routes require an authenticated business owner (`require_business_owner`), server-derived `business_id`, CSRF validation for cookie sessions, and tenant-scoped rate limiting:

- `GET /api/v1/notifications` — Paginated tenant-scoped notification list (`unread_only`, `event_type`, `limit`, `offset`) plus authoritative `unread_count`.
- `GET /api/v1/notifications/unread-count` — Lightweight unread badge counter.
- `POST /api/v1/notifications/{notification_id}/read` — Marks a tenant-owned notification read (`404` across tenants).
- `POST /api/v1/notifications/read-all` — Marks all unread business notifications read.
- `GET /api/v1/notifications/preferences` — Returns channel toggles, verified email delivery readiness, SMS provider mode (zero secrets), and per-event toggles.
- `PATCH /api/v1/notifications/preferences` — Updates channel toggles, Pakistani mobile SMS number (`+923XXXXXXXXX`), and event preferences.

---

---

## Phase 17 Stage 3 — Global Search & Enhanced Conversation History (`/api/v1/search`, `/api/v1/conversations`)

- `GET /api/v1/search?q={query}&limit={limit}` — Owner-only, tenant-scoped workspace search returning grouped items across `conversations`, `leads`, `appointments`, and `knowledge` (`limit` 1–20 per section, query 1–120 chars, SQL LIKE wildcards escaped, atomic Redis rate limit).
- `GET /api/v1/conversations` & `GET /api/v1/conversations/{conversation_id}` — Supports optional `q` keyword filter across transcript messages, summaries, contacts, and linked leads/appointments, and returns sanitized `customer_name`, `customer_contact`, `linked_lead`, and `linked_appointments` metadata alongside transcripts.

---

\*\*Status: Approved Development Baseline\*\*



