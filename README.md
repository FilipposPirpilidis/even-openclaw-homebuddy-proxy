# Even OpenClaw HomeBuddy Proxy

This project connects the AI feature in the Even Realities app to an OpenClaw
assistant. It can call the OpenClaw Gateway directly for lower latency, or use
Telegram as a compatibility transport.

It is a small HTTP service with an OpenAI-compatible endpoint. A question from
the glasses is sent either to the Gateway HTTP API or to a Telegram bot using a
real Telegram user session. The service waits for the final reply and returns
that text to the glasses.

An optional Home Assistant route can handle a small set of voice commands
locally. It supports both exact phrases and an optional strict multilingual
intent grammar. Those commands do not go through Telegram or an AI model,
which makes common actions such as turning off a light noticeably faster.

## How it fits together

```text
Even glasses
    |
    v
Even Realities app
    |
    v
This proxy ---------------> Home Assistant
    |                       (optional local commands)
    +---------------------> OpenClaw Gateway (direct mode)
    |
    +---------------------> Hermes Agent API (Hermes mode)
    |
    +---------------------> Telegram bot -> OpenClaw (Telegram mode)
```

Direct mode uses a stable, server-controlled OpenClaw session identity. Telegram
mode is deliberately locked to one Telegram target ID. The proxy never accepts
an arbitrary Gateway agent, session identity, or Telegram destination from the
public request.

## What it handles

- An OpenAI-compatible `POST /v1/chat/completions` endpoint
- A `POST /` compatibility endpoint for clients that only accept a base URL
- Model discovery through `GET /v1/models`
- Bearer-token authentication
- Direct OpenClaw Gateway transport with a stable conversation session
- Optional enriched last-known-location Markdown in OpenClaw's workspace
- A persistent Telegram user session through Telethon
- Correlation of each request with the Telegram response that follows it
- Filtering of temporary messages such as `Working`, `Thinking`, and
  `Web Fetch: running`
- Waiting briefly for message edits before returning the final response
- Optional exact-match and strict intent-based Home Assistant commands
- Greek command normalization, including accents, case, final sigma, and
  speech-recognition punctuation
- Docker health checks and an unprivileged runtime user

The service is intentionally non-streaming. The glasses receive one final
answer after OpenClaw completes the turn.

## Requirements

- A Linux machine with Docker and Docker Compose. A Raspberry Pi 4 or newer is
  a good fit.
