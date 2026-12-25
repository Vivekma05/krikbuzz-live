# Krikbuzz Live architecture

The application serves one fictional match, `demo`. A single Python process can run the simulator, HTTP API, WebSocket hub and commentary worker. They share a SQLite database on persistent local storage. See the [setup and API contract](README.md) and [staging checks](STAGING.md).

## How a delivery reaches a fan

```mermaid
flowchart TD
    UI["Browser · public/app.js"] -->|HTTP| API["aiohttp routes · server.py"]
    UI -->|WebSocket with last seq| Hub["One stream writer per socket"]
    Hub -->|ball, commentary, chat, state| UI
    API -->|admin simulate| Score["Score and settle · cricket.py"]
    Tick["Simulator · tick"] -->|random event| Score
    Score -->|atomic commit| DB[("SQLite · WAL")]
    API <-->|accounts, picks, chat, history| DB
    DB -->|ordered reads| Hub
    DB -->|pending deliveries| Worker["Background task · enrich"]
    Worker -->|line and summary| DB
    Worker --> AI["Grounding and moderation · intelligence.py"]
    API -->|Ask and chat| AI
    AI -.->|optional bounded request| Provider["provider.py · Chat Completions"]
    AI -.->|offline launcher only| Local["local_ai.py · Qwen on CPU"]
    Tick -.->|optional change signal| Redis["Redis pub/sub · broker.py"]
    Redis -.->|refresh shared database view| Hub
```

1. **Append.** The simulator checks roughly every 80 ms whether 2.3 seconds have elapsed since the last ball. `deliver` takes a SQLite `BEGIN IMMEDIATE` write lock, reads the latest snapshot and checks the interval under the lock. An admin can request an extra ball without the interval check.
2. **Score.** `advance` assigns the next integer sequence. A wide or no-ball adds one extra without advancing the legal count. Six legal balls complete an over. At 30 legal balls or ten wickets the innings ends. The next ball starts a fresh score with a new absolute innings ID. The sequence continues across all cycles.
3. **Settle.** The same transaction inserts the ball and awards points for a completed over. A separate prediction transaction checks the eligible target under the same kind of write lock. The first delivery, even a wide, closes that over. Exact, adjacent and distant buckets earn 10, 3 and 0 points. An unplayed future over has no settlement.
4. **Publish.** `refresh` checks connection changes and SQLite's `data_version` to detect other writers. The hub caches a state frame with the latest ball, next prediction target, leaderboard and latest summary. Each socket reads balls in order from storage. A slow socket awaits its own writes.
5. **Add commentary.** `enrich` scans the oldest row with a missing line. It writes the line and, at innings end, the summary. The ball can reach fans before its commentary. An interrupted worker can resume pending rows after restart.

## Data model

[cricket.py](cricket.py) creates the schema and indexes on connection. Match identity is implicit. Supporting multiple simultaneous matches would require scoping storage keys, queries, streams and broker messages by match.

| Table | Key and stored data | How it is used |
| --- | --- | --- |
| `users` | `id`, unique `email`, `name`, `salt`, `password`, `role` | Password holds a salted scrypt hash. Signup assigns fan. [admin.py](admin.py) promotes an existing account. |
| `sessions` | `hash`, `uid`, `expires` | SHA-256 digest of the bearer token. The API joins to the current user role on protected requests. Logout deletes that session. |
| `balls` | `seq`, `data`, nullable `line` | JSON snapshot includes delivery, timestamp, innings, batter totals, strike pair and cumulative score. A partial index finds missing commentary. |
| `picks` | Composite key `(uid, innings, over)`, `bucket`, nullable `points` | One pick per fan and target. The leaderboard sums settled points by user across cycles and returns up to 100 rows. |
| `chat` | `id`, `uid`, `text`, `ts` | Accepted messages in ID order. An index on user and time supports the rolling quota. |
| `summaries` | `innings`, `data` | One JSON report per completed innings with team, score and three highlights. |
| `provider_calls` | Autoincrement `id`, `ts`, `task`, nullable `seq`, `outcome` | Persistent reservations and outcomes. Ask and moderation have no ball sequence here. The table omits prompts, keys and raw responses. |

