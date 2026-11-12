// The app's smoke test: the frame is there, and the rail is fed from the payload.
//
// `fetch` is stubbed for the same reason `Shell.test.tsx` stubs it: jsdom would attempt a real
// relative request, `client.ts` would faithfully convert that into a `network` failure, and the
// shell would render the alert — a test that fails for one reason while reporting another. The
// committed `markets.json` fixture is the payload, so what the test asserts (one row per curated
// market) is a fact about the recorded API rather than about a hand-written stub.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

import App from './App'
import marketsFixture from './api/__fixtures__/markets.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

/** Serve `/api/markets` from the fixture and refuse everything else, so nothing reaches the network. */
function stubMarkets(): void {
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    const url = String(input)
    const body = url === '/api/markets' ? marketsFixture : { detail: `no stub for ${url}` }
    const status = url === '/api/markets' ? 200 : 404
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })
}

describe('App', () => {
  it('renders the shell heading', async () => {
    stubMarkets()
    render(<App />)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Market Analysis')
    await screen.findByRole('navigation', { name: 'Markets' })
  })

  it('keeps the not-advice sentence in the footer', () => {
    stubMarkets()
    render(<App />)
    expect(
      screen.getByText(
        'A mechanical summary of past behaviour — not a forecast, and not financial advice.',
      ),
    ).toBeInTheDocument()
  })

  it('shows a rail fed by the recorded markets payload', async () => {
    stubMarkets()
    render(<App />)
    expect(await screen.findByRole('link', { name: 'S&P 500' })).toHaveAttribute(
      'href',
      '/markets/sp500/overview',
    )
  })
})
