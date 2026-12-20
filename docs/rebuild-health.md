# Read-only RC1 host checks

The first component reads user unit properties. The combined probe below
also checks the journals and returns the report for Windows.

Run the Linux probe as the dedicated Ubuntu rebuild user. It reports the
intended operating state, so uninstalled, stopped or disabled required
units show up before activation. It never installs, starts, restarts or
enables anything. It cannot grant trading authority.

```sh
/usr/bin/env -i PATH=/usr/bin:/bin "$release/.venv/bin/python" -IB \
  "$release/rebuild/deploy/health_probe.py" "$revision" "$state"
```

Require one JSON array on stdout. Every entry has a fixed `name`, a boolean
`ok` and a short `detail`. Require all eight names in the order below.
Zero exit means a report was produced. A false check, a missing or invalid
report, a timeout or a nonzero exit needs attention. Give the outer caller
30 seconds. Linux caps the probe at 15 seconds with shorter command and
database timeouts. No system logs, raw exceptions, settings, journal
contents or account identifiers leave the probe.

| Name | Required observation |
| --- | --- |
| manager | The Ubuntu systemd user manager answers a status query. |
| database | The rebuild database service is enabled and running. |
| timers | Inventory, shadow, capture, replay, backup, backup-check, repair and watch are enabled, active and scheduled. |
| services | The corresponding services and local alert unit are loaded without failed results. |
| close | The shadow journal for this installation has the required exchange close by 17:10 New York. |
| backup | The independent scheduled backup completion marker matches the due date, release, account and retained receipt by 19:25 New York. |
| opening | Opening is disabled unless the operator explicitly requests the checks for active operation. |
| issuers | The private state is readable and has no outstanding issuer maintenance warning. |

Inspect only the presence of the same issuer warning used by the local
dashboard. Failed inspection also needs attention. A clear warning
does not certify any individual issuer or authorize an admission.

Repair and backup-check each translate an explicit no-work result into
a [systemd condition skip](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#%24SERVICE_RESULT).
Accept `exec-condition` only on those loaded services when inactive and
dead with no reload pending. Continue to check their timers, dated close
and backup evidence separately. A skipped check cannot certify a backup.

Ask systemctl for UTC timestamps with the C locale and set its timezone
to UTC as well. Older versions can ignore the timestamp option on timer
properties. Require a future UTC calendar time with a matching weekday,
independent of the Python process locale. During a running timer job,
check that its own service is active or starting. Missing, unrecognized
or expired times never count as a scheduled next run.

Before the publication deadline accept the preceding close, or today's
close once the market data delay has elapsed. On holidays and weekends
use the last exchange close. From the scheduled start of backup until
its deadline, report a pending backup separately. A completion marker
is a scheduling hint only. The probe never restores or recertifies data.
Check the latest publication, matching panel digest and closing mark under
a read-only transaction. Bound the monitored manifest to 32 MiB and the
dated receipt to 1 KiB. Larger files require independent inspection.
Expect a warning until the backup-check timer is installed and a
scheduled backup has written its first completion marker.

Only after separate authorization and activation, append `--opening` to
expect the opening and opening-watch timers and services. Check their
existing pinned policy and the latest due local opening. The separate
opening watcher checks the full policy window. In the same read-only
snapshot require no outstanding dispute through each due day and a
verification timestamp between that session's open and the probe time.
Treat a missing opening
or a required supervised restart as an alert. In ordinary disabled mode
check for unintended opening activation without reading the PAPER journal
or policy. Neither mode reads provider credentials or contacts a broker.
