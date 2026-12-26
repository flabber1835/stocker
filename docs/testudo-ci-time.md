# Testudo offline test runtime

The coverage job reached 83% before its 50-minute limit on a slow
runner. Keep the independent planning run and the full deployment
evidence check on the merge commit. Allow 75 minutes for planning and
120 minutes for coverage, including installation and reporting. These
are CI job limits only. Keep the existing application deadlines.

Run coverage with two processes on one runner. Each uses normal pytest
discovery, a private temporary root and its own coverage file. Assign
whole modules by alternating sorted file paths. Cap numerical library
threads per worker. The database fixtures already create distinct
databases or use isolated local sockets. Keep the uninstrumented run
serial to retain a check for interactions across modules.

Both workers must exit successfully, agree on the complete collected
test IDs and between them finish each ID exactly once. Reject absent,
empty or invalid branch data. Combine the actual measured branches
before calculating totals. Keep the original source directories, pins,
tests, check names, restore requirements and reporting. Print the slowest
individual operations in each run to help diagnose future slowdowns.
An expired limit, an interrupted worker or a missing result fails CI.
