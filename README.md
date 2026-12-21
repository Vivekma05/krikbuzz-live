# Krikbuzz Live

A mobile cricket centre for the India AI Open. The simulator alternates five-over India and Australia innings indefinitely. Names and events are fictional. There is no chase target or winner. The single match ID is `demo`.

### Reading the continuous demo

Each cycle is a pair of independent innings. India bats first and Australia second. The next ball after Australia finishes starts a new cycle with India. The UI labels API innings 3 as “Cycle 2 · Innings 1/2”. Keep using the absolute innings value returned by `nextOver` in predictions. Resetting this identifier would collide with previous picks. Scores and batter totals start fresh each innings, while the delivery sequence, chat and leaderboard continue across cycles. Feed dividers and summary headings identify prior innings. Ask uses the current innings only.

See [Staging and verification](STAGING.md) for the single-instance deployment plan, provider budget and external WebSocket probe.

## Run locally

Python 3.12, SQLite, aiohttp and scikit-learn. The browser uses plain HTML, CSS and JavaScript. No frontend build step.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

Open http://127.0.0.1:3000. Sign up with an email and a password of at least eight characters. Select a bucket before the next over starts. Ask “Who is the top scorer?” or “How many wickets?”. The scorecard and stream are public. Promote a registered account only from a trusted shell with the same DB setting.

```sh
python admin.py your-registered-email@example.org
```

Signup always assigns fan. The API checks current roles in SQLite on each protected request. The admin may add a random delivery and cannot predict. Random bearer tokens expire after seven days. Only their SHA-256 digests and individually salted scrypt password hashes are stored. Logout invalidates the current session. Use HTTPS outside loopback. Browser tokens are in local storage, so script injection would be a security risk. Chat and user names are rendered as text.

| Environment | Default and meaning |
|---|---|
| HOST, PORT | 127.0.0.1, 3000 locally. An assigned PORT defaults to 0.0.0.0 unless HOST overrides it |
| DB | cricket.db locally, under the mounted volume on Railway |
| WORKER | 1 runs simulator and commentary. Use 0 on secondary hubs |
| REDIS_URL | unset uses local polling |
| LLM_API_KEY | unset keeps all processing local |
| LLM_BASE_URL | https://api.openai.com/v1, without /chat/completions |
| LLM_MODEL | gpt-4o-mini for compatibility. Select a currently available model explicitly on staging |
| LLM_CALL_LIMIT | 0 disables all remote calls. Positive values cap lifetime attempts per database |
| LLM_RPM | 40 attempts in a rolling 60 seconds |
| LLM_TASKS | commentary,summary,ask,moderation |
| LLM_ASK_TIMEOUT_SECONDS | 10 by default. Accepts 2 to 12 seconds inclusive, including decimals |
| LLM_STRICT_MODERATION | 0 uses local classification if the provider is unavailable. 1 requires a provider verdict |

Supply the API key through the environment or secret manager. No dotenv loader. Enabling it sends ball data, eligible questions and chat text to the selected provider. Each attempt requests at most 48 output tokens. All tasks share the same persistent cap. The simulator can exhaust a small cap within minutes. Public deployment needs additional request quotas, monitoring, TLS, backups and a supervised worker.

Ask uses the score snapshot taken when the question arrives. Its provider deadline covers connection through reading the response. Live balls continue during the wait, so the answer may describe an earlier delivery. An invalid timeout setting skips Ask dispatch without consuming a slot. Timeouts and unapproved answers consume a slot and return the original computed fact without retrying. Commentary, summary and moderation each retain a 1.6-second provider deadline.

## HTTP and WebSocket

JSON bodies. Use `Authorization: Bearer <token>` for writes. Auth and Ask are public.

| Route | Behavior |
|---|---|
| GET /api/health | {"status":"ok"} |
| POST /api/auth/signup | email, password, name → token, user |
| POST /api/auth/login | email, password → token, user |
| POST /api/auth/logout | revoke session |
| GET /api/matches | array with id, lastBall, nextOver, summary |
| GET /api/matches/demo/balls?since=42 | balls array with seq > 42 in ascending order |
| GET /ws?matchId=demo&since=42 | WebSocket upgrade, filter frames by type |
| POST /api/matches/demo/predictions | fan only, innings and over from nextOver, bucket string 0-5, 6-10 or 11+ |
| GET /api/matches/demo/predictions | current user's pending bucket |
| GET /api/matches/demo/leaderboard | top 100 by cumulative points, ties ordered by user ID |
| POST /api/matches/demo/chat | text up to 300 characters. 422 for rejected abuse, 429 after five accepted messages in a rolling ten seconds, 503 when required moderation is unavailable |
| POST /api/matches/demo/ask | question → answer |
| POST /api/matches/demo/simulate | admin only, empty body → one extra delivery |

A ball frame contains type `ball`, seq, ts (Unix seconds), innings, over, event, runs (delivery including extras), wicket, legal, batter, scores, overRuns and cumulative score with runs, wickets, legalBalls, overs and runRate. Commentary can initially be null. Separate `commentary` frames reference that ball by seq. `chat` uses message IDs. `state` carries nextOver, leaderboard, latest summary and lastBall. Only advance the cursor for ball frames. Chat joins include the latest 40 messages.

