---
description: "Frontend conventions for the Next.js app."
applyTo: "services/frontend/**/*.{ts,tsx}"
---

<!-- Mirror of services/frontend/CLAUDE.md -->

# services/frontend

Next.js 15 (App Router) + React 19 + TypeScript strict + Tailwind v4. See repo root `CLAUDE.md`
for architecture. The frontend talks **only to the api** (`services/go/api`).

## Commands (from `services/frontend/`)

```bash
npm install
npm run dev       # next dev on :3000
npm run build     # next build — the ONLY build/lint/typecheck gate
npm start         # next start (prod)
```

- **There is no `lint` or `test` npm script.** `next build` runs ESLint (flat config
  `eslint.config.mjs`: `next/core-web-vitals` + `next/typescript`) and `tsc` (`noEmit`,
  `strict`). "Run build before finishing" is the check; `node_modules/.bin/eslint <path>` lints
  a single file.
- No test runner is set up — don't assume `npm test` exists.
- On the `/mnt/c` checkout, `npm run dev` sees edits only with `WATCHPACK_POLLING=true` (set for
  Claude in `.claude/settings.json`); without it the browser shows stale code.

## Talking to the api

- `src/lib/api.ts` `apiFetch<T>()` (used by the `api` object) is the single entry point. `BASE` resolves to:
  - browser: `process.env.NEXT_PUBLIC_API_BASE ?? '/bff'` — the `/bff/*` path is rewritten to
    the api in `next.config.ts` (`API_URL ?? 'http://localhost:8080'`).
  - server (RSC): `process.env.API_URL ?? 'http://localhost:8080'` directly.
- All fetching happens in the browser; freshness comes from TanStack Query (`apiFetch` passes no
  Next cache options and no `Content-Type` on GETs). Match shapes to `specs/openapi/api.yml`; declare response `interface`s in `api.ts` (see `StationSuggestion`
  etc.) — no implicit `any`.

## Env vars

`API_URL` (server + rewrite target, default `http://localhost:8080`),
`NEXT_PUBLIC_API_BASE` (optional browser override of the `/bff` prefix).

## Conventions

- Server data only through `@tanstack/react-query` `useQuery` calling the `api` object — inline
  in the page/component, or a shared hook in `src/lib/` when reused (`useStationBoard.ts`). No
  ad-hoc `fetch` to the api in components (static files from `public/`, e.g.
  `poland-border.geojson`, are the exception). Query client (default `staleTime` 30 s) is set
  up in `src/app/providers.tsx`. Handle loading + error states.
- Route segments in `src/app/`: Polish slugs `mapa` (home; `/` redirects there), `pociagi`,
  `pociagi/[id]`, `rozklad/[id]`, `stacje` (station list), `utrudnienia`, `wyszukaj`, plus `stations/[id]` (station
  board). Pages are client components (`'use client'`) wrapped in `NavShell`.
- Shared components in `src/components/`; UI primitives (`cn`, `Badge`, `Button`, `Card`,
  `Input`, `Spinner`, `EmptyState`) in `src/lib/ui.tsx`; API client and formatting helpers
  (`formatDelay`, `statusLabel`, …) in `src/lib/api.ts`.
- Interface text: never hardcoded. Add it to `src/lib/i18n/pl.ts` and `en.ts` (a missing English key
  fails the build) and read it with `const { t, lang } = useI18n()`; helpers outside React take `t`
  as an argument (`formatDelay(minutes, t)`). Texts with values or plurals are functions. The
  language is in the `lang` cookie, read by the root layout. Api data is not translated.
- Maps: `react-leaflet` / `leaflet`, client-only, loaded through `MapHomeClient.tsx`:
  `TrafficMapClient.tsx` (the map and its panes), `MapBackground.tsx` (administrative map and track
  tiles), `MapMarkers.tsx` (stations, clusters, trains), `TrainPopup.tsx`. Train and station symbols
  are drawn on one shared canvas by `src/lib/mapSymbols.tsx`, which overrides Leaflet 1.9.4
  internals: recheck it when upgrading Leaflet. `scripts/build-*.mjs` generate the map
  data in `public/`, except `poland-border.geojson`.
- Classes composed with `clsx` + `tailwind-merge`. Icons from `lucide-react`. Import alias `@/*` →
  `src/*`.
