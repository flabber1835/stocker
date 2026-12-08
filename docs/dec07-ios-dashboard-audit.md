# December 7 iPhone dashboard follow-up

At 3:41–3:42 p.m. Pacific the installed iPhone app alternated between a current
amber page and dated last-known values. Reinstalling reproduced it. The server
logged successful snapshot requests and an evidence window that ended roughly
400 milliseconds after generation. A later sample of 21 private requests
returned current amber, with 8–29 seconds of original display lifetime and
56–265 milliseconds of request latency. The server log cannot identify a
particular phone response. Amber on a verified page represented history awaiting
review.

Keep a decoded marquee on screen while loading a replacement. Render the
retained image in a neutral palette during the transition. Only the latest
requested image may replace it. If no image has decoded, keep the named
fallback. The existing one-retry-per-resource budget applies to each candidate.
Keep status, freshness and review in the existing text and controls.

Give the header and its device-owned brand stable DOM identities. Browser
tracing showed the original image loading correctly while a snapshot replaced
its unkeyed header. The replacement stranded the marquee controller on the
detached element. The persistent header must match even when the full document
and the snapshot put different whitespace around it.

The snapshot clock can subtract the whole milliseconds spent inside the current
HTTP handler from the round trip. This interval lies inside the measured request
and leaves an upper bound on all unmeasured transport time. Keep the original
server evidence deadline. A snapshot that has already expired before emission
is explicitly retryable and carries no current presentation. Permit one fast
retry for a consumed evidence window, then return to the existing cadence.

Qualify these changes against the exact deployed predecessor. Test an expiry
with slower transport and a delayed marquee decode. Include a real registered
worker in the installed-mode browser test and retain the difference between
desktop WebKit and a physical iPhone on cellular. Keep the existing worker and
push script fingerprints during this scoped fix.

At the next report Safari showed a white screen from the normal URL. The
host returned the small launch shell at `/` and a current dashboard at
`/?document=1`. Serve the complete server-rendered dashboard on ordinary
browser navigation. If the evidence read fails, return the painted recovery
shell with a retry status. This removes the extra fetch and `document.write`
transition from the uninstalled browser path. The existing controlled Home
Screen launch can still use its pinned worker and fetch the same document.
