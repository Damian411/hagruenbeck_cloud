# Realtime lifecycle (issue #97)

## Ownership and callers

- The coordinator selects one communication mode per entry. The HTTP realtime
  session controls the refresh/update sequence; the WebSocket session controls
  the bounded sample, reader task, reconnect policy and leave/fallback behavior.
- The API client owns the WebSocket and its dedicated HTTP session. The polling
  reader consumes text messages through the API and uses its SignalR record
  decoder and ping method. Closing the transport does not send a leave command;
  the WebSocket session already controls when leave is required.
- The upstream callback-style listener has no production callers in this
  repository. It remains a thin compatibility adapter over the shared
  transport and decoder for the existing API diagnostic contract.
- The manual diagnostic buttons invoke single authenticated HTTP commands.
  They do not acquire the automatic handshake gate, start a reader, chain
  commands or trigger another poll. The handshake callback is scoped to the
  connection attempt rather than installed on the API client's enter method.

## Polling behavior

HTTP + Realtime uses one refresh and schedules one update ten seconds
after its response. An empty response allows refresh 2 after five seconds;
an empty second response allows refresh 3 after three more seconds if the
update deadline permits. Retry requests are bounded by the remaining
update budget. One leave follows the update after one second. A recoverable
refresh error still permits an update; a recoverable leave error does not
invalidate the measurements. The HTTP polling interval is measured between
poll starts, including request and wait durations. Home Assistant retains
its usual scheduling granularity, manual refresh and retry behavior. If a
poll exceeds its interval, missed slots are skipped instead of overlapping
requests.
HTTP + WebSocket retains the 10-second sampling deadline, 5-second second
refresh threshold, 55-minute connection age limit, one ping attempt per
active session, idle reader, leave and existing HTTP fallback. Measurement
decoding, precedence, sample timestamps, series routing and polling intervals
are unchanged. Only the HTTP + Realtime mode adds conditional refresh
requests and one leave.

The official app is outside the integration's control. Manual endpoint
experiments remain independent and may affect the same cloud-side state
as automatic sampling. Do not infer cross-client synchronization or
measurement freshness from successful commands.

## Validation before release

- Compare representative samples in both modes with existing request order,
  intervals, fallback and data freshness behavior, including the ongoing
  raw-field investigation in #55.
- Check normal reconnects, unload/reload and shutdown, and compare ordinary
  simultaneous use of the official app and integration without inducing extra
  cloud sessions or device commands for testing.
- Verify manual diagnostic actions still send only the selected command.
- Confirm sanitized logs and diagnostic exports contain no authentication
  material or personal identifiers.
- Record CI results and representative real-device observations in #97 and
  #88 before release. Mocked tests do not establish device compatibility.
