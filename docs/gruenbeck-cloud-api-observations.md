# Grünbeck Cloud API — client-side observations

**Status:** unofficial interoperability notes, based on static inspection and previous integration field observations.  
**Analysis date:** 2026-12-17.  
**Integration baseline:** [`927df457bb47cf620e36d99ce0e2ba99bffecb17`](https://github.com/Damian411/hagruenbeck_cloud/commit/927df457bb47cf620e36d99ce0e2ba99bffecb17) (`main`, after PRs #68 and #69).

## Evidence and limits

The examined Android distribution identifies itself as Grünbeck myProduct 1.7.15 (build 539), package `com.gruenbeck.myproduct`. XAPK SHA-256:

```text
de273c0e7ded2d27845212d1e60e4ed1706988a3ca3e0eafac8ef45c86b88023
```

The XAPK was supplied by the maintainer from a third-party distribution. Its archive contents were readable; the publisher's signing identity has not been independently authenticated. The base APK contains an Angular/Capacitor application and 18 JavaScript source maps. The findings below can be reproduced locally using `assets/public/main-ZPT6FA6K.js.map`, especially its `sources` and `sourcesContent` arrays. Source paths and original line numbers are given as evidence references, not as redistributable app source. No app, APK, extracted proprietary source, secrets, device identifiers or live traffic are distributed with these notes. No live cloud requests or device operations were performed in the analysis.

The notes distinguish three evidence levels:

- **Client evidence:** observed application logic or display units in this particular build. It does not specify the server's implementation or guarantee behavior on every model.
- **Field observation:** reported measurements or behavior on a softliQ:SE21 (firmware 0004.0230).
- **Hypothesis:** an interpretation requiring practical validation. Do not assign units or meanings to unknown fields from naming alone.

No public complete Grünbeck Cloud API specification was established. No embedded OpenAPI/Swagger specification was identified in the inspected app package. This is not a vendor-supported contract.

## HTTP realtime session: SE device view

The dedicated SE detail component starts fast updates when initialized and dispatches a stop action when destroyed. The start action triggers two separate effects: a POST to enter (LED-on naming) and a POST to refresh. On a successful refresh response, the app begins an immediate HTTP `/update` read followed by a one-second interval. It merges the response into the device state. The stop action terminates the interval and separately triggers off and leave (excluding spaliQ in those stop effects).

All paths below are relative to the app's API base URL; the integration uses its existing `/api` prefix and API version query. The device identifier is the cloud device ID, not an arbitrary identifier.

| Method | Path | Observed client purpose |
| --- | --- | --- |
| POST | `/devices/{deviceId}/realtime/enter` | Enter/LED-on control |
| POST | `/devices/{deviceId}/realtime/refresh` | Initial refresh; returned changes initialize interval updates |
| GET | `/devices/{deviceId}/update` | Measurement read while the view is active |
| POST | `/devices/{deviceId}/realtime/off` | Separate off control, associated with LED-off naming |
| POST | `/devices/{deviceId}/realtime/leave` | Separate stop-fast-update control |

The app's HTTP POST calls pass a null body. The integration already has an authenticated off request introduced in #69 using an empty JSON object and accepting 200/202/204. Whether the distinction between no body and `{}` matters to the server is unverified. Retain the integration's existing request transport for the initial controlled change rather than vary both sequencing and body representation.

The app's start and stop effects are independent, so their exact network arrival or completion order cannot be inferred. Its one-second interval is not a recommended persistent polling interval. The device-to-cloud communication, caching behavior, freshness and server-side rate limits cannot be derived from this client code.

**Evidence locations** (paths relative to `src/app/device/`):

| Source | Lines |
| --- | --- |
| `device.service.ts` | 131–155, 183–221 |
| `device.effects.ts` | 194–228, 257–305, 890–929 |
| `device-details-softliq-se/device-details-softliq-se.component.ts` | 31–67 |

### LED ring and the integration

The app explicitly associates the enter request with a device LED-on effect and the off request with an LED-off effect. The two stop requests are not aliases. The maintainer reports that the SE21's LED ring remains continuously illuminated during use of the integration and that the persistent illumination is disruptive. This is a field observation, not an independently observed app or cloud response.

At the baseline, the integration's HTTP + Realtime session performs enter, refresh, a five-second wait, an optional second refresh (first four sessions after loading only), leave, another five-second wait and `/update`. Off is an opt-in one-shot probe executed after the normal read. This differs from the app in two relevant respects: the read occurs after leaving realtime and off is not regular cleanup.

Proposed bounded integration sequence (not the exact app wire sequence):

```text
enter -> refresh 1 -> wait 5 s -> refresh 2 -> wait 5 s
      -> update -> off -> leave
```

The two refreshes remain permanent by maintainer request; the app evidence does not require two refreshes or either delay. Retain existing polling intervals and timeouts. Keep update within the active session, and attempt off followed by leave even when a request fails or the task is cancelled. Do not retry immediately or add the app's one-second polling loop. A failed off must not prevent leave; cleanup errors must not overwrite a successful measurement sample. The initial proposed change is confined to the HTTP + Realtime mode, which is available across supported device series; compatibility outside SE is unverified. HTTP + WebSocket, including its fallback, is intentionally unchanged.

**Hypothesis:** the revised order may improve measurement freshness and allow the ring to turn off after each session. The off endpoint's client-side naming is strong evidence for the intended LED behavior, but the physical effect and whether the app can coexist with these requests must be confirmed on the actual device. A successful response status alone proves neither effect. See [#51](https://github.com/Damian411/hagruenbeck_cloud/issues/51), [#53](https://github.com/Damian411/hagruenbeck_cloud/issues/53) and [PR #69](https://github.com/Damian411/hagruenbeck_cloud/pull/69).

### Follow-up: short-session experiment (Test B, 2026-12-17)

The maintainer reports that with the integration disabled, the official app turns the ring off on leaving the SE21 view after about one second, but the ring remains on after viewing for roughly two to three seconds or longer. The behavior was investigated in 23 additional trials; a device power cycle cleared the ring. This is a field observation, not proof of a server or firmware mechanism.

Five integration sessions in the supplied debug log (10:47–11:48 CET) took 10.546–11.052 seconds. All 30 enter/refresh/update/off/leave requests returned HTTP 200; all five off responses were empty objects. The first refresh was empty in all five sessions, and the second returned additional measurements twice. This confirms HTTP completion, not physical LED shutdown or sample freshness.

Test B keeps the two refreshes and the update-before-off-before-leave sequence, but sets both intentional waits to zero. All four realtime POST operations use no request body (not a serialized JSON null or an empty JSON object), matching the app calls in `device.service.ts`. The shared enter/refresh/leave methods apply this body normalization in both modes; WebSocket timing remains unchanged. This test changes both timing and body representation, so a positive result cannot isolate which change caused it. Check the ring between scheduled polls, measurement freshness, extra refresh fields and parallel app use. Do not shorten the regular polling interval or add retries for this experiment.

### Follow-up: delayed off experiment

The maintainer reports that the LED remains on with Test B. The next test waits 3 seconds after the first refresh and 2 seconds after the second, retains the update/off/leave order and sends two additional bodyless off requests at +15 and +55 seconds relative to successful leave completion. The hypothesis is that previous device work may prevent immediate processing of off; the app code and HTTP success do not establish this mechanism. Delayed requests run independently of measurement publication, after a completed first refresh/read path and successful leave, and pending timers are cancelled on new integration sessions or unload. Already-running off requests are awaited before new sessions or disconnect. Keep the existing polling interval, monitor app coexistence and distinguish the immediate and delayed off requests in debug logs. No LED-free enter parameter was identified in the inspected app.

## SignalR transport

The app uses `@ssv/signalr-client`. The standard hub is `/realtime`; the softliQ:LB hub is `/softliqLB/realtime`. The app supplies an access token through a token factory and configures the hub not to send credentials through cookies. It registers incoming `SendMessageToDevice` and `SendOneTimeMessageToDevice` handlers. The incoming `id` is matched to the device's serial number; the regular handler coalesces updates with a one-second timer, while the one-time handler applies incoming changes directly.

The connection manager checks connection state approximately once per second and retains eligible unsubscribed subscribers for a 60-second window when the app is not paused. This is a client-side connection policy, not evidence for a server-side cooldown or limit on realtime requests. No additional explicit device registration was found in the inspected hub setup.

The general device view subscribes to the SignalR service, but the dedicated SE view uses the interval-based HTTP path described above. **Do not conclude that SE is globally forbidden from using SignalR:** the inspected `shouldNotUseSignalR` helper explicitly excludes spaliQ, not SE. There is direct evidence for the SE view's HTTP measurement path, not proof that the backend can never send SE SignalR messages. On the maintainer's SE21, SignalR negotiation, handshake and ping handling have succeeded without receiving `Current` or `CurrSlow` measurements. That observation remains separate from the static findings.

Evidence:

- `src/app/signalr/signalr.module.ts`: 11–30 (hub configuration).
- `src/app/device/device-server-messages/device-server-messages.service.ts`: 35–109, 110–179, 219–248 (subscription, handlers and connection management).
- `src/app/device/device-details/device-details.component.ts`: 43–58 (generic view subscription).
- `src/app/device/device.model.ts`: 417–419 (exclusion helper).
- [Microsoft SignalR hub protocol](https://github.com/dotnet/aspnetcore/blob/main/src/SignalR/docs/specs/HubProtocol.md) and [transport protocol](https://github.com/dotnet/aspnetcore/blob/main/src/SignalR/docs/specs/TransportProtocols.md) describe the generic protocol, not Grünbeck-specific data delivery.

## Salt supply (`msaltrange`, `estatus`)

The SE home view implements this ordered display logic:

| Priority | Observed condition | App display |
| --- | --- | --- |
| 1 | `msaltrange` strictly false OR `estatus` equals 26 | Low / yellow |
| 2 | `estatus` equals 5 or 6 | Empty / red |
| 3 | Otherwise | Normal / green |

Priority 1 is evaluated before priority 2. A Boolean `false` is not numeric zero. The generic actual-values view uses the numeric salt range as a duration in days and displays a sufficient-range message above 98. Thus the same field can have different semantics/types in different models. A missing input must not be interpreted by the integration as a known normal salt level, even though the app display has a green default branch.

At the integration baseline, the numeric decoder excludes booleans, a separate diagnostic binary sensor exposes the raw salt flag, and the low-salt sensor uses unresolved warning/error records. The app logic gives a grounded basis for a future model-aware change. Before changing the warning sensor, establish treatment of missing values and conflicts with existing unresolved alarm records, verify model eligibility and test the priority/strict typing. No salt sensor changes are included in the initial session patch.

Evidence: `src/app/device/device-details-softliq-se/home/home.component.ts` 211–233; `src/app/device/device-details/actual-values/actual-values.component.ts` 202–208. Integration: `coordinator.py`, `helpers.py`, `binary_sensor.py`. Related: [#55](https://github.com/Damian411/hagruenbeck_cloud/issues/55).

## Regeneration status and triggers

The shared SE/ME home component treats `mregstatus != 0` (strict comparison to numeric zero in TypeScript) as regeneration active. It tests `iregtrig` values converted to strings `1` and `9` for the boost-mode indication. The boost activation button is explicitly in the ME-only template branch, although the boost state is also used in the shared display. This is not a complete SE21 trigger-code enumeration. Code `0` and other codes remain unresolved by this specific inspection. The template's display behavior does not prove that the backend trigger causes a particular regeneration or that codes have identical semantics across series. No regeneration calls, trigger actions or entity label changes were made.

Evidence: `src/app/device/device-details-softliq-se/home/home.component.ts` 235–237, 271–289; its template 72–91, 122–150. Related: [#50](https://github.com/Damian411/hagruenbeck_cloud/issues/50).

## Measurement field reference

These mappings describe client display and conversion behavior, not an exhaustive server schema or a claim that every SE model supplies every field.

| Field | Client interpretation | Display/raw unit |
| --- | --- | --- |
| `mflow1` | Current flow for SE; ME adds `mflow2` | L/min; service view converts to m³/h |
| `mrescapa1` | Remaining soft-water capacity | L |
| `mresidcap1` | Remaining capacity percentage | % |
| `mcountreg` | Regeneration count | count |
| `mcountwater1` | Cumulative softened water, labeled quantity at 0 °dH | m³ |
| `mcountwatertank` | Make-up water quantity | L |
| `msaltusage` | Cumulative salt consumption (commissioning readings) | kg |
| `mlime` | Cumulative removed lime | kg |
| `mcapacity` | Capacity number | m³ × °dH |
| `mflowmax` | Maximum flow (service view shown for device type 124) | m³/h |
| `mtemp` | Water temperature (where enabled) | °C |
| `mmaint` | Maintenance countdown | days |
| `prawhard` | Raw water hardness before display unit conversion | °dH |
| `psetsoft` | Set soft water hardness before display unit conversion | °dH |

Evidence within `src/app/device/device-details-softliq-se/` (template entries are identified in the source map by their `angular:jit:template:` prefix):

- `home/home.component.html`: 92–116, 153–158; `home/home.component.ts`: 182–186 (hardness conversion).
- `info/info.component.html`: 1–8, 45–72.
- `service/device/device-readings/device-readings.component.html`: 1–37.
- `service/device/device-operation-info/device-operation-info.component.html`: 1–36.
- `service/inspection/inspection.component.html`: line 26.

## SE consumption history

The app calls `GET /devices/{deviceId}/measurements/history-values` and groups the returned data into `days`, `months` and `years`. It separates rows by `type` and uses these chart units:

| History type | Display meaning | Unit |
| --- | --- | --- |
| `waterUsage` | Water consumption | L |
| `limeRetained` | Retained/removed lime | g |
| `saltUsage` | Salt consumption | g |

The history endpoint and fields are client evidence; the app does not directly reference `hwaterusage0`, `hlime0` or `hsaltusage0` in the inspected non-dependency source-map contents. Any server-side mapping from refresh raw fields to the history response is a hypothesis.

Previous SE21 field observations in [#55](https://github.com/Damian411/hagruenbeck_cloud/issues/55) support `hwaterusage0` as daily water through the exchanger before blending (L) and `hlime0` as daily removed lime (g). With raw hardness 20 °dH and set hardness 7 °dH, the expected ideal exchanger fraction is (20 − 7) / 20 = 0.65. The previously observed 59 L total and 38 L raw-field increase are consistent with this. `mcountwater1`'s 0 °dH label provides additional supporting context, not a direct field mapping. `hsaltusage0` remains raw and unitless pending a controlled comparison with the history data. Likewise, the exact reset time and other unknown fields remain unresolved. Do not infer values or silently change existing sensor semantics.

Evidence: `src/app/device/device.service.ts` 418–427; `src/app/device/device-details-softliq-se/info/info.component.ts` 68–99; its template 11–44.

## Validation and follow-up

1. Review the session patch separately from these observational notes. Use isolated regression tests for ordering, permanent two-refresh behavior, failures, cancellation, timeout, sample precedence and WebSocket non-regression.
2. In a real-device test, check the ring before a scheduled poll, during enter/refresh, immediately after off/leave, and between polls. Record the physical LED state independently of the HTTP result. Do not issue unnecessary manual refreshes or restarts.
3. Compare timestamps, status, sanitized responses and measurement freshness over at least 24 hours at the existing 15-minute interval. Include ordinary simultaneous use of the official app; stop testing if its synchronization becomes unreliable. Do not copy the app's one-second interval into continuous background polling.
4. Review the salt logic and trigger semantics in separate diffs only after approval. Compare histories with corresponding refresh fields on the same day. Preserve missing data as unknown and retain current sensor identities and units until supported by evidence.
5. Authentication details, certificate pinning, full device eligibility, exact server status behavior, physical LED effect, server-side timeouts and rate limits remain unverified. A passive packet capture can provide timing and host evidence; decrypted app traffic would be needed to confirm wire order and payloads.

Further references: [vendored upstream API](https://github.com/p0l0/pygruenbeck_cloud), [ioBroker implementation](https://github.com/TA2k/ioBroker.gruenbeck), [upstream SE discussion](https://github.com/p0l0/hagruenbeck_cloud/issues/117#issuecomment-3650642473), [upstream bounded realtime proposal](https://github.com/p0l0/hagruenbeck_cloud/pull/287).
