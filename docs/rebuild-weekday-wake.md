# Stage a disabled weekday wake task for the simulation window

# Qualifying weekday wake on the Dell

The existing startup task keeps the simulation guest open. An additional
disabled Windows task requests a weekday wake at 16:10 UTC and holds off
automatic idle sleep until 22:15 UTC. This covers 12:30 through 17:05
New York time on both sides of daylight saving. The start is fixed in
UTC so changing the Windows display zone does not shift it. A delayed
launch uses only the time still left. Weekends and late launches skip
the hold. Holidays share the weekday power window. Linux owns the
exchange calendar and checks for missed sessions.

Build the optional definition with `New-RC1WakeTask.ps1` alongside
`Hold-RC1Window.ps1` in the private, stable Windows deployment directory.
Inspect the disabled definition in memory. The task uses the same owner,
limited privilege and password-free logon as the startup task. The hold
requests only system availability on AC power. It does not request a
lit display, adjust a power plan, run WSL, read settings or start jobs.
Task termination also ends the request. Neither script registers a task.

Registration, activation and physical testing require a separate operator
decision. Before relying on unattended runs, verify enabled AC wake timers,
hardware support, owner logon and an actual sleep and wake cycle on the
plugged-in host. Observe the earlier inventory, close, rolling page,
17:05 check and release of the hold. Qualify a missed close separately
by checking the persistent failure marker on the next startup. A power
outage, forced sleep, disabled timer or unavailable guest can still
prevent a run. A successful task definition test cannot prove wake-up.
