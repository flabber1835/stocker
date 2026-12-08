# December 8 PAPER renewal and current dashboard health

The 353-segment cold scrub finished in 308 seconds. Starting five minutes
after publication left 300 seconds before the previous runtime chain expired.
Calculate the next wake from both the original byte deadline and the cost of
reading the last proved WAL range twice. Budget 32 MiB/s across both passes
(the observed rate was about 37 MiB/s), plus 30 seconds for metadata, worker
startup and publication. Cap the ordinary delay at five minutes and floor
the size-based delay at 30 seconds. Near byte expiry the existing byte clock
may wake the reader sooner. Each attempt still proves the entire selected
range under the existing integrity and expiry rules. A sufficiently slow or
oversized scrub can still expire and must be reported.

For a current PAPER observation with a previously acknowledged baseline,
an outstanding review of historical events alone may coexist with green
current health. Keep all events, review status and the explicit acknowledgement
control. Active failures, warnings, missed opening windows, missing review
evidence and expired observations retain their current presentation rules.
