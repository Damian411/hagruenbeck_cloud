# Local API migration: regression and validation (issue #57)

## Scope

PR #58 copied `pygruenbeck_cloud` 1.3.3 into the private `api/` package. PR #59 switched integration and test imports to that copy and removed the externally installed package. The third migration step extends the regression suite without changing the vendored source, integration behavior, dependency pins, communication schedule, or release workflow. The integration still depends on the cloud service.

The baseline for this test-only change is main commit `c9a6ac42b4f3830f2db9e0e70c9a3155e4ad3557`. Its [functional CI run](https://github.com/Damian411/hagruenbeck_cloud/actions/runs/49630840859) completed with 481 passing tests and one warning, and confirmed the absence of the former external package. Reported line-and-branch coverage was 72% overall, 45% for the vendored API client, and 96% for the vendored models. Reassess coverage after running the extended suite; no coverage increase is assumed before measurement.

## Automated tests added in step 3

| Test module | Scope |
| --- | --- |
| `test_vendored_api_auth_transport.py` | PKCE verifier/challenge, rejected login and invalid settings, token reuse and renewal, missing token and invalid refresh response, supported and invalid HTTP payloads, response status handling, cookies, connection exceptions, cancellation, and session ownership. |
| `test_vendored_api_devices.py` | Current discovery filter, missing selection and wrong device IDs, parameter write aliases and type conversion, unchanged and rejected writes, history dates/zero/missing days, invalid response types, regeneration request construction, cached diagnostic redaction. |
| `test_vendored_api_signalr.py` | Two-stage negotiation, handshake and realtime command sequence, connection failure mapping, empty and populated refresh payloads, model decoding and wrong serial numbers, invalid frames, transport errors, cancellation and explicit connected-session cleanup. |

Run `make test` using the pinned Python 3.14 environment in `requirements/pytest.txt` without `pygruenbeck_cloud` installed. Existing socket guards and the CI Linux network namespace remain enabled. The tests use fake credentials, in-memory responses, and mocks at the HTTP or WebSocket boundary. No cloud requests, real parameter changes, regeneration commands, or captured authentication fixtures are required. The initial SD/SE decoding tests and integration-level polling, diagnostics, lifecycle, and entity tests remain in the suite.

## Initial real-device observation

The maintainer's SE21 debug log on 2026-12-15 covered 21:09:54–21:46:34 CET. The system snapshot reported integration 1.2.0, Home Assistant 2026.12.2, Python 3.14.10 and `library_source: vendored` / `library_version: 1.3.3`. All 31 recorded device HTTP responses had status 200. Four coordinator polls completed: two HTTP + Realtime polls and two HTTP fallbacks in HTTP + WebSocket mode, at a configured 15-minute interval. All six logged realtime leave responses returned 200. A mode change, device/parameter reads, and water/salt history reads were observed. This is a limited observation, not a compatibility guarantee.

No successful WebSocket device-data reception was established in this short log. The HTTP fallback was used, consistent with the previously observed behavior. The simulated SignalR frames in these tests do not establish that the real cloud delivers fresh data. Empty or populated refresh responses alone do not prove freshness. No raw device log, credentials, or consumption records are included here.

## Remaining validation before closing issue #57

The integration's authentication diagnostics use fixed operation labels at DEBUG level: `cloud login`, `login token exchange`, `access token refresh`, `websocket token request`, and `websocket connection negotiation`. Each invocation emits `started` and a terminal `succeeded`, `failed`, or `cancelled` status. False returns and exceptions are distinguished using `reason` or the exception class name; exception messages, tokens, credentials, cookies, URLs, response bodies, and connection IDs are not logged. HTTP status errors retain the existing sanitized HTTP error diagnostics. A timeout may cancel an inner authentication operation before the outer timeout handler reports a timeout. Login and token-refresh success refer to the library returning successfully; the login token exchange marker alone only establishes completion of that exchange, not successful installation of a valid token. Ordinary reuse of a cached token does not produce an authentication-attempt marker. The same wrapper is used for runtime clients and configuration/reauthentication clients. No authentication behavior, cloud request count, token lifetime, polling interval, WebSocket timeout, or retry policy is changed. A missing marker in an older debug log cannot establish whether renewal occurred.

- [ ] Extended normal operation, including a date rollover and automatic token renewal.
- [ ] Official app coexistence at the existing 15-minute interval.
- [ ] Real WebSocket device-data reception where available; distinguish from handshake, ping, and HTTP fallback.
- [ ] Confirm existing registry identities, settings, histories, statistics and services after upgrade/reload. Validate parameter changes or regeneration only when safe and normally needed; automated tests do not actuate hardware.
- [ ] Review the real diagnostics export for sensitive identifiers before sharing.
- [ ] Validate other device series and Home Assistant versions as available; the tests are not a hardware compatibility matrix.
- [ ] Verify a packaged release includes the local API source, typing marker and original MIT notice. The unchanged release workflow recursively archives the integration directory; a real release artifact has not been validated by these tests.
- [ ] Review the extended CI results and measured coverage. Do not close this issue on the basis of mocked tests alone.

Known behavior remains unchanged in this step. The current discovery filter (#46), missing-token handling after unsuccessful login (#47), lifecycle cleanup during failed setup (#48), and raw refresh-field investigation (#55) are separate issues. The tests for successful explicit cleanup do not claim that every partial connection failure is leak-free. Do not deliberately induce cloud rate limits, additional realtime sessions, or device writes to investigate these gaps. Future API refactoring and removal of the temporary source-specific lint exclusions are separate maintenance work.
