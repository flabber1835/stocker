# Daily market evidence during a trading interruption

RC1 needs to remember each observed market day even when a simulated opening,
a review or the previous day's calculation is unresolved. A separate optional
capture job runs on the [evening schedule](rebuild-trading-day.md#scheduled-rc1-retries-and-alerts)
without invoking the simulator or an order command. It can run with the normal
evening job. Each job must retry a busy inventory writer within the existing
five-minute retry limits. Missing reviews cannot stop this capture.

1. Use the offline planning database and existing read-only provider bindings.
   Require the dated Alpaca directory and completed OpenFIGI decisions under
   the current classification policy, including exclusions and unresolved
   results. Reuse a completed directory. A fresh directory still requires
   the Alpaca account identity check and same-day observations in New York.
2. After close and the SIP delay, capture the usual raw and split price
   batches for the eligible tickers and BIL, the two SPY closes and the
   complete corporate-action window. Preserve actual price gaps. Use the
   existing immutable, scoped files and writer locks. Retry only missing
   batches. A prepared rehearsal already pins its inputs and requires those
   original files. Before resuming a simulated opening, both ordinary
   retries and offline recovery compare every prepared and simulator
   quote, including BIL, to the raw opening price in the original files.
   This check also applies before the daily receipt exists. Ordinary retries
   retain the original leader confirmations. Offline recovery still requires
   review of unpublished terminal marks or exchange confirmations.
3. Verify the stored files and bind them to the full catalog. Atomically
   publish a private, unencrypted `captures/daily/YYYY-MM-DD.json` receipt
   only after successful verification. Include the version, session,
   UTC completion time, a SHA-256 of the policy and all listing identities,
   decisions and observation intervals, and the existing input digest.
   Sample the clock after rereading and verifying the stored files. If the
   New York date has changed, leave the receipt unpublished. The timestamp
   cannot attest to the acquisition time of every earlier batch.
4. Repeat attempts with a receipt must verify the original inputs and
   catalog offline. Never replace a conflicted receipt. Local verification
   requires no directory creation, lock files or provider access. A missing
   or mismatched input requires investigation. Report a safe fixed reason
   and a failing exit after permanent failures or exhausted attempts.

A receipt proves the selected inputs were captured. It says nothing about
market days for which there is no receipt, the completeness of a later
review, an opening outcome or the authority to trade. A network failure,
invalid binding or an outage during collection can still leave a gap.
Keep collecting subsequent dates. Replay requires the original ordered
checks and an independent review wherever the ordinary day requires one.
