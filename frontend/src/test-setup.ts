import '@testing-library/jest-dom/vitest'

// The three stubs below are the holes jsdom leaves that phase 6 needs filled (plan §2.2, §2.6).
// They live here rather than in an individual test because every test file loads this module, and
// because a chart that mounts must not have to know it is under test.

// --- HTMLCanvasElement.getContext -------------------------------------------------------------
//
// jsdom ships no canvas backend, so each `getContext` call prints
// "Not implemented: HTMLCanvasElement's getContext() method" and returns null. ECharts probes
// canvas capability on mount even when it draws with `SVGRenderer`, which was ~11 lines of noise
// per chart. Returning null silences that and doubles as a proof: the suite can only pass while
// the SVG renderer is the one installed, which is what D1 requires in dev, prod and test alike.
// The consequence is deliberate — no test here can assert on 2D canvas output.
HTMLCanvasElement.prototype.getContext = () => null

// --- ResizeObserver ---------------------------------------------------------------------------
//
// Absent from jsdom (§2.6). ECharts installs one to repaint when its container changes size, so
// without a constructor the chart cannot mount at all. The stub records the callback and the
// observed elements so a test can fire a resize through `fireResize` instead of guessing at
// internals.
type ResizeCallback = ConstructorParameters<typeof ResizeObserver>[0]

const liveObservers: ResizeObserverStub[] = []

// `implements ResizeObserver` on purpose: the DOM interface, not a hand-written guess, is what
// forces observe/unobserve/disconnect to exist with the right signatures.
class ResizeObserverStub implements ResizeObserver {
  readonly targets = new Set<Element>()
  private readonly callback: ResizeCallback

  constructor(callback: ResizeCallback) {
    this.callback = callback
    liveObservers.push(this)
  }

  observe(target: Element): void {
    this.targets.add(target)
  }

  unobserve(target: Element): void {
    this.targets.delete(target)
  }

  disconnect(): void {
    this.targets.clear()
  }

  /** Deliver entries the way a real observer would, to whatever the callback under test is. */
  notify(entries: ResizeObserverEntry[]): void {
    this.callback(entries, this)
  }
}

globalThis.ResizeObserver = ResizeObserverStub

// A real ResizeObserverEntry cannot be constructed in jsdom, but an object literal satisfies the
// interface without a cast, so the entries handed over carry honest sizes and a target.
function entryFor(target: Element): ResizeObserverEntry {
  const rect = target.getBoundingClientRect()
  const size = { blockSize: rect.height, inlineSize: rect.width }
  return {
    target,
    contentRect: rect,
    borderBoxSize: [size],
    contentBoxSize: [size],
    devicePixelContentBoxSize: [size],
  }
}

/**
 * Fire the resize callbacks: for one element when `target` is given, for every observed element
 * otherwise. Returns how many elements were reported, so a test can tell "the chart responded to
 * a resize" from "nothing was observing anything".
 */
export function fireResize(target?: Element): number {
  let reported = 0
  for (const observer of liveObservers) {
    const targets = [...observer.targets].filter((element) => target === undefined || element === target)
    if (targets.length === 0) continue
    observer.notify(targets.map(entryFor))
    reported += targets.length
  }
  return reported
}

// --- window.matchMedia ------------------------------------------------------------------------
//
// Also absent from jsdom (§2.6). `matches` is false for every query: the app has one fixed dark
// theme and reads no user preference, so the honest answer is "the query does not match".
class MediaQueryListStub implements MediaQueryList {
  readonly matches = false
  readonly media: string
  onchange: ((this: MediaQueryList, ev: MediaQueryListEvent) => unknown) | null = null
  // Kept only so add/remove do the same bookkeeping a real list would; no test dispatches a
  // change event yet, so nothing in this stub ever invokes a listener.
  private readonly changeListeners = new Set<unknown>()

  constructor(media: string) {
    this.media = media
  }

  addEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    _options?: boolean | AddEventListenerOptions,
  ): void {
    if (type === 'change' && listener) this.changeListeners.add(listener)
  }

  removeEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    _options?: boolean | AddEventListenerOptions,
  ): void {
    if (type === 'change' && listener) this.changeListeners.delete(listener)
  }

  addListener(callback: ((this: MediaQueryList, ev: MediaQueryListEvent) => unknown) | null): void {
    if (callback) this.changeListeners.add(callback)
  }

  removeListener(callback: ((this: MediaQueryList, ev: MediaQueryListEvent) => unknown) | null): void {
    if (callback) this.changeListeners.delete(callback)
  }

  dispatchEvent(_event: Event): boolean {
    return false
  }
}

window.matchMedia = (query: string) => new MediaQueryListStub(query)
