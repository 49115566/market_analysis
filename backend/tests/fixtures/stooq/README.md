"""What the Stooq fixtures are, and where they came from.

``spx.csv`` is **authored, not a capture**. Every request to Stooq's download endpoint on the
day this milestone was built answered 200 with the 796-byte JavaScript challenge page, so the
CSV path could not be exercised against live data. The file is shaped to Stooq's documented
``Date,Open,High,Low,Close,Volume`` layout with ``^spx``-plausible levels, and it carries the
``N/A`` token Stooq writes for a missing field so the "a gap is skipped, never zero-filled"
rule has something real to skip. The header is capitalised as Stooq capitalises it; the
adapter lowercases the header before looking for its columns, because the real capitalisation
could not be confirmed.

``challenge.html`` **is** a verbatim capture: 796 bytes, taken from
``https://stooq.com/q/d/l/?s=^spx&i=d``. It contains a per-response nonce and a
proof-of-work preimage token. Neither is a credential — both are public values generated for
one unauthenticated page view — and the page is committed exactly as served so the adapter's
sniffing is tested against the real wall rather than a description of it.
"""
