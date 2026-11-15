// The manual refresh: one trigger, the run's per-series progress, and every refusal rendered.
//
// This is the surface definition-of-done item 10 was missing (plan §2.1). The backend has always
// done the work — `POST /api/refresh` starts a run, `GET /api/refresh/{run_id}` reports it series by
// series, `GET /api/refresh/latest` resumes one — and nothing in the browser called any of it.
//
// **Placement.** One region in the shell header, beside `HealthPanel` (plan D2), because a refresh is
// a property of the frame rather than of a tab: a reader on the Peaks tab who has just started a run
// must be able to see it, and a control that only existed on one screen would be a second, divergent
// progress surface. The cost is stated rather than hidden: a 21-row list in a header is cramped, and
// jsdom measures no layout, so the phase acceptance run is the only check on how it reads.
//
// **The one placement decision that is not cosmetic: the idle state renders no live region.** Both
// of the shell's existing frame-level assertions are unscoped and singular — `getByRole('status')`
// while the markets read is loading, `getAllByRole('alert')` of length 1 on `/settings` — and both
// render this header. So a `role="status"` or a `role="alert"` may exist **only inside a run view**,
// which exists only after a POST, an adoption, or a resume. `HealthPanel` carries the same rule.
//
// **A failed series is not an error state of this panel.** The run finished; one series did not; the
// row says so with its flags and its message, which is the distinction `_report_failure` was built
// for. The panel's *own* errors are the refusals, and they are enumerated below rather than collapsed
// into one "something went wrong", because the route answers five different sentences and they need
// five different responses:
//
//   1. **409 "a refresh is already running"** and **409 "…as run 7"** — same status, two sentences.
//      The second names a run this browser can adopt, so it gets a control that resolves it through
//      `/api/refresh/latest` and starts watching that id. If `/latest` itself refuses, *that*
//      sentence is rendered in place of the control, never a dead link.
//   2. **409 "no schema, run `make ingest` first"**, in both of its spellings (no database at all,
//      and a database that predates `refresh_runs`). Verbatim, and with no adoption control: there
//      is no run to adopt, and offering one would be a lie.
//   3. **400 for an unknown `only`** reaches the client as `unexpected`, not `refusal` (`client.ts`
//      maps 404/409/422 only), so a panel that rendered only refusals would swallow it. This control
//      never sends `only`, which is exactly why the render must not depend on that staying true.
//   4. **503 "has not allocated a run id yet"** — `unexpected` too, verbatim.
//   5. **`network`** — the process is down or the port is closed; the fetch error's own text.
//
// Nothing here is a `try`/`catch`: `client.ts` resolves every outcome, so a refusal is state and the
// panel is one render per state. An unhandled rejection is not reachable from this file.
//
// **A null count is an em-dash, never a zero.** `skipped` and `seeded` are `number | null`, and the
// route answers `null` both for a live run (it has not counted yet) and for a stored run it never
// watched (there are no rows to count). Printing `0` would claim a measurement neither has.
//
// The strings a reader has to trust are exported constants, so a test asserts this component's own
// words rather than a copy of them — the pattern `HealthPanel`'s exports set.

import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'

import { refresh, refreshLatest } from '../api/client'
import { FLAGS, type ApiFailure, type Flag, type RefreshSeriesRowOut } from '../api/types'
import { Explain } from '../components/Explain'
import { EM_DASH } from '../format/numbers'
import { explanationFor } from '../glossary/entries'
import type { ExplanationId } from '../glossary/model'
import { FLAG_SEVERITY, humanise, type Severity } from '../shell/LeftRail'
import type { HealthState } from '../shell/HealthPanel'
import { NO_SOURCE_FLAGS, useRefreshRun } from './useRefreshRun'

/** The panel's accessible name. The one handle a test or a screen reader has on the region. */
export const REFRESH_PANEL_LABEL = 'Refresh the stored data'

/** The two triggers. Named once so the tests and the markup cannot disagree about them. */
export const REFRESH_LABEL = 'Refresh'
export const FORCE_LABEL = 'Force refresh'
export const REFRESHING_LABEL = 'Refreshing…'

