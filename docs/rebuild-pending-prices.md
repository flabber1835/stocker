# Rechecking pending dividend prices

Before preparing an opening with a [pending cash group](rebuild-auto-pending.md),
reproduce the price decision offline. Record only the raw and
dividend-adjusted SIP open, high, low, close and volume for the preceding
exchange session and the ex-date. Keep the original decimal precision,
including trailing zeros used to infer price bounds. Key each pair by
permanent security ID. Bind the ticker, dates and both observations to the
notice digest. Require exactly one pair per pending notice. Ordinary and
release-only review files keep their existing shape.

Require the automatic review time to fall on the session date after the SIP
delay. This also applies to a release-only review and its current receipt.
For new notices check the current receipt and the preceding session's verified
inputs, including the published input pin when available. Both captures
must exist by the end of the recorded review second. Require the same eligible
depositary listing and classification in both dated inventories. Compare
the scoped action rows on both days, including prior announcements, then
rebuild each complete notice from the original cash rows and price pair.
Reapply the split basis, raw open and close, volume, scale, aggregate gross
and subset checks. A disputed price must reproduce the disputed result.
Changing the confirmation flag, dates, sources or price evidence must
block staging if a review checksum alone is recomputed. Compare the
complete notice digests to retain differences in source precision.

The two separately requested dividend-adjusted bars are stored only
with the original daily review until the rehearsal pins it. The sealed
raw inputs anchor the opening, close and volume. An actor able to
replace the adjusted bars together with the corresponding notice and
review hashes before that pin could change the price decision without
detection. A price match grants no authority to approve a final amount.
The separate [depositary approval](rebuild-dividend-approvals.md) and
the complete payment checks remain mandatory.

Do not contact the provider during recovery. An interrupted opening must
still pass the checks against the sealed inputs. For a completed opening,
compare the entire review against the tagged rehearsal pin. This preserves
the original observations across a host move and avoids requiring an
additional day beyond the retained receipt window. The review and its
hashes detect discrepancies. They cannot authenticate a replacement of
every local source and approval by someone with write access.