## Walkthrough

**How does replay avoid gaps?** The worker checks elapsed time and reads the latest row under BEGIN IMMEDIATE. Every 2.3 seconds it appends seq + 1 and settles completed predictions in the same transaction. The sequence never resets. A single writer coroutine per socket reads committed rows after its cursor in batches of 128, advances only after each send and continues from that cursor when awakened. There is no handoff between a history reader and a separate live broadcaster. A commit during replay is either in the next batch or seen on the next revision. Slow sockets await their own writes. The client ignores duplicate deliveries and reconnects on gaps with its last contiguous sequence. First visits request the latest 36 deliveries. Returning browsers retain the last 36 locally. Full replay remains available from zero.

**What locks a pick?** An over starts on its first delivery, including a wide. A write transaction checks the next eligible one-based innings and over against the latest committed ball. The primary key enforces one pick per user and target. Stale or duplicate picks receive 409. During over five the next target is over one of the following innings. Ten wickets end an innings early. Picks for overs never played earn nothing. Settlement gives 10, 3 or 0 according to bucket distance. Wides and no-balls here are single extras only. W is a legal dismissal. Only legal balls advance the over, and run rate is total runs times six divided by legal balls, or zero before any legal delivery. Overs use quotient and remainder, never decimal arithmetic.

**How are invented stats prevented?** The model selects from a closed set of server-rendered lines. An exact allowlist check discards any other text. Commentary uses only that delivery's persisted snapshot and is added asynchronously by a restartable pending-row scan. The final report has three facts about the leading batter, highest scoring over and run rate. The model chooses the lead highlight. Ask recognizes bounded current-innings intents for score, wickets, overs, top scorer, rate, this over and last ball. It computes facts from stored data before offering verified wording. Ties show the first leader. Unsupported queries are refused before model access. This limits variety and paraphrase coverage. Without a provider or on failure, commentary, answers and summaries are deterministic. Moderation combines normalized terms, a small local character n-gram logistic regression trained on in-code examples, and an optional provider veto. The tiny local corpus can miss abuse and flag harmless text. It has no production accuracy claim.

**What breaks first at 100,000 fans?** Expect socket and file descriptor limits first on an untuned host, then per-socket polling, SQLite reads and repeated JSON serialization on the event loop. A 600-byte ball alone costs about 60 MB per broadcast before additional state, TLS and chat. Shard connections over gateways, encode each frame once per hub, bound queues, disconnect laggards to resume by cursor and protect against reconnect storms. Move the durable log and writes to a shared transactional database with an ordered outbox. Cache leaderboard projections and paginate historical reads. The current full-history endpoint consumes memory proportional to all returned deliveries. Add retention and archival policies before sustained use.

## Two local instances

Use an existing Redis server and install the optional client from requirements-redis.txt. Run in two terminals in the same directory.

```sh
REDIS_URL=redis://127.0.0.1:6379 PORT=3000 python server.py
REDIS_URL=redis://127.0.0.1:6379 PORT=3001 WORKER=0 python server.py
```

Both processes need the same local SQLite WAL file. Redis publishes high-water marks on krikbuzz:demo:changes. Each subscriber refreshes its revision and sockets drain the log. A roughly 400 ms database poll covers lost notifications. A secondary alone serves existing data but cannot replace a failed simulator. This is a same-host demonstration. Do not share a WAL file over network storage.

## Verification

```sh
python -m unittest -v
python load_test.py
python smoke.py
```

Tests use temporary databases and disable external AI. Set TEST_REDIS_URL to an isolated Redis URL for the optional pub/sub test and Redis-backed load run. The pub/sub test disables secondary polling. The load harness launches two real server processes, times 50 fans over five live balls, drops them for 5.2 seconds and reconnects each through the other process. Times use the same machine clock from delivery creation to received JSON. The smoke test needs Playwright for Python and Chromium on PATH. It checks mobile interactions, offline reload, reconnection and desktop overflow. The provider tests use a local HTTP stub, including a slow response and an invented statistic.

Offline mode requires one successful visit over localhost or HTTPS. It caches the app shell and recent scorecard. Interactive features require connectivity. Voice uses browser speech recognition when supported and may use a browser vendor's service. Wicket alerts require permission and a connected page. Closed-app Web Push is absent. Browser-specific permission prompts and real microphone input need device testing. No public-link latency or real LLM quality has been verified.

### Restricted previews

The Codex HTTP preview host skips service worker registration because its authenticated proxy can deny worker scripts. The app still renders cached scores in an open tab, but a fresh offline load and service-worker notifications are unavailable there. A muted footer reports this. Other origins attempt registration when available and tolerate failure. The browser smoke test checks a real offline reload on localhost and a separate origin returning HTTP 403 for /sw.js. To test offline manually, wait for the offline-ready footer on localhost, switch the browser network offline, reload the root page, then reconnect and watch the stream resume.