/**
 * What Force means, said in one line under the buttons rather than in a glossary entry.
 *
 * The plan leaves this open (Q4) and the honest answer is a caption: the only two entries that touch
 * a refresh are `flag:stale` and `flag:unverified`, neither of which explains a TTL override, and a
 * new entry would break the glossary's 70-entry pin for a sentence this short.
 */
export const FORCE_CAPTION =
  'Force re-fetches every series, including the ones the one-day threshold would leave alone.'

/** Prefixed to a refusal the POST answered with. The sentence itself is always the server's. */
export const REFUSED_PREFIX = 'The refresh could not be started:'

/** Prefixed to a `/latest` refusal: the run already in flight could not be resolved. */
export const NOT_FOUND_PREFIX = 'The run already in flight could not be found:'

/** Prefixed to a read that failed while a run was being watched. Just the run, not the data. */
export const COULD_NOT_FOLLOW = 'The run could not be followed:'

/** Said when the poll budget runs out: the panel stopped asking, and says only that. */
export const EXPIRED_NOTE =
  'This panel stopped asking before the run closed. That is not a failure: the counts above are what the run had recorded.'

/** The control offered beside a 409 that names a run, so the refusal is actionable. */
export function followRunLabel(runId: number): string {
  return `Follow run ${runId}`
}

/** The control offered when a run is merely in flight and this browser wants to watch it. */
export const FOLLOW_LATEST_LABEL = 'Follow the run in progress'

/** Said beside the trigger while the health payload reports a run already in flight. */
export const IN_PROGRESS_NOTE = 'A refresh is already running, so both triggers are disabled.'

/** The list's accessible name, so a test can scope to the rows rather than to the whole header. */
export const RUN_ROWS_LABEL = 'Series in this refresh'

/** A run's summary line: `2 ok, 1 failed, — skipped of 21`. */
export function summarySentence(counts: {
  readonly ok: number
  readonly failed: number
  readonly skipped: number | null
  readonly total: number
}): string {
  return (
    `${counts.ok} ok, ${counts.failed} failed, ${countOrDash(counts.skipped)} skipped` +
    ` of ${counts.total}`
  )
}

/** A count that may be `null`: the em-dash rather than a fabricated zero. */
export function countOrDash(value: number | null): string {
  return value === null ? EM_DASH : String(value)
}

/**
 * What a series row is, in one word.
 *
 * `kind` is the terminal event's own name and `skipped` is the TTL's answer on a `done` row, so both
 * are read here rather than conflated: a skipped series *fetched nothing* and is not an `ok` that
 * landed rows, and a `series_failed` row is not a skipped one.
 */
export function rowState(row: RefreshSeriesRowOut): 'ok' | 'skipped' | 'failed' {
  if (row.kind === 'series_failed') return 'failed'
  return row.skipped ? 'skipped' : 'ok'
}

/** Whether the wire's string names one of the thirteen flags this build grades. */
function isFlag(value: string): value is Flag {
  return (FLAGS as readonly string[]).includes(value)
}

/** One flag as this panel grades it: the severity, the words, and the entry to open if there is one. */
export interface GradedFlag {
  readonly flag: string
  readonly label: string
  readonly severity: Severity
  readonly explainId: ExplanationId | null
}

/**
 * A row's flags, graded through the rail's own table.
 *
 * A flag from a later phase is graded `warning` and named without an entry — the drift policy
 * `LeftRail.rowSeverity` and `DataQualityTab.flagRows` already state, so a 13-flag vocabulary cannot
 * render an ungraded row here while the rail grades the same flag. A `series_failed` row that
 * recorded no flags of its own falls back to the pair a never-landing series leaves, which is the
 * fallback `AddMarketPanel` spells and the reason it is exported from `useRefreshRun`.
 */
export function gradedFlags(row: RefreshSeriesRowOut): readonly GradedFlag[] {
  const flags = row.flags.length > 0 ? row.flags : rowState(row) === 'failed' ? NO_SOURCE_FLAGS : []
  return flags.map((flag) => {
    if (!isFlag(flag)) {
      // A flag from a later phase: graded `warning` and named without an entry — the drift policy
      // `LeftRail.rowSeverity` and `DataQualityTab.flagRows` already state, so a 13-flag vocabulary
      // cannot render an ungraded row here while the rail grades the same flag.
      return { flag, label: humanise(flag), severity: 'warning', explainId: null }
    }
    return {
      flag,
      // The glossary's own title, not a second humanisation of the wire name: the "?" beside it opens
      // that entry, and two spellings of one flag is the drift `humanise` exists to prevent.
      label: explanationFor(`flag:${flag}`).title,
      severity: FLAG_SEVERITY[flag],
      explainId: `flag:${flag}`,
    }
  })
}

