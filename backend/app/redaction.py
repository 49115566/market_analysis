"""The belt for log lines this codebase does not write: one redaction over every log record.

Plan §2.1 proves ``httpx`` emits its access line at ``INFO`` with the full URL — query string and
API key included — and plan §6 asks for prevention *and* a belt (V3, V7). The prevention is one
line in :func:`app.main.create_app`, which puts the ``httpx`` logger at ``WARNING``. This module is
the belt, and it exists because the two obvious ways to install it do not cover the case the plan
says the belt is for:

* a filter attached to the **root logger** never sees a record emitted on a child logger, because
  ``logging.Logger.handle`` only consults the filters of the logger the call was made on — and the
  record that matters is emitted by ``httpx``'s own logger;
* a filter attached to the root **handlers** misses any handler added after it was installed, which
  is exactly what ``pytest``'s ``caplog`` does and what ``uvicorn`` does when it configures logging
  after this module has been imported.

So the mechanism is one level lower. :func:`install` wraps
:func:`logging.setLogRecordFactory`, and every record passes through that factory *before* any
logger, handler or formatter sees it. :func:`_scrub` then rewrites the registered secret values out
of ``msg``, ``args``, ``exc_text`` and ``stack_info``. The factory is process-global, which is the
cost; it is also the only hook that covers a logger and a handler this codebase does not own.

:func:`_attach_filters` installs the same scrub as a :class:`logging.Filter` on the root logger, on
every root handler and on the ``httpx`` logger. That is the cheap second layer the plan's wording
describes, and it is kept because a filter also masks a record that some code constructs by hand
and hands straight to ``Handler.handle`` — but the factory is what makes the guarantee hold.

Three properties are deliberate:

1. **A record with no registered secret is untouched.** :data:`_secrets` is empty until a key is
   read or stored, and :func:`_scrub` returns on the first truth test, so an ordinary run pays one
   ``if`` per record.
2. **Only values of at least :data:`MIN_SECRET_LENGTH` characters are registered.** A one- or
   two-character "secret" occurs by accident inside ordinary words, so redacting it would corrupt
   every log line instead of protecting one. A real provider key is far longer, and
   :func:`app.keystore.validate_key` refuses the shapes that are not keys at all.
3. **The mask is a fixed bullet string and the redacted value is never recoverable.** A record is
   rewritten in place, so a second handler on the same record sees the masked form rather than the
   original.

Nothing here knows what a provider key is: :mod:`app.keystore` is the only caller that registers
one, and it registers on the two paths that can put a key into a URL — storing it and reading it for
a fetch.
"""

from __future__ import annotations

import logging
import threading
import traceback
from collections.abc import Callable, Mapping
from typing import Any

__all__ = [
    "MIN_SECRET_LENGTH",
    "REDACTED",
    "clear_secrets",
    "install",
    "redact",
    "register_secret",
    "registered_secrets",
    "unregister_secret",
]

# What a redacted value is replaced with. The same bullet string a stored key's mask uses, so a
# person reading a log line sees the same thing whether the value was masked for display or
# rewritten out of a message.
REDACTED = "••••"

# See clause 2 of the module docstring: shorter values are not registered at all, because they
# match ordinary words.
MIN_SECRET_LENGTH = 4

# The logger the plan names, spelled once. ``app.main`` silences it; this module only scrubs it.
HTTPX_LOGGER = "httpx"

_lock = threading.Lock()
_secrets: frozenset[str] = frozenset()
_installed = False
_previous_factory: Callable[..., logging.LogRecord] | None = None


def install() -> None:
    """Install the record factory and the filters; idempotent and safe to call from anywhere.

    Called by :func:`app.main.create_app` (so every built app is protected) and by
    :func:`register_secret` (so the belt is on the moment a key exists, whether or not an app has
    been built yet). A second call re-attaches the filters — cheap, and it picks up a root handler
    added since the first call — but never chains a second factory.
    """
    global _installed, _previous_factory
    with _lock:
        if not _installed:
            _previous_factory = logging.getLogRecordFactory()
            logging.setLogRecordFactory(_redacting_factory)
            _installed = True
        _attach_filters()


def register_secret(value: str) -> None:
    """Register one value to be rewritten out of every future log record.

    Values shorter than :data:`MIN_SECRET_LENGTH` are ignored rather than registered (module
    docstring, clause 2). Registering also installs the belt, so a caller never has to remember
    the two-step order.
    """
    if len(value) < MIN_SECRET_LENGTH:
        return
    global _secrets
    with _lock:
        _secrets = _secrets | {value}
    install()


def unregister_secret(value: str) -> None:
    """Forget one value, so a removed key is no longer masked.

    The factory stays installed: it is a no-op once no secret is registered, and removing it would
    mean a later registration had to re-install it under a race.
    """
    global _secrets
    with _lock:
        _secrets = _secrets - {value}


def clear_secrets() -> None:
    """Forget every registered value. The test suite's cleanup, and a caller's reset."""
    global _secrets
    with _lock:
        _secrets = frozenset()


def registered_secrets() -> tuple[str, ...]:
    """Return the registered values, sorted, for a test or a diagnostic — never for a response."""
    with _lock:
        return tuple(sorted(_secrets))


def redact(text: str) -> str:
    """Replace every registered value in ``text`` with :data:`REDACTED`.

    Exported because two callers need it for a string that is not a log record: the key-test route
    masks the adapter's message before it becomes a response body, and the redaction filter uses it
    for a rendered traceback.
    """
    for secret in registered_secrets():
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


