# Offload, schedules, and alerts

## Copy recordings to another disk

```text
camrec offload recordings/session-name D:\archive
camrec offload recordings/session-name D:\archive --delete-source
```

The first command keeps the source. The second removes source recording
folders only after every copied file matches its SHA-256 hash and the copied
recordings pass `camrec check`. The destination receives
`offload_manifest.sha256`. Keep that manifest with the copied session.
An active, incomplete, or unverified recording is refused.

## Daily recording schedule

The Python controller accepts local wall-clock times:

```python
cam.configure(
    codec="FFV1",
    schedule={"start_at": "19:00", "stop_at": "19:00:05", "repeat": "daily"},
)
```

Keep the controller process running for the schedule to fire. The result
records `stop_reason = "schedule"` and the schedule in its summary. Before
using a schedule unattended, test it on the recording computer, including
sleep and wake behavior.

## Error webhook

```python
ctl.configure_alerts(
    webhook="https://your-endpoint.example/recording-alerts",
    min_severity="ERROR",
)
```

camrec sends a JSON object with `event`, `severity`, and event details.
Delivery runs in a separate thread so a slow endpoint does not pause frame
acquisition. A webhook is an alert path, not a replacement for the local
recording log. Protect the endpoint and avoid putting credentials in the URL.