The `uid` columns refer to `users.id` by application convention. SQLite foreign-key constraints are absent. The schema stores score snapshots to make restart and replay simple. New deliveries use a versioned JSON array with a fixed field order. The decoder reconstructs the demo identity and nested score from stored values and accepts legacy JSON objects. Batter order and rounded run rate are retained. See the [storage estimates and upgrade precautions](STAGING.md#storage-estimate-for-a-continuous-run).

## Reconnect and recovery

For example, a fan who last received 42 reconnects with `/ws?matchId=demo&since=42`. The same coroutine sends 43 onward in ascending batches of up to 128 and advances its cursor after each send. If 46 arrives while 43–45 are in flight, the next batch or revision check picks it up. There is no separate switch to a live queue.

The browser discards duplicates and closes the socket on a sequence gap. It retries after 1.5 seconds using its last contiguous ball. A first visit normally starts 36 balls behind the head. The browser retains up to 36 balls in local storage and [sw.js](public/sw.js) caches the app shell for offline reload. Only ball frames advance the cursor. Chat resumes with up to 40 recent messages. The server also rechecks commentary for the last 36 deliveries through the reconnect cursor.

For a cached reconnect, the browser includes the last ball's Unix timestamp as `sinceTs`. One indexed lookup checks whether the sequence still identifies that delivery. An absent or mismatched row triggers a reset to the latest 36 deliveries. This check detects a replaced cursor after a database restore. It cannot prove that earlier history is identical. Clients using only `since` retain ordered replay without this check.

The browser processes each replay frame in order and keeps the latest 36 balls in memory. It updates the DOM and local storage at the first state frame or on disconnect, avoiding repeated layout and storage writes while catching up. Subsequent live deliveries render immediately.

## AI and chat boundaries

- The standard server trains a 32-hidden-unit neural network on the examples in [match_language.py](match_language.py) once per process. At each ambiguous word the model scores the vocabulary given the event or detail context and two previous words. The decoder restricts sampling to valid continuations and seeds the sampler with the sequence for reproducible retries within the same model version. Names and numbers come from the stored snapshot. Inference runs in a thread outside the scoring transaction when no optional provider selection is accepted. Vocabulary coverage is bounded by the examples. Add examples and grounding tests when extending the event set.
- The optional [offline launcher](local_ai.py) injects a local model instead of constructing the HTTP provider. Qwen scores one token per allowed label. A single executor thread runs inference, with at most three outstanding jobs including any timed-out jobs still finishing. When full, the launcher immediately returns the task fallback. This protects the event loop but can reduce AI coverage during bursts. Model data stays outside Git and local outcomes are logged separately from HTTP reservations.
- [intelligence.py](intelligence.py) computes candidate lines from stored facts. Ask uses the snapshot at request time and refuses unsupported questions before contacting a model. The answer may be older than the visible score by the time it arrives. The summary ranks three fixed highlights by choosing the lead item.
- [provider.py](provider.py) accepts only an exact allowed choice after trimming whitespace. It reserves an attempt before sending a request, enforcing a database-wide lifetime ceiling and rolling minute limit. A timeout still consumes the slot. Ask defaults to 10 seconds, other tasks to 1.6 seconds. Commentary and summaries run outside the delivery transaction.
- Chat checks the five-message quota before moderation and again inside the insert transaction. Local rules and a character n-gram classifier can reject abuse with HTTP 422. An optional provider can veto other messages. Strict mode returns 503 when a required verdict is unavailable. Rejected messages never enter the chat stream.

## Deployment trade-offs

| Choice | Benefit and limit |
| --- | --- |
| One worker and a local WAL database | Transactions keep scoring and settlement consistent. SQLite serializes writers. Synchronous database work can delay the event loop. [hosting.py](hosting.py) requires a mounted volume on Railway. Health checks detect unavailable storage or a stale simulator on a worker. They do not establish long-term durability. |
| Optional Redis notifications | A second hub on the same host can refresh sooner. Both processes must see the same SQLite file. A roughly 400 ms polling fallback covers missed signals. A secondary with `WORKER=0` cannot take over simulation. |
| Bounded AI choices | Prevents arbitrary generated statistics at the cost of limited phrasing and question coverage. Both the classifier and local LLM can miss abuse or flag benign text. Hosted provider acceptance remains unverified. |
| Per-socket replay | Straightforward ordering and recovery. At 100,000 fans, expect connection limits, per-socket polling, repeated reads and JSON encoding to constrain one host. This is a projection. A larger deployment would need multiple gateways, shared transactional storage, bounded send queues and reusable encoded frames. HTTP replay fixes the maximum sequence at request start and streams 128 rows at a time. Commentary can change between batches. Long reads still consume CPU and bandwidth. |
