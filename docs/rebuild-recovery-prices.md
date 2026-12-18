# Opening prices for supervised PAPER recovery

A private preview can contain operator-supplied marks. At both supervised
approval and the opening command, independently read the completed first
minute of the designated XNYS session before checking historical account
evidence. Before reading prices, require both the host and PAPER broker
clocks to be past the first minute and inside the opening window. The
broker must report an open market and the expected XNYS close. Keep the
ordinary opening check's maximum clock difference of two minutes.

Use the existing raw SIP reader and the complete asset set,
including BIL and any obsolete holdings. Compare every opening price as
an exact decimal with the reviewed quote. A missing, late, incomplete or
changed observation blocks the command. Never substitute a later minute,
reuse a previous read or change the reviewed sizes.

Apply this check to every `recover_from` proposal, including a quiet
target or a full exit. For `reduce_only`, apply it to a move from 100% to
55%, using the verified prior exposure in the proposal's account basis.
Even a proposed sale of every share needs verification on that transition.
Incorrect prices could have driven the retained quantities to zero.
Ordinary full exits at unchanged exposure and a move to zero need no
price read. Ordinary openings keep their existing checks.

The check runs only on the supervised approval and opening paths with a
PAPER client. Reading a saved approval, auditing historical evidence and
looking up an UNKNOWN order require no new market data.
