// The app: the shell, and nothing else.
//
// What used to be here — a heading, a paragraph and the not-advice footer — moved into
// `shell/Shell.tsx`, which is where the persistent frame belongs now that there is a rail, a route
// and tabs. This file stays as the one mount point `main.tsx` and `App.test.tsx` know about, so the
// shell can be replaced or wrapped without touching either.

import { Shell } from './shell/Shell'

function App() {
  return <Shell />
}

export default App
