# Disarmed Roth restart and package qualification

Extend the [checkpoint drill](aegis-roth-checkpoint.md) and
[5.19 packaging rules](aegis-roth-epoch-package.md) with offline checks.
Use only disposable databases, a synthetic peer and in-memory witnesses.
Keep every installed package and all task definitions unchanged.

## Lost reply before the next checkpoint

A worker can die after committing possible delivery and before the
independent witness advances. Keep the previous checkpoint intact. Show
that a fresh restore at that still-current pin can report an earlier
ready order while remaining fenced against sending. Compare the original
journal after reconnecting to the same database with that restore.
Require an exact match to the witness before accepting reentry. A
disagreement must stop before requesting new observations. Look up the
uncertain order only by its original identity, preserve its incident and
verify that a successor checkpoint cannot erase the attempt. This covers
a worker interruption with the primary journal intact. Losing both the
primary and evidence of possible delivery requires separate review.

## Isolated module qualification

Specify the complete set of Roth Python modules for an offline rehearsal
independently of the installed 5.19 payload. Test import and lazy dependencies
from a temporary tree with the checkout's Roth package excluded. Use the
reviewed batch runtime for shared support. A changed dependency requires
explicit review of the list. Never search for missing modules in the
installed package or copy a reader, launcher or credentials into the set.
Keep the live transport disabled. In the isolated interpreter require
the synthetic formation to pass with clear funds and hold on a pending
transfer. Verify the historical 5.19 list no
longer suffices for the newer sources without altering the original release.
This is a build check only. It cannot qualify an installed writer, a complete
host runtime or an account backup.

## Two shadow lots for one listing

Use the existing PAPER ownership calculation as a separate reference
for which lot survives. Start with a synthetic projection containing
two lots on one listing. Exit only the smaller lot, require one net
fractional sale, account for the cent-rounded receipt and retain the
remainder through a subsequent idle session. Reject quantity drift of
one nanoshare. Check that a conflicting issuer or missing inventory
cannot produce a plan. The Roth order plan works at listing level,
so equal aggregate quantities cannot authenticate a slot number. The
sealed upstream projection still has to prove that identity. This
fixture assumes the conversion already happened and settlement completed
overnight. It supplies no real account evidence or change to sizing.