class _SecretFilter(logging.Filter):
    """The filter half of the belt: scrub the record, then always let it through."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Scrub ``record`` in place and return ``True``, so a filter never drops a line."""
        _scrub(record)
        return True


_FILTER = _SecretFilter()


def _attach_filters() -> None:
    """Attach :data:`_FILTER` to the root logger, its handlers and the ``httpx`` logger.

    Filters compare by identity, so the singleton is re-added at most once per target. The root
    logger's own filter never sees a child record (module docstring); it is attached anyway because
    a record logged *directly* on the root logger does pass through it, and because the handler
    filters below it are the ones that matter for an early-configured log.
    """
    root = logging.getLogger()
    if _FILTER not in root.filters:
        root.addFilter(_FILTER)
    for handler in root.handlers:
        if _FILTER not in handler.filters:
            handler.addFilter(_FILTER)
    httpx_logger = logging.getLogger(HTTPX_LOGGER)
    if _FILTER not in httpx_logger.filters:
        httpx_logger.addFilter(_FILTER)


def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    """Build a record through the factory that was installed before this one, then scrub it.

    This is the hook that covers a logger and a handler this codebase does not own (module
    docstring). ``Any`` is the right annotation here rather than ``object`` because the factory has
    the same signature as :meth:`logging.Logger.makeRecord`, which the standard library does not
    state in a form a ``Callable`` can be checked against.
    """
    previous = _previous_factory
    if previous is None:  # pragma: no cover - install() sets it before this is reachable
        raise RuntimeError("the redacting log factory was installed without a previous factory")
    record = previous(*args, **kwargs)
    _scrub(record)
    return record


def _scrub(record: logging.LogRecord) -> None:
    """Rewrite every registered value out of the parts of ``record`` a formatter will render.

    ``msg`` and ``args`` are what ``getMessage`` formats, ``exc_text`` is what a formatter appends
    for a traceback and ``stack_info`` is what ``stack_info=True`` adds. The traceback is only
    pre-rendered when it actually contains a secret, so every other record keeps the handler's own
    formatting of its exception.

    ``msg`` is scrubbed whether or not it is a ``str``: a caller may log an object directly
    (``logger.info(request.url)``), and ``getMessage`` renders it with ``str()`` on the way out.
    """
    if not _secrets:
        return
    record.msg = _scrub_value(record.msg)
    record.args = _scrub_args(record.args)
    if record.exc_info is not None and record.exc_text is None:
        exc_type, exc_value, exc_tb = record.exc_info
        rendered = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        if any(secret in rendered for secret in _secrets):
            record.exc_text = redact(rendered)
    if record.stack_info is not None:
        record.stack_info = redact(record.stack_info)


def _scrub_args(args: object) -> tuple[object, ...] | Mapping[str, object] | None:
    """Scrub a record's ``args``, which is a tuple or a mapping (or ``None``).

    A form this function does not recognise is dropped to ``None`` rather than passed through
    unscrubbed: the standard library only ever puts a tuple, a mapping or ``None`` here, so a fourth
    shape is a caller that hand-built a record, and masking nothing would be the unsafe choice.
    """
    if isinstance(args, tuple):
        return tuple(_scrub_value(value) for value in args)
    if isinstance(args, dict):
        return {key: _scrub_value(value) for key, value in args.items()}
    return None


def _scrub_value(value: object) -> object:
    """Scrub one argument, leaving a non-string alone unless its rendered form carries a secret.

    The ``isinstance(value, str)`` test alone is **not sufficient**, and this is the defect that
    made the belt miss the very line it was built for: ``httpx`` emits its access record as
    ``logger.info('HTTP Request: %s %s "%s %d %s"', "GET", request.url, ...)``, and
    ``request.url`` is an :class:`httpx.URL` **object**, not a string. ``getMessage`` renders it
    with ``str()`` on the way out, so the key reached the formatted line while this function
    returned the URL untouched. ``tests/test_no_key_leak.py`` drives a real request through
    ``MockTransport`` and asserts the captured line, which is what catches a regression here;
    a hand-written ``%s`` line (what ``tests/test_api_keys.py`` exercises) does not.

    The non-string branch is deliberately narrow. A value whose ``str()`` **and** ``repr()`` hold no
    registered secret is returned unchanged, so an ``int`` under ``%d`` keeps working and an
    ordinary object keeps its own formatting. Only a value that really carries a secret is replaced
    by its redacted text, which costs that one record its ``%d``/``%r`` formatting — the right trade
    when the alternative is printing the key. ``repr()`` is checked as well as ``str()`` because a
    record formatted with ``%r`` renders the former and not the latter.
    """
    if isinstance(value, str):
        return redact(value)
    rendered = _render(value)
    if rendered is None:
        return value
    text, representation = rendered
    if any(secret in text or secret in representation for secret in registered_secrets()):
        return redact(text)
    return value


def _render(value: object) -> tuple[str, str] | None:
    """Return ``value`` as ``(str, repr)``, or ``None`` when it cannot be rendered at all.

    A value whose ``__str__`` raises cannot reach a formatted log line either, so returning it
    unchanged is the honest answer rather than an error out of the logging factory — a filter that
    raised would drop the record and hide the message the operator needed.
    """
    try:
        return str(value), repr(value)
    except Exception:  # any failure here means the value cannot be logged anyway
        return None