- An OpenClaw or Hermes installation reachable from the proxy container.
- Direct mode: the Gateway Chat Completions endpoint and its bearer token.
- Telegram mode: a working OpenClaw Telegram channel, its bot, and Telegram API
  credentials from [my.telegram.org](https://my.telegram.org).
- The phone running the Even Realities app must be able to reach the proxy.

Home Assistant is optional and independent of the selected OpenClaw transport.

## 1. Prepare the configuration

Clone the repository and create the local environment file:

```bash
git clone https://github.com/FilipposPirpilidis/even-openclaw-homebuddy-proxy.git
cd even-openclaw-homebuddy-proxy

cp .env.example .env
chmod 600 .env
```

Open `.env`, choose `direct`, `telegram`, or `hermes`, and set the proxy token and
bind address:

```dotenv
OPENCLAW_TRANSPORT=direct
PROXY_BEARER_TOKEN=replace_with_a_long_random_value
PROXY_BIND_ADDRESS=192.168.1.50
```

Generate a bearer token with:

```bash
openssl rand -hex 32
```

`PROXY_BIND_ADDRESS` should normally be the LAN address of the machine running
the service. Keeping it explicit avoids exposing the port on every interface.

### Direct OpenClaw mode

Enable the Gateway's OpenAI-compatible Chat Completions endpoint. For an
OpenClaw Docker installation, run this from its Compose directory:

```bash
docker compose exec openclaw-gateway \
  node dist/index.js config set \
  gateway.http.endpoints.chatCompletions.enabled \
  true
```

Configure the proxy with the existing Gateway bearer token. Keep this secret
inside `.env`; it must never be sent to the glasses or exposed through the
public endpoint:

```dotenv
OPENCLAW_TRANSPORT=direct
OPENCLAW_BASE_URL=http://host.docker.internal:18789
OPENCLAW_GATEWAY_TOKEN=your_existing_gateway_token
OPENCLAW_AGENT=openclaw/default
OPENCLAW_SESSION_USER=even-homebuddy-glasses
OPENCLAW_SESSION_STATE_PATH=/data/openclaw-session.json
OPENCLAW_TIMEOUT_SECONDS=240
```

`OPENCLAW_SESSION_USER` is deliberately configured on the server. Reusing it
gives the glasses a stable OpenClaw conversation without trusting a caller-
supplied session identifier. The Compose service maps `host.docker.internal`
to the Linux Docker host automatically.

### Direct Hermes mode

The client still talks to this proxy's `/v1/chat/completions` with its existing
proxy token and model ID. Local Home Assistant commands still run before routing
ordinary chat. No Telegram credentials are needed in this mode.

On the Hermes host, enable the regular [Hermes API Server](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server)
and verify it locally first. The Webapp port is **not** the API port. Give the
proxy container a private route to the API, for example through a secured SSH
tunnel or a private HTTPS endpoint. Don't publish the API to the internet:
the API key can authorize use of the Hermes agent's enabled tools. For an SSH
tunnel, ensure the listener is reachable **from the container**; the Pi host's
`127.0.0.1` is not the container's loopback.

In the deployed proxy's existing `.env`:

```dotenv
OPENCLAW_TRANSPORT=hermes
HERMES_BASE_URL=https://hermes-private.example.net
HERMES_API_KEY=your_hermes_api_server_key
HERMES_MODEL=hermes-agent
```

Use the actual private origin with no `/v1` suffix. The upstream key must match
Hermes' `API_SERVER_KEY`; do not put it into the client or replace
`PROXY_BEARER_TOKEN`. Rebuild/recreate only the proxy service:

```bash
docker compose config --quiet &&
  docker compose up -d --build --no-deps telegram-proxy
```

Check `/healthz` for `transport: hermes`, then send an authenticated completion
to test upstream reachability. Health by itself does not probe Hermes.
Hermes uses a proxy-generated session ID stored separately under
`/data/hermes-session.json`. Reset commands start a new Hermes chat without
deleting history. OpenClaw's saved location is not forwarded to Hermes.
To switch back, restore `OPENCLAW_TRANSPORT=direct` (or `telegram`) and recreate
the proxy. A failed Hermes request never automatically falls back to OpenClaw.

### Starting a fresh direct conversation

Both direct backends recognize these exact chat commands before contacting the agent:

- `/new` or `/reset`
- `new conversation`, `start a new conversation`, or `reset our conversation`
- `νέα συζήτηση`, `ξεκίνα μια νέα συζήτηση`, or
  `δημιούργησε νέα συζήτηση`

Matching is case-, accent-, and trailing-punctuation-insensitive, but remains
exact. A longer discussion containing those words does not reset the session.
The proxy rotates the stable OpenClaw `user` identity and stores it at
`OPENCLAW_SESSION_STATE_PATH`, inside the existing `/data` volume, so the new
conversation survives container restarts. In Hermes mode the equivalent is
the `X-Hermes-Session-Id` header and `HERMES_SESSION_STATE_PATH`.
Old sessions are retained.

Apps may reset the same session explicitly with the proxy bearer token:

```bash
curl -X POST http://192.168.1.50:18989/v1/session/reset \
  -H "Authorization: Bearer ${PROXY_BEARER_TOKEN}"
```

The endpoint returns:

```json
{
  "reset": true,
  "message": "New conversation started."
}
```

This proxy-managed endpoint is available only in direct mode. Telegram mode
continues to pass `/new` and `/reset` to OpenClaw's native channel commands.

#### Optional last-known-location file

Direct mode can turn a location explicitly shared by the client into a small
Markdown file inside OpenClaw's workspace. It does not add coordinates to every
chat request. It is disabled by default. Create the host directory first:

```bash
sudo install -d -o pi -g pi -m 2770 \
  /home/pi/.openclaw/workspace/location
```

Then enable it in `.env`:

```dotenv
LOCATION_CONTEXT_ENABLED=true
LOCATION_STATE_PATH=/data/client-location.json
LOCATION_MARKDOWN_PATH=/openclaw-location/latest.md
LOCATION_MAX_AGE_SECONDS=86400
LOCATION_DISPLAY_TIMEZONE=Europe/Athens
LOCATION_ENRICHMENT_ENABLED=true
LOCATION_ENRICHMENT_CACHE_SECONDS=900
LOCATION_NEARBY_RADIUS_METERS=250
LOCATION_OSM_USER_AGENT="HomeBuddy-OpenClaw/1.0 (+https://github.com/FilipposPirpilidis/even-openclaw-homebuddy-proxy)"
OPENCLAW_LOCATION_DIR=/home/pi/.openclaw/workspace/location
OPENCLAW_WORKSPACE_GID=1000
```

No location exists until an authenticated client sends one. The state file is
stored in the existing `/data` volume with permissions `0600`. The public
Markdown is written as `/openclaw-location/latest.md` in the proxy and appears
on the host as `/home/pi/.openclaw/workspace/location/latest.md`. Coordinates
are not written to application logs. `LOCATION_MAX_AGE_SECONDS` controls the
`fresh` status reported by the API.

The proxy generates the Plus Code locally. When enrichment is enabled, it also
uses Nominatim to reverse-geocode the address and Overpass to find the closest
named landmark. Enrichment has a short coordinate cache and respects public
service pacing. If either service is unavailable, the raw location and Plus
Code are still written successfully.

Update the last known location:

```bash
curl -X POST http://192.168.1.50:18989/v1/location \
  -H "Authorization: Bearer ${PROXY_BEARER_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "enabled": true,
    "latitude": 37.9838,
    "longitude": 23.7275,
    "accuracy_meters": 20,
    "captured_at": "2026-11-23T15:30:00Z"
  }'
```

`captured_at` is optional and defaults to the time the proxy receives the
update. When supplied, it must be an ISO 8601 timestamp with a timezone. The
client sends location only through this endpoint; chat-completion payloads do
not carry or inject location context.

The generated file has this form:

```markdown
# Last Known Location

- **Captured:** 2026-11-23T16:28:01+00:00 (18:28 EET)
- **Latitude:** 38.258340
- **Longitude:** 21.747959
- **Accuracy:** ~13 m
- **Address:** Κορίνθου – Πατρών, Πάτρα 264 41
- **Nearby landmark:** Patra Fitness (γυμναστήριο)
- **Plus Code:** 8GC37P5X+85
- **Map data:** © OpenStreetMap contributors
```

Read the stored status:

```bash
curl http://192.168.1.50:18989/v1/location \
  -H "Authorization: Bearer ${PROXY_BEARER_TOKEN}"
```

Stop sharing and delete the stored location immediately:

```bash
curl -X DELETE http://192.168.1.50:18989/v1/location \
  -H "Authorization: Bearer ${PROXY_BEARER_TOKEN}"
```

The client can alternatively send `{"enabled": false}` to `POST /v1/location`.
That removes both the private JSON state and `latest.md`. All location endpoints
require the proxy bearer token and are available only when direct mode and the
location feature are enabled.

### Telegram compatibility mode

For Telegram mode, also configure:

```dotenv
OPENCLAW_TRANSPORT=telegram
TELEGRAM_API_ID=12345678
TELEGRAM_API_HASH=your_api_hash
TELEGRAM_TARGET=YourOpenClawBotUsername
```

## 2. Authorize the Telegram user session (Telegram mode only)

Build the image and run the interactive login helper:

```bash
docker compose build
docker compose --profile login run --rm telegram-login
```

Enter your Telegram phone number, login code, and two-step password if Telegram
asks for it. The helper prints two IDs:

```text
Authorized Telegram user id: 123456789
Resolved Telegram target id: 987654321
```

Put the resolved target ID in `.env`:

```dotenv
TELEGRAM_TARGET_ID=987654321
```

The login session is stored in the Docker volume named `telegram-session`.
Treat that volume as a credential. Anyone who obtains the session file may be
able to use the Telegram account.

## 3. Check the OpenClaw Telegram channel (Telegram mode only)

The Telegram bot must already be able to receive a message and return an
OpenClaw answer. Test that in the Telegram app before starting the proxy.

OpenClaw should reply directly to incoming Telegram messages. In current
OpenClaw releases, the relevant setting is:

```bash
openclaw config set channels.telegram.replyToMode all
```

If OpenClaw runs in Docker, execute the equivalent command inside its gateway
container. Configuration commands can change between releases, so use the
command documented by the OpenClaw version you have installed if this setting
has moved.

## 4. Start the proxy

```bash
docker compose up -d telegram-proxy
docker compose ps
docker compose logs --tail 100 telegram-proxy
```

The first Telegram-mode start normally takes a few seconds while Telethon
connects. Check the health endpoint from another device on the same network:

```bash
curl http://192.168.1.50:18989/healthz
```

A healthy response looks like this:

```json
{
  "ok": true,
  "status": "live",
  "transport": "direct",
  "openclaw_agent": "openclaw/default",
  "telegram_target_id": null,
  "home_assistant_offline_commands": false,
  "offline_command_count": 0
}
```

## 5. Test the OpenAI-compatible endpoint

Run this from the proxy host, after loading the token from `.env`:

```bash
set -a
source .env
set +a

curl --max-time 240 -sS \
  http://${PROXY_BIND_ADDRESS}:${PROXY_PORT:-18989}/v1/chat/completions \
  -H "Authorization: Bearer ${PROXY_BEARER_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "openclaw",
    "messages": [
      {
        "role": "user",
        "content": "Reply with exactly: proxy works"
      }
    ],
    "stream": false
  }'

unset PROXY_BEARER_TOKEN
```

The selected OpenClaw transport should process the request, and its final reply
should be in the JSON response. In direct mode, nothing is posted to Telegram.

## 6. Add it to the Even Realities app

Create a custom AI provider or agent in the Even Realities app using:

- **Server URL:** `http://192.168.1.50:18989/v1/chat/completions`
- **API key:** the value of `PROXY_BEARER_TOKEN`
- **Model:** `openclaw`

The exact field names depend on the app release. Enter the complete endpoint,
including `/v1/chat/completions`; the Even Realities app does not append that
path automatically.

Start with a simple question. In Telegram mode, keep the Telegram chat open for
the first test so you can see the request and the final OpenClaw response.

## Optional Home Assistant commands

Home Assistant routing is useful for short, predictable commands that should
not wait for an OpenClaw turn. It is an allowlist, not a general natural-
language parser.

When a user message matches a configured phrase, the proxy calls the specified
Home Assistant service and returns the configured response. Messages that do
not match continue through the selected OpenClaw transport normally.

### Enable it

Create the local command file:

```bash
cp config/offline_commands.example.json config/offline_commands.json
chmod 644 config/offline_commands.json
```

Edit its Home Assistant URL and entity IDs. Then add a Home Assistant long-lived
access token to `.env`:

```dotenv
HOME_ASSISTANT_TOKEN=your_long_lived_access_token
```

Keep the token in `.env`; do not put it in the JSON file.

Restart the service after changing the command file:

```bash
jq -e . config/offline_commands.json >/dev/null
chmod 644 config/offline_commands.json
docker compose up -d --force-recreate telegram-proxy
```

The container runs as an unprivileged user, so the JSON file must be readable.
If the service reports `Permission denied: /config/offline_commands.json`, run
the `chmod 644` command again. Some editors replace a file and reset its
permissions when saving.

### Command format

```json
"turn off the kitchen lights": {
  "domain": "light",
  "service": "turn_off",
  "service_data": {
    "entity_id": "light.kitchen"
  },
  "response": "Kitchen lights turned off."
}
```

Useful Home Assistant service combinations include:

- `light.turn_on` and `light.turn_off`
- `switch.turn_on` and `switch.turn_off`
- `script.turn_on`

Scripts should be run with `script.turn_on`. Avoid retrying or treating scripts
as toggles, since a script may perform a non-idempotent action.

### Matching rules

Matching is exact after normalization:

- Leading, trailing, and repeated spaces are normalized.
- Uppercase and lowercase are equivalent.
- Greek accents are ignored.
- Greek `ς` and `σ` are equivalent.
- Trailing punctuation such as `.`, `,`, `!`, `?`, and `;` is ignored.

For example, these normalize to the same command:

```text
Άναψε όλα τα φώτα
άναψε όλα τα φώτα
ΑΝΑΨΕ ΟΛΑ ΤΑ ΦΩΤΑ
αναψε ολα τα φωτα
Άναψε όλα τα φώτα!
```

Different words are still different commands. `σβήσε το φως` does not
automatically mean the same thing as `κλείσε το φως`; add both phrases if both
should work. Internal spaces also matter, so `μικρόφως` and `μικρό φως` are
separate phrases.

The service rejects two phrases that become identical after normalization.
This catches accidental duplicates during startup rather than selecting an
action unpredictably.

### Strict multilingual intent matching

For natural variations such as `άναψε το θερμοσίφωνα` and
`άναψε τον θερμοσίφωνα, σε παρακαλώ`, enable `intent_matching` in the JSON
file. Languages are data, not hard-coded behavior: add the action phrases,
articles, courtesy phrases, and entity aliases that Even's ASR may return.

The matcher requires the complete utterance to fit this grammar:

```text
[optional courtesy phrase] + action + [optional article] + entity
```

Courtesy phrases may also occur between the action and entity or at the end.
Punctuation, case, and accents are normalized. The matcher never searches for
action and entity words inside a longer sentence. For example:

- `Άναψε το θερμοσίφωνα, σε παρακαλώ` matches.
- `Could you turn on the water heater, please?` matches.
- `Πες μου γιατί πρέπει να ανάψω τον θερμοσίφωνα` does not match.
- `What happens if I turn on the water heater?` does not match.

Messages that do not fit the complete grammar continue through the selected
OpenClaw transport. This is deliberately stricter than fuzzy or AI
classification so a discussion about a device cannot accidentally control it. See
`config/offline_commands.example.json` for a bilingual example.

`config/intent_matching.homebuddy.example.json` contains a larger HomeBuddy
example covering lights, a water heater, TV controls, cooking scripts, and a
garage command. It can be merged into an existing command file without
replacing the existing exact `commands` object.

For `light` and `switch` `turn_on`/`turn_off` calls, a transient Home Assistant
server failure is retried once. Scripts are never retried. If Home Assistant
still fails, the proxy returns the configured `error_response` to the glasses
instead of a generic HTTP error page.

## Operations

Follow the logs:

```bash
docker compose logs --follow --timestamps telegram-proxy
```

Restart after an environment change:

```bash
docker compose up -d --force-recreate telegram-proxy
```

Rebuild after a code update:

```bash
git pull
docker compose build telegram-proxy
docker compose up -d --force-recreate telegram-proxy
```

In Telegram mode, back up the Telegram session volume before moving the
installation to another machine.

## Troubleshooting

### The container keeps restarting

Read the startup error:

```bash
docker compose ps -a
docker compose logs --tail 200 telegram-proxy
```

Common causes are a missing Gateway token in direct mode, a missing Telegram
target ID or unauthorized session in Telegram mode, an invalid JSON file, a
duplicate normalized Home Assistant command, or unreadable configuration
permissions.

### The glasses show “AI server error”

Check whether the request reached the proxy and which status it returned:

```bash
docker compose logs --since 5m --timestamps telegram-proxy
```

A `401` means the bearer token in the app does not match `.env`. A `503` means
the selected OpenClaw transport is unavailable; inspect the adjacent log entry
for a Gateway HTTP error or Telegram connection error. A `504` means OpenClaw
did not produce a final response before the configured timeout.

### A temporary Telegram status appears as the answer

The proxy filters the common OpenClaw status formats. If a new status format is
introduced, add it to `is_transient_status` in `app/telegram_bridge.py` and add
a regression test in `tests/test_telegram_bridge.py`.

### A Home Assistant phrase is not handled locally

The phrase did not match the allowlist after normalization. Look for the
`Offline Home Assistant command matched` log line. If it is absent, add the
spoken wording as another explicit command.

## Development

Create a virtual environment and run the tests:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The code intentionally keeps the Home Assistant router separate from both
OpenClaw transports. Changes to local command matching should not affect direct
Gateway requests or Telegram correlation.

## Security notes

- Run the service on a trusted network or behind a properly authenticated HTTPS
  reverse proxy.
- Do not expose port `18989` directly to the public internet.
- Keep `.env`, the Home Assistant token, and the Telegram session out of Git.
- Treat `OPENCLAW_GATEWAY_TOKEN` as full operator access. Keep the Gateway on a
  private Docker/LAN path and never expose that token to the Even app.
- Use a long random bearer token.
- The Home Assistant JSON is an explicit action allowlist. Review changes before
  restarting the service.

## License

MIT
