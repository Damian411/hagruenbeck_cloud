# HTTP polling on softliQ.SE21

## Field test, 17–18 December 2026

The Home Assistant diagnostic log covers 23:24:24 to 08:15:46 CET.
All 37 automatic polls completed successfully. Each poll sent two refresh
requests and read the update endpoint once. No automatic poll sent enter,
off or leave. The four manual control requests are excluded from these counts.

The reported remaining capacity changed from 727 to 505 L. The operator
reported that the LED ring stayed dark during automatic polling. The log
does not measure the LED state or prove that every sample was fresh.

## Limits

These observations apply to one installation. Other models require separate
testing. The log ends before the reported app interruption. It cannot
establish whether authentication, concurrent polling or another factor
affected live readings in the app.