/** Where the panel is: idle, sending the POST, refused by it, or watching a run. */
type Phase =
  | { readonly status: 'idle' }
  | { readonly status: 'starting' }
  | { readonly status: 'refused'; readonly message: string; readonly runId: number | null }
  | { readonly status: 'watching'; readonly runId: number }

/** The run id a 409 names, when it names one — `a refresh is already running as run 7`. */
export function runningRunId(message: string): number | null {
  const match = /\bas run (\d+)\b/.exec(message)
  return match === null ? null : Number(match[1])
}

export interface RefreshPanelProps {
  /** The shell's health payload: the authority on "a run is happening right now". */
  readonly health: HealthState
  /** Re-read the rail and the freshness panel once a run closes, so both reflect it. */
  readonly onSettled: () => void
  /** The app's one glossary callback, so every flag's "?" reaches the page. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The refresh control and the run it is watching.
 *
 * The poll itself lives in `useRefreshRun` (plan D4) — the same hook the add-a-market flow uses, so
 * there is one implementation of "watch a run without lying about it". This component owns what is
 * particular to a registry-wide refresh: two triggers, the adopt-a-run path, and the refusal render.
 */
export function RefreshPanel({ health, onSettled, onGlossary }: RefreshPanelProps) {
  const [phase, setPhase] = useState<Phase>({ status: 'idle' })
  // The `/latest` read's own refusal, kept apart from the POST's: one is "a run could not be
  // started", the other is "the run that is already going could not be resolved", and a reader
  // deciding what to do next needs to know which. The whole failure rather than just its sentence,
  // because the *kind* is what decides whether asking again could work at all.
  const [latestFailure, setLatestFailure] = useState<ApiFailure | null>(null)

  const runId = phase.status === 'watching' ? phase.runId : null
  const poll = useRefreshRun(runId)

  const inProgress = health.status === 'ready' && health.health.refresh_in_progress
  const busy = phase.status === 'starting' || phase.status === 'watching' || inProgress

  const watch = useCallback((id: number) => {
    setLatestFailure(null)
    setPhase({ status: 'watching', runId: id })
  }, [])

  const start = useCallback((force: boolean) => {
    setLatestFailure(null)
    setPhase({ status: 'starting' })
    void refresh(force ? { force: true } : {}).then((result) => {
      if (!result.ok) {
        setPhase({
          status: 'refused',
          message: refusalMessage(result.error),
          // Only a 409 that names a run gets a control: any other refusal has nothing to adopt, and
          // offering one would turn a schema problem into a dead link.
          runId: runningRunId(result.error.message),
        })
        return
      }
      setPhase({ status: 'watching', runId: result.data.run_id })
    })
  }, [])

  // `read` is the request and nothing more: it reports whether it found a run, and the *caller*
  // decides what that means. Kept separate because the mount resume cannot be a function that calls
  // `setState` — that would be a synchronous write inside an effect, which the Compiler's lint rules
  // reject for good reason — so the resume path adopts the answer itself.
  const read = useCallback(
    (): Promise<number | null> =>
      refreshLatest().then((result) => {
        if (!result.ok) {
          // `/latest`'s own sentence — a 404 "nothing recorded yet" and a 503 "poll again" both land
          // here, and the kind decides whether the control beside it can work at all.
          setLatestFailure(result.error)
          return null
        }
        setLatestFailure(null)
        return result.data.run_id
      }),
    [],
  )

  const followLatest = useCallback(() => {
    void read().then((found) => {
      if (found !== null) watch(found)
    })
  }, [read, watch])

  // The resume path (plan step 5). Gated on `refresh_in_progress` rather than read on every mount:
  // health is answered by the live runner, so it is the authority on "a run is happening now", and
  // an ungated read would both cost a request per page load and resurrect a day-old `running` row
  // that crashed without closing. Fired at most once, so a health reload cannot re-adopt — and the
  // `watch` lands asynchronously, which is why this effect writes no state of its own.
  const resumeTried = useRef(false)
  useEffect(() => {
    if (resumeTried.current || !inProgress) return
    resumeTried.current = true
    void read().then((found) => {
      if (found !== null) watch(found)
    })
  }, [inProgress, read, watch])

  // The settle, once per run: the rail's dot and the freshness date are both stale the moment a run
  // closes, and re-reading them is what makes "the panel reflects the run" true. The ref is what
  // stops `StrictMode`'s double mount and any re-render from firing a second pair of reads.
  const settled = useRef<number | null>(null)
  useEffect(() => {
    if (runId === null || !poll.settled || poll.runId !== runId) return
    if (settled.current === runId) return
    settled.current = runId
    onSettled()
  }, [runId, poll, onSettled])

  // One sentence at a time, and the newer event wins: once a `/latest` read has been refused, that
  // refusal is what the reader needs, because it is the one that has just happened.
  const message = latestFailure !== null ? latestFailure.message : phase.status === 'refused' ? phase.message : null
  const prefix = latestFailure !== null ? NOT_FOUND_PREFIX : REFUSED_PREFIX
  // The adoption control survives only while there is nothing newer to say: once `/latest` has
  // answered, its sentence is the fact in hand and a control beside it would invite the same request.
  const adopt =
    phase.status === 'refused' && phase.runId !== null && latestFailure === null ? phase.runId : null
  // A `/latest` refusal that says "poll again" leaves the control meaningful; one that says there is
  // no run at all (404) does not, and a button that cannot work is worse than the sentence alone.
  const retryable = latestFailure !== null && latestFailure.kind === 'unexpected'

  return (
    <section aria-label={REFRESH_PANEL_LABEL} style={panelStyle}>
      <div style={controlsStyle}>
        <button
          type="button"
          onClick={() => start(false)}
          disabled={busy}
          style={buttonStyle}
        >
          {phase.status === 'starting' ? REFRESHING_LABEL : REFRESH_LABEL}
        </button>
        <button
          type="button"
          onClick={() => start(true)}
          disabled={busy}
          style={buttonStyle}
        >
          {FORCE_LABEL}
        </button>
      </div>
      <p style={noteStyle}>{FORCE_CAPTION}</p>
      {inProgress && <p style={noteStyle}>{IN_PROGRESS_NOTE}</p>}

      {message !== null && (
        // The server's own sentence, verbatim: a 409 naming a run, a 409 naming `make ingest`, a 400
        // for an unknown `only`, a 503 for a run with no id yet, or a closed socket. One render,
        // because the words are the thing a reader acts on and a paraphrase would lose which it was.
        <p role="alert" style={alertStyle}>
          {prefix} {message}
        </p>
      )}

      {adopt !== null && (
        <button type="button" onClick={followLatest} style={buttonStyle}>
          {followRunLabel(adopt)}
        </button>
      )}

      {adopt === null && (retryable || inProgress) && (
        // Two ways to be here, one control. A `/latest` that answered 503 says "poll again", and a
        // process the health payload says is running a run needs its id found: both want the same
        // request. A refusal with nothing retryable about it (a 404: no run has ever been recorded)
        // renders the sentence and no button — a control that cannot work is worse than the words.
        <button type="button" onClick={followLatest} style={buttonStyle}>
          {FOLLOW_LATEST_LABEL}
        </button>
      )}

      {runId !== null && (
        <RunView runId={runId} poll={poll} onGlossary={onGlossary} />
      )}
    </section>
  )
}

/** The sentence a refusal renders: the server's own when it wrote one, else the parser's. */
function refusalMessage(error: ApiFailure): string {
  return error.message
}

/**
 * One run: its rows as they arrive, its summary when it has one, and how it stopped.
 *
 * Rendered only once a run id exists, so everything live about this panel — the status region, the
 * list — is inside a state the idle header never reaches.
 */
function RunView({
  runId,
  poll,
  onGlossary,
}: {
  readonly runId: number
  readonly poll: ReturnType<typeof useRefreshRun>
  readonly onGlossary: (id: ExplanationId) => void
}) {
  const snapshot = poll.snapshot
  const rows = snapshot?.series ?? []

  return (
    <div style={runStyle}>
      {poll.failure !== null && (
        <p style={alertStyle}>
          {COULD_NOT_FOLLOW} {refusalMessage(poll.failure)}
        </p>
      )}

      {poll.failure === null && !poll.settled && (
        // The only live region in this panel, and it exists only while a run is open.
        <p role="status" style={noteStyle}>
          {`Refreshing: run ${runId}, ${snapshot?.ok ?? 0} of ${snapshot?.total ?? 0} series done.`}
        </p>
      )}

      {poll.failure === null && poll.settled && snapshot !== null && (
        <p style={summaryStyle}>{summarySentence(snapshot)}</p>
      )}

      {snapshot?.note != null && (
        // The budget's own sentence, composed by the ingest layer: "stopped on the 30s budget after
        // 4 of 21 series; not attempted: …". The route hands it over verbatim, and `summary` — the
        // deliberately untyped dict — does not carry it, so it is read from `note` or not at all.
        <p style={noteStyle}>{snapshot.note}</p>
      )}

      {poll.expired && <p style={noteStyle}>{EXPIRED_NOTE}</p>}

      {rows.length > 0 && (
        <ul aria-label={RUN_ROWS_LABEL} style={listStyle}>
          {rows.map((row) => (
            <SeriesRow key={row.slug} row={row} onGlossary={onGlossary} />
          ))}
        </ul>
      )}
    </div>
  )
}

/** One series: its state, its flags and their reasons, and the run's own message for it. */
function SeriesRow({
  row,
  onGlossary,
}: {
  readonly row: RefreshSeriesRowOut
  readonly onGlossary: (id: ExplanationId) => void
}) {
  const state = rowState(row)
  const graded = gradedFlags(row)
  return (
    <li data-state={state} style={rowStyle}>
      <span style={slugStyle}>{row.slug}</span>
      <span>{`${state}${row.rows > 0 ? `, ${row.rows} rows` : ''}`}</span>
      {graded.length > 0 && (
        <span style={flagRowStyle}>
          {graded.map((flag) => (
            <span key={flag.flag} style={flagStyle}>
              {flag.label}
              {/* The grade in words, for the same reason the rail's dot carries an `aria-label`: a
                  severity rendered only as a colour is not readable at all. */}
              <span style={severityStyle(flag.severity)}>{`(${flag.severity})`}</span>
              {flag.explainId !== null && (
                <Explain id={flag.explainId} onGlossary={onGlossary} />
              )}
            </span>
          ))}
        </span>
      )}
      {row.message !== '' && <span style={messageStyle}>{row.message}</span>}
    </li>
  )
}

/** The colour a severity is drawn in, so a row's grade is visible rather than only spelled. */
function severityStyle(severity: Severity): CSSProperties {
  return { color: SEVERITY_COLOUR[severity] }
}

/** Mirrors `LeftRail.SEVERITY_COLOUR`, which is private to that module and per-dot. */
const SEVERITY_COLOUR: Readonly<Record<Severity, string>> = {
  ok: 'var(--color-state-positive)',
  info: 'var(--color-state-info)',
  warning: 'var(--color-state-warning)',
  problem: 'var(--color-state-negative)',
}

// Inline styles reading `index.css`'s custom properties, the house pattern every screen follows:
// jsdom ignores the values, so no test here asserts geometry and the phase acceptance run is what
// checks that a header region does not look crowded.
const panelStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  alignItems: 'flex-start',
  minWidth: '12rem',
  padding: 'var(--space-1) var(--space-2)',
  borderInlineStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
}

const controlsStyle: CSSProperties = {
  display: 'flex',
  gap: 'var(--space-1)',
}

const buttonStyle: CSSProperties = {
  padding: '0 var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-xs)',
  cursor: 'pointer',
}

const noteStyle: CSSProperties = {
  margin: 0,
}

const alertStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-state-warning)',
}

const summaryStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-semibold)',
}

const runStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  marginBlockStart: 'var(--space-1)',
}

const listStyle: CSSProperties = {
  margin: 0,
  paddingInlineStart: 'var(--space-3)',
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  maxHeight: '14rem',
  overflowY: 'auto',
}

const rowStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  gap: 'var(--space-1)',
}

const slugStyle: CSSProperties = {
  color: 'var(--color-text-primary)',
}

const flagRowStyle: CSSProperties = {
  display: 'inline-flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  gap: 'var(--space-1)',
}

const flagStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
}

const messageStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
}
