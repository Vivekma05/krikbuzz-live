# Krikbuzz Live

A mobile cricket centre for the India AI Open. The simulator alternates five-over India and Australia innings indefinitely. Names and events are fictional. There is no chase target or winner. The single match ID is `demo`.

[Architecture and data model](ARCHITECTURE.md) · [Local configuration](.env.example) · [Staging and verification](STAGING.md)

## Feature status

The original feature checks below are from 21 December 2026. **Hosted LLM acceptance and continuous hosting through 31 January 2027 remain unverified.** See [offline inference](#offline-inference) for a separate local model option.

| Feature | Evidence and limits |
| --- | --- |
| Accounts and roles | Local contract tests covered signup, login, logout, fan restrictions and admin simulation. |
| Scoring and replay | Local tests covered extras, wickets, innings rollover, replay during writes and restart with temporary storage. Railway restart persistence still needs a check against saved historical balls. |
| Backup and recovery | A [local restore rehearsal](STAGING.md#sqlite-backup-and-restore-rehearsal) checked a live SQLite snapshot, a fan login and session, settled prediction points, chat, pending commentary, replay and the next live ball. No hosted backup was taken. |
| Live delivery | A two-process loopback run received 250/250 live balls across 50 clients, with 136 ms maximum delay and 50 successful cross-port reconnects. The project handoff reports 1,000/1,000 live receipts and 150/150 replays on one public route with AI disabled, before the Ask change. |
| Predictions and leaderboard | Local tests covered lock timing, concurrent duplicate picks, bucket scoring and live leaderboard updates. |
| Chat and AI | Broadcast, rate limits, abuse rejection, local answers, three highlights and delayed or invalid provider responses were exercised locally. See the AI usage log below for the distinction between stubs and real calls. |
| Mobile and offline | Headless Chrome checks covered 360 px and 1280 px layouts, fan interactions, offline reload, reconnection and a blocked service worker. Keyboard and screen-reader support still needs a full manual review. |
| Optional features | Redis pub/sub is implemented. The latest local suite skipped its isolated Redis test. Voice input and connected-page wicket alerts need device testing. Closed-app Web Push is absent. |

## Reading the continuous demo

Each cycle is a pair of independent innings. India bats first and Australia second. The next ball after Australia finishes starts a new cycle with India. The UI labels API innings 3 as “Cycle 2 · Innings 1/2”. Keep using the absolute innings value returned by `nextOver` in predictions. Resetting this identifier would collide with previous picks. Scores and batter totals start fresh each innings, while the delivery sequence, chat and leaderboard continue across cycles. Feed dividers and summary headings identify prior innings. Ask uses the current innings only.

## Run locally

Use Python 3.12 with SQLite support. Run from the repository root. The browser uses plain HTML, CSS and JavaScript. No frontend build step, Redis server or provider key is required for the local demo.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

**macOS or Linux**

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

With a clean environment the server creates `cricket.db` in the working directory and starts the simulator. Open http://127.0.0.1:3000/api/health and check for `{"status":"ok"}`, then open http://127.0.0.1:3000 and watch for new balls. Stop the server with Ctrl+C. Use the same virtual environment for the commands below. In PowerShell, replace `python` with `.\.venv\Scripts\python.exe`.

### Test login guidance

There are no seeded accounts or shared passwords. Automated tests use temporary databases. Their users do not exist in a fresh demo.

1. **Guest.** Watch the feed without signing in. After a ball arrives, ask “Who is the top scorer?” and compare the answer with the scorecard at question time.
2. **Fan.** Choose **Sign in → Create account**. Enter your own test email, a password of at least eight characters and a display name. Choose **Continue**, then sign out and sign back in with the same email and password. Pick a bucket for the displayed target and send a benign chat message.
3. **Admin, local only.** If you need to test simulation, register a separate local account. From a trusted shell in the same directory with the same `DB` setting, run `python admin.py <registered-email>`, replacing the entire placeholder with that account's email. This changes its role in the database. Sign in again for an updated user response. Use its bearer token for the simulate endpoint. Keep the fan account separate for prediction tests.

Signup always assigns fan. The API checks current roles in SQLite on each protected request. The admin may add a random delivery and cannot predict. Random bearer tokens expire after seven days. Only their SHA-256 digests and individually salted scrypt password hashes are stored. Logout invalidates the current session. Use HTTPS outside loopback. Browser tokens are in local storage, so script injection would be a security risk. Chat and user names are rendered as text.

### Configuration

[.env.example](.env.example) is a reference for local use. The application reads process variables directly. Copying the file to `.env` alone has no effect. Start with a clean shell or set the variables explicitly before starting Python. For example, `$env:LLM_CALL_LIMIT='0'` in PowerShell or `export LLM_CALL_LIMIT=0` in a POSIX shell disables external model calls. Keep secrets outside the repository. On Railway, use the assigned port and mounted database path described in [STAGING.md](STAGING.md).

| Environment | Default and meaning |
|---|---|
| HOST, PORT | 127.0.0.1, 3000 locally. An assigned PORT defaults to 0.0.0.0 unless HOST overrides it |
| DB | cricket.db locally, under the mounted volume on Railway |
| WORKER | 1 runs simulator and commentary. Use 0 on secondary hubs |
| REDIS_URL | unset or empty uses local polling |
| TEST_REDIS_URL | unset or empty skips the optional Redis integration test. Use only an isolated test instance |
| LLM_API_KEY | unset keeps all processing local |
| LLM_BASE_URL | https://api.openai.com/v1, without /chat/completions |
| LLM_MODEL | gpt-4o-mini for compatibility. Select a currently available model explicitly on staging |
| LLM_CALL_LIMIT | 0 disables all remote calls. Positive values cap lifetime attempts per database |
| LLM_RPM | 40 attempts in a rolling 60 seconds, capped at 20 in free-only mode |
| LLM_FREE_ONLY | Set to 1 to require the [free router and daily quotas](STAGING.md#real-provider-acceptance-gate). Enforced automatically when Railway project or environment IDs are present or the model is openrouter/free. Other local configurations default to 0. |
| LLM_TASKS | commentary,summary,ask,moderation |
| LLM_ASK_TIMEOUT_SECONDS | 10 by default. Accepts 2 to 12 seconds inclusive, including decimals |
| LLM_STRICT_MODERATION | 0 uses local classification if the provider is unavailable. 1 requires a provider verdict |

Supply the API key through the environment or secret manager. No dotenv loader. Enabling it sends ball data, eligible questions and chat text to the selected provider. Each attempt requests at most 48 output tokens. All tasks share the same persistent cap. The simulator can exhaust a small cap within minutes. Public deployment needs additional request quotas, monitoring, TLS, backups and a supervised worker.

Ask uses the score snapshot taken when the question arrives. Its provider deadline covers connection through reading the response. Live balls continue during the wait, so the answer may describe an earlier delivery. An invalid timeout setting skips Ask dispatch without consuming a slot. Timeouts and unapproved answers consume a slot and return the original computed fact without retrying. Commentary, summary and moderation each retain a 1.6-second provider deadline.

## Free commentary on every ball

Run `python server.py` with the standard requirements and `LLM_CALL_LIMIT=0`. No API key, model download or GPU is needed. [match_language.py](match_language.py) trains a small neural next-word model at startup on original cricket examples. It combines a play description with a grounded detail about the score, batter, extras or over. The vocabulary is deliberately narrow. This is a domain-specific model, not a general-purpose LLM.

The worker uses the neural model whenever no optional model selection is available. The separate Qwen launcher still prefers Qwen. To keep commentary local while testing HTTP Ask, set `LLM_TASKS=ask`. The [hosting checklist](STAGING.md#railway-continuity-checklist) explains availability and disk limits.

## Offline inference

Run `python local_ai.py` from the repository root to use a local Qwen2.5-0.5B-Instruct model for commentary, Ask, summary ordering and moderation. It binds to `127.0.0.1` and defaults to port 3000. Stop any other server using that port first. For an isolated demo, set `DB` to a new local database filename. No API account, provider key or external inference service is required.

1. Use the app dependencies plus [requirements-local-ai.txt](requirements-local-ai.txt). For a new environment, run `python -m pip install -r requirements.txt -r requirements-local-ai.txt`.
2. Create `.local-model` beside [local_ai.py](local_ai.py). Save [model_int8.onnx](https://huggingface.co/onnx-community/Qwen2.5-0.5B-Instruct/resolve/22942cb7d7ba4cc81bb4673549ca4d4614469b5e/onnx/model_int8.onnx) and [tokenizer.json](https://huggingface.co/onnx-community/Qwen2.5-0.5B-Instruct/resolve/22942cb7d7ba4cc81bb4673549ca4d4614469b5e/tokenizer.json) directly inside it. Together these files are about 519 MB. Git ignores this directory. The launcher checks both SHA-256 digests before loading. Missing or mismatched files stop startup.
3. Start the launcher and open http://127.0.0.1:3000. Wait for a ball, ask “Who is the top scorer?” and check the console for `task=commentary` and `task=ask` with `local=accepted`. Fan chat first passes the existing rules and classifier. A local block can return 422 before the LLM runs.
4. To exercise the model in tests, set `TEST_LOCAL_AI=1` in the test process environment and run `python -m unittest -v test_local_ai`. Without that flag the tests skip the model files.

See the [free hosting candidate and verification steps](STAGING.md#free-hosting-candidate-for-offline-ai). Hosted inference remains unverified.

The model scores the next token among allowed labels. The server supplies every candidate sentence and statistic. It uses the selected label to choose wording or a chat verdict. The model can misclassify abuse. Do not rely on it as the only moderation layer. The optional launcher never constructs the HTTP provider. Remote call caps and `provider_calls` apply only to the HTTP path. Local decisions appear in the console as `local=accepted`, `busy`, `timeout`, `invalid` or `error`. The last four use the existing fallback, including HTTP 503 when strict moderation requires a missing verdict.

The ordinary `python server.py` entry point and Railway configuration do not load these files. Local inference results do not establish that the hosted service runs a model.

## AI usage log

| Date | Use | Evidence and outcome |
| --- | --- | --- |
| 21 Dec 2026 | Runtime AI design | [intelligence.py](intelligence.py) computes the eligible answers, commentary and highlights. The optional model selects allowed wording or a moderation verdict. With the example settings, local logic supplies the text and a local classifier and rules screen chat. |
| 21 Dec 2026 | Earlier OpenRouter trial, reported in the project handoff | One Ask request to `openrouter/free` timed out at the former 1.6-second deadline. The application returned its local answer. The upstream HTTP 200 does not prove the application accepted any model text. |
| 21 Dec 2026 | AI-assisted development and local verification | Codex helped implement and test the bounded Ask timeout and document the architecture. A loopback stub returned an allowed answer after two seconds while new balls arrived. Separate tests covered timeouts, invented statistics and quota enforcement. No external model was used for those tests. |
| 22 Dec 2026 | Offline Qwen verification | Codex helped integrate and test local CPU inference. With a synthetic four, the real model selected a commentary line and a grounded top-scorer answer. An unsupported question was refused before inference. With a test identity, the model allowed one benign message and rejected one insult (HTTP 422). Other exploratory examples showed missed abuse. This small check does not establish moderation accuracy. |
| 23 Dec 2026 | Chat moderation regression checks | Expanded the local rules for threats and obfuscated insults and added cricket phrases to the classifier's benign examples. API tests checked that blocked messages stayed out of storage and left the five-message quota intact. The offline model test also passed. The full local run passed 36 tests with one optional Redis skip. |
| 23 Dec 2026 | Local commentary | Codex helped build a small constrained neural language model. The storage probe generated lines for 50,000 simulated deliveries with no remote requests. Hosted performance remains unverified. |
| 24 Dec 2026 | Recovery tests | Codex helped implement SQLite snapshot checks and a restore rehearsal using temporary data. The restored worker completed five pending lines and retained the existing commentary. The local suite passed 45 tests with one optional Redis skip. |

For a provider audit, check the task and `provider=accepted` together in the server log and compare the output with the stored match snapshot. The `provider_calls` table records reserved attempts and outcomes. Skipped requests have no row. A plausible answer alone cannot distinguish fallback from a real model selection. See [STAGING.md](STAGING.md) for the verification procedure.

## HTTP and WebSocket

Use JSON request bodies. Signup, login and Ask are public. Send `Authorization: Bearer <token>` for logout, both prediction routes, chat posting and admin simulation.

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
| POST /api/matches/demo/ask | question → answer. When a ball exists, response headers identify the snapshot used. |
| POST /api/matches/demo/simulate | admin only, empty body → one extra delivery |

A ball frame contains type `ball`, seq, ts (Unix seconds), innings, over, event, runs (delivery including extras), wicket, legal, batter, scores, overRuns and cumulative score with runs, wickets, legalBalls, overs and runRate. Commentary can initially be null. Separate `commentary` frames reference that ball by seq. `chat` uses message IDs. `state` carries nextOver, leaderboard, latest summary and lastBall. Only advance the cursor for ball frames. Chat joins include the latest 40 messages.

Returning browsers include an optional `sinceTs` with the original timestamp of the delivery at `since`. If that delivery is missing or has a different timestamp after a restore, the server first sends a `reset` frame. Discard the stale cache, adopt the frame's `since` value and process the new timeline. This starts up to 36 balls behind the current head. Matching cursors still receive every missed delivery. Sequence-only clients retain the original protocol and never receive this frame.

Ask returns the same JSON body shape even when no deliveries exist. For a nonempty innings, `X-Krikbuzz-Team`, `X-Krikbuzz-Innings` and `X-Krikbuzz-Seq` refer to the last stored ball when the server took the snapshot. The browser labels the answer with that team, cycle, innings and delivery. If multiple questions are in flight, only the latest submission can update the answer.

## Walkthrough

**How does replay avoid gaps?** The worker checks elapsed time and reads the latest row under BEGIN IMMEDIATE. Every 2.3 seconds it appends seq + 1 and settles completed predictions in the same transaction. The sequence never resets. A single writer coroutine per socket reads committed rows after its cursor in batches of 128, advances only after each send and continues from that cursor when awakened. There is no handoff between a history reader and a separate live broadcaster. A commit during replay is either in the next batch or seen on the next revision. Slow sockets await their own writes. The client ignores duplicate deliveries and reconnects on gaps with its last contiguous sequence. First visits request the latest 36 deliveries. Returning browsers retain the last 36 locally. Full replay remains available from zero.

**What locks a pick?** An over starts on its first delivery, including a wide. A write transaction checks the next eligible one-based innings and over against the latest committed ball. The primary key enforces one pick per user and target. Stale or duplicate picks receive 409. During over five the next target is over one of the following innings. Ten wickets end an innings early. Picks for overs never played earn nothing. Settlement gives 10, 3 or 0 according to bucket distance. Wides and no-balls here are single extras only. W is a legal dismissal. Only legal balls advance the over, and run rate is total runs times six divided by legal balls, or zero before any legal delivery. Overs use quotient and remainder, never decimal arithmetic.

**How are invented stats prevented?** The local decoder restricts words to valid cricket phrases and fills slots from the stored ball. Optional providers select from a closed set of server-rendered lines. An exact allowlist check discards any other text. Commentary uses only that delivery's persisted snapshot and is added asynchronously by a restartable pending-row scan. The final report has three facts about the leading batter, highest scoring over and run rate. The model chooses the lead highlight. Ask recognizes bounded current-innings intents for score, wickets, overs, top scorer, rate, this over and last ball. It computes facts from stored data before offering verified wording. Ties show the first leader. Unsupported queries are refused before model access. This limits variety and paraphrase coverage. Without an accepted provider result, the neural decoder handles commentary and the server computes answers and summaries. Moderation combines normalized terms, a small local character n-gram logistic regression trained on in-code examples, and an optional provider veto. The tiny local corpus can miss abuse and flag harmless text. It has no production accuracy claim.

**What breaks first at 100,000 fans?** Expect socket and file descriptor limits first on an untuned host, then per-socket polling, SQLite reads and repeated JSON serialization on the event loop. A 600-byte ball alone costs about 60 MB per broadcast before additional state, TLS and chat. Shard connections over gateways, encode each frame once per hub, bound queues, disconnect laggards to resume by cursor and protect against reconnect storms. Move the durable log and writes to a shared transactional database with an ordered outbox. Cache leaderboard projections and paginate historical reads. HTTP history streams in batches of 128. Full replay still costs bandwidth and clients parsing the entire response need memory proportional to its size. See the [storage measurements and optional backup conversion](STAGING.md#storage-estimate-for-a-continuous-run).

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

If Chromium is outside PATH, set `CHROMIUM_PATH` to the full path of an existing Chrome or Chromium executable. The smoke test checks keyboard access to Ask, the account dialog and leaderboard, widths of 320, 360 and 1280 pixels, and delayed replies across innings and overlapping questions. For manual testing, use Tab to reach the skip link, Enter to focus Ask and Escape to leave the account dialog. Check announcements with a real screen reader as a separate step.

The local suite at `48289c2` passed 29 tests and skipped the optional Redis test on Windows with Python 3.11.9, aiohttp 3.14.1 and scikit-learn 1.9.0. That run used installed versions different from the project pins. The browser smoke run used installed Chrome with an executable-path override.

Offline mode requires one successful visit over localhost or HTTPS with a working service worker. It caches the app shell and recent scorecard. Interactive features require connectivity. Voice uses browser speech recognition when supported and may use a browser vendor's service. Wicket alerts require permission and a connected page.

### Restricted previews

The Codex HTTP preview host skips service worker registration because its authenticated proxy can deny worker scripts. The app still renders cached scores in an open tab, but a fresh offline load and service-worker notifications are unavailable there. A muted footer reports this. Other origins attempt registration when available and tolerate failure. The browser smoke test checks a real offline reload on localhost and a separate origin returning HTTP 403 for /sw.js. To test offline manually, wait for the offline-ready footer on localhost, switch the browser network offline, reload the root page, then reconnect and watch the stream resume.
