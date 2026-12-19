'use client'

import { useQuery } from '@tanstack/react-query'
import Link from 'next/link'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { Suspense, useCallback, useEffect, useRef, useState } from 'react'
import {
    AlertTriangle,
    ArrowLeft,
    ArrowRight,
    ChevronUp,
    Maximize2,
    CheckCircle2,
    RefreshCw,
    Signal,
    Train,
} from 'lucide-react'
import { ConnectionResults } from '@/components/ConnectionResults'
import { DataFreshness } from '@/components/DataFreshness'
import { MapSearchBar } from '@/components/MapSearchBar'
import { StationBoard } from '@/components/StationBoard'
import { TrafficMapClient } from '@/components/TrafficMapClient'
import {
    delayVariant,
    formatDelay,
    api,
    statusLabel,
    type DisruptionSummaryView,
    type LiveTrainSummary,
    type TrainMapPoint,
} from '@/lib/api'
import { useI18n } from '@/lib/i18n/I18nProvider'
import type { Messages } from '@/lib/i18n/lang'
import type { ConnectionEnd } from '@/lib/mapSearch'
import { Badge, Button, Spinner, cn } from '@/lib/ui'

function retryLabel(isFetching: boolean, t: Messages) {
    return isFetching ? t.overview.refreshing : t.overview.refresh
}

function QueryMessage({ children, onRetry }: { children: React.ReactNode; onRetry: () => void }) {
    const { t } = useI18n()
    return (
        <div className="rounded-xl border border-red-500/25 bg-red-500/10 p-3 text-sm text-slate-200" role="alert">
            <p>{children}</p>
            <button onClick={onRetry} className="mt-2 text-xs font-semibold text-red-300 underline underline-offset-4 hover:text-white">
                {t.common.retry}
            </button>
        </div>
    )
}

function Metric({ label, value, tone = 'text-white' }: { label: string; value: string | number; tone?: string }) {
    return (
        <div className="flex items-baseline justify-between gap-3 border-t border-white/10 pt-2 first:border-t-0 first:pt-0 @xs:block @xs:border-l @xs:border-t-0 @xs:pl-3 @xs:pt-0 @xs:first:border-l-0 @xs:first:pl-0">
            <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-500">{label}</p>
            <p className={`whitespace-nowrap text-lg font-semibold tabular-nums @xs:mt-1 ${tone}`}>{value}</p>
        </div>
    )
}

function TrainRow({ train }: { train: LiveTrainSummary }) {
    const { t } = useI18n()
    return (
        <Link href={`/pociagi/${train.operation_id}`} className="group flex items-center gap-3 rounded-lg px-2 py-2.5 transition-colors hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400">
            <span className="flex h-8 w-8 flex-none items-center justify-center rounded-full bg-blue-500/15 text-blue-300"><Train size={15} /></span>
            <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium text-slate-100">{train.train_name}</span>
                <span className="block truncate text-xs text-slate-500">{train.current_station ? t.overview.currentStation(train.current_station) : train.next_station ? t.overview.nextStation(train.next_station) : t.overview.positionPending}</span>
            </span>
            <span className="flex flex-col items-end gap-1">
                <Badge variant={delayVariant(train.delay_minutes)}>{formatDelay(train.delay_minutes, t)}</Badge>
                <span className="text-[10px] text-slate-500">{statusLabel(train.status, t)}</span>
            </span>
        </Link>
    )
}

function DisruptionRow({ disruption }: { disruption: DisruptionSummaryView }) {
    const { t } = useI18n()
    const critical = disruption.severity === 'high'
    return (
        <Link href="/utrudnienia" className="group flex gap-3 rounded-lg px-2 py-2.5 transition-colors hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400">
            <AlertTriangle size={16} className={`mt-0.5 flex-none ${critical ? 'text-red-400' : 'text-amber-400'}`} aria-hidden="true" />
            <span className="min-w-0 flex-1">
                <span className="block truncate text-sm text-slate-200" title={disruption.message}>{disruption.message}</span>
                <span className="block truncate text-xs text-slate-500">{t.overview.disruption}{disruption.start_station && disruption.end_station ? ` · ${disruption.start_station} — ${disruption.end_station}` : ''}</span>
            </span>
            <ArrowRight size={15} className="mt-1 text-slate-600 transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
        </Link>
    )
}

export function MapHomeClient() {
    return (
        <Suspense fallback={null}>
            <MapHome />
        </Suspense>
    )
}

function MapHome() {
    const { t } = useI18n()
    const router = useRouter()
    const pathname = usePathname()
    const searchParams = useSearchParams()
    const stationParam = searchParams.get('station')
    const selectedStationId = stationParam && /^\d+$/.test(stationParam) ? Number(stationParam) : undefined
    // Connection ends are a station id or a city / station-name prefix, as /schedules/search takes them.
    const fromParam = searchParams.get('from')?.trim()
    const toParam = searchParams.get('to')?.trim()
    const connection =
        selectedStationId == null && fromParam && toParam && fromParam.toLowerCase() !== toParam.toLowerCase()
            ? { from: fromParam, to: toParam }
            : undefined
    const boardHeadingRef = useRef<HTMLHeadingElement>(null)
    const connectionHeadingRef = useRef<HTMLHeadingElement>(null)
    // The nonce lets picking the same train again re-focus it on the map.
    const [focusedTrain, setFocusedTrain] = useState<{ id: number; nonce: number }>()
    // Below md the panel is a bottom sheet: collapsed it only peeks, so the map stays usable.
    // Picking a station or a connection (or opening a link to one) expands it; the check below
    // adjusts state during render, keyed on the selection.
    const [sheetExpanded, setSheetExpanded] = useState(() => selectedStationId != null || connection != null)

    // The panel shows one thing at a time: a station board, a connection, or the overview.
    const replaceParams = useCallback(
        (update: (params: URLSearchParams) => void) => {
            const params = new URLSearchParams(searchParams.toString())
            update(params)
            const query = params.toString()
            router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false })
        },
        [pathname, router, searchParams],
    )

    const selectStation = useCallback(
        (externalId?: number) =>
            replaceParams((params) => {
                params.delete('from')
                params.delete('to')
                if (externalId == null) params.delete('station')
                else params.set('station', String(externalId))
            }),
        [replaceParams],
    )

    const selectConnection = useCallback(
        (from?: ConnectionEnd, to?: ConnectionEnd) =>
            replaceParams((params) => {
                params.delete('station')
                if (from == null || to == null) {
                    params.delete('from')
                    params.delete('to')
                } else {
                    params.set('from', from.query)
                    params.set('to', to.query)
                }
            }),
        [replaceParams],
    )

    const selectTrain = useCallback((train: TrainMapPoint) => {
        setFocusedTrain((prev) => ({ id: train.operation_id, nonce: (prev?.nonce ?? 0) + 1 }))
    }, [])

    useEffect(() => {
        if (selectedStationId == null) return
        boardHeadingRef.current?.focus()
        function onKeyDown(e: KeyboardEvent) {
            if (e.key === 'Escape') selectStation(undefined)
        }
        window.addEventListener('keydown', onKeyDown)
        return () => window.removeEventListener('keydown', onKeyDown)
    }, [selectedStationId, selectStation])

    const connectionKey = connection ? `${connection.from}\n${connection.to}` : undefined
    const selectionKey = selectedStationId != null ? `station:${selectedStationId}` : connectionKey != null ? `connection:${connectionKey}` : null
    const [prevSelectionKey, setPrevSelectionKey] = useState(selectionKey)
    if (selectionKey !== prevSelectionKey) {
        setPrevSelectionKey(selectionKey)
        if (selectionKey != null) setSheetExpanded(true)
    }
    useEffect(() => {
        if (connectionKey == null) return
        connectionHeadingRef.current?.focus()
        function onKeyDown(e: KeyboardEvent) {
            if (e.key === 'Escape') selectConnection(undefined)
        }
        window.addEventListener('keydown', onKeyDown)
        return () => window.removeEventListener('keydown', onKeyDown)
    }, [connectionKey, selectConnection])

    const overviewQuery = useQuery({ queryKey: ['dashboardOverview'], queryFn: api.getDashboardOverview, staleTime: 30_000 })
    const trainsQuery = useQuery({ queryKey: ['topDelayedTrains'], queryFn: () => api.getLiveTrains({ sort: 'delay', limit: 4 }), staleTime: 30_000, refetchInterval: 60_000 })
    const topDelayedTrains = trainsQuery.data?.data ?? []
    const disruptionsQuery = useQuery({ queryKey: ['mapDisruptions'], queryFn: () => api.listDisruptions(3), staleTime: 60_000 })
    const isRefreshing = overviewQuery.isFetching || trainsQuery.isFetching || disruptionsQuery.isFetching
    const refreshAll = () => { void Promise.all([overviewQuery.refetch(), trainsQuery.refetch(), disruptionsQuery.refetch()]) }

    return (
        <div className="map-home h-full w-full bg-[#0a0c14]" data-sheet={sheetExpanded ? 'expanded' : 'collapsed'}>
            <TrafficMapClient selectedStationId={selectedStationId} onStationSelect={(station) => selectStation(station.external_id)} focusedTrain={focusedTrain} />
            <div className="pointer-events-none absolute inset-0 bg-[linear-gradient(90deg,rgba(10,12,20,.48),transparent_45%),linear-gradient(0deg,rgba(10,12,20,.35),transparent_40%)]" aria-hidden="true" />

            {/* Below lg the bar spans the top (clear of the zoom control) and the panels sit under it;
                from lg it sits right of the operations panel, and from xl also left of the layers panel. z above Leaflet controls (1000) so the dropdown covers them. */}
            <div className="pointer-events-none absolute left-14 right-3 top-3 z-[1001] md:right-4 md:top-4 lg:left-[26.625rem] xl:right-64">
                <MapSearchBar
                    className="mx-auto max-w-xl"
                    onSelectStation={(station) => selectStation(station.external_id)}
                    onSelectTrain={selectTrain}
                    onSelectConnection={selectConnection}
                />
            </div>

            <section aria-labelledby={selectedStationId == null && connection == null ? 'map-home-title' : undefined} aria-label={selectedStationId != null ? t.board.title : connection != null ? t.connections.heading : undefined} className={cn(
                    'map-operations-panel absolute inset-x-0 bottom-0 z-[500] touch-pan-y overflow-y-auto overscroll-contain rounded-t-2xl border border-b-0 border-white/10 bg-[#121622]/95 px-4 pb-4 shadow-2xl shadow-black/40 backdrop-blur-xl transition-[max-height] duration-300 ease-out motion-reduce:transition-none',
                    sheetExpanded ? 'max-h-[min(62%,32rem)]' : 'max-h-[9.5rem] overflow-hidden',
                    'md:inset-x-auto md:bottom-auto md:left-5 md:top-[4.5rem] md:max-h-[calc(100%-5.5rem)] md:w-[390px] md:overflow-y-auto md:rounded-2xl md:border-b md:p-5 lg:top-5 lg:max-h-[calc(100%-2.5rem)]',
                )}
            >
                {/* Sheet handle: a real button (44px tall) so it works without drag gestures and with a screen reader. */}
                <button
                    type="button"
                    onClick={() => setSheetExpanded((v) => !v)}
                    aria-expanded={sheetExpanded}
                    aria-label={sheetExpanded ? t.overview.collapsePanel : t.overview.expandPanel}
                    className="sticky top-0 z-10 -mx-4 mb-1 flex h-11 w-[calc(100%+2rem)] flex-col items-center justify-center gap-1 rounded-t-2xl bg-[#121622]/95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-400 md:hidden"
                >
                    <span className="h-1 w-10 rounded-full bg-white/25" aria-hidden="true" />
                    <ChevronUp size={14} className={cn('text-slate-500 transition-transform', sheetExpanded && 'rotate-180')} aria-hidden="true" />
                </button>
                {selectedStationId != null ? (
                    <>
                        <button type="button" onClick={() => selectStation(undefined)} className="mb-3 inline-flex items-center gap-1.5 rounded-md text-sm text-slate-400 transition-colors hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400">
                            <ArrowLeft size={14} aria-hidden="true" /> {t.overview.back}
                        </button>
                        <StationBoard
                            key={selectedStationId}
                            stationId={selectedStationId}
                            variant="panel"
                            headingRef={boardHeadingRef}
                            actions={
                                <Link href={`/stations/${selectedStationId}`} className="inline-flex items-center gap-1.5 text-xs font-medium text-blue-300 hover:text-blue-200">
                                    <Maximize2 size={13} aria-hidden="true" /> {t.overview.fullBoard}
                                </Link>
                            }
                        />
                    </>
                ) : connection != null ? (
                    <>
                        <button type="button" onClick={() => selectConnection(undefined)} className="mb-3 inline-flex items-center gap-1.5 rounded-md text-sm text-slate-400 transition-colors hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400">
                            <ArrowLeft size={14} aria-hidden="true" /> {t.overview.back}
                        </button>
                        <ConnectionResults key={connectionKey} from={connection.from} to={connection.to} headingRef={connectionHeadingRef} />
                    </>
                ) : (
                <>
                <div className="mb-5 flex items-start justify-between gap-3">
                    <div>
                        <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.18em] text-blue-300"><Signal size={14} /> {t.overview.eyebrow}</div>
                        <h1 id="map-home-title" className="text-xl font-semibold tracking-tight text-white">{t.overview.title}</h1>
                        <p className="mt-1 text-sm text-slate-400">{t.overview.subtitle}</p>
                    </div>
                    <Button variant="ghost" size="sm" onClick={refreshAll} disabled={isRefreshing} aria-label={retryLabel(isRefreshing, t)} title={retryLabel(isRefreshing, t)} className="mt-0.5 h-9 w-9 !px-0">
                        <RefreshCw size={16} className={isRefreshing ? 'animate-spin' : ''} />
                    </Button>
                </div>

                <section aria-label={t.overview.metrics} className="@container mb-5">
                    {overviewQuery.isLoading ? <div className="grid grid-cols-3 gap-3" aria-label={t.overview.loadingMetrics}><div className="h-12 animate-pulse rounded bg-white/5" /><div className="h-12 animate-pulse rounded bg-white/5" /><div className="h-12 animate-pulse rounded bg-white/5" /></div> : overviewQuery.isError ? <QueryMessage onRetry={() => overviewQuery.refetch()}>{t.overview.metricsError}</QueryMessage> : overviewQuery.data ? (
                        <div className="grid gap-2 rounded-xl border border-white/8 bg-black/15 p-3 @xs:grid-cols-[repeat(3,auto)]">
                            <Metric label={t.overview.running} value={overviewQuery.data.statistics.in_progress ?? '—'} tone="text-emerald-300" />
                            <Metric label={t.overview.avgDelay} value={overviewQuery.data.statistics.avg_delay_minutes == null ? '—' : `${overviewQuery.data.statistics.avg_delay_minutes.toFixed(2)} min`} tone="text-amber-300" />
                            <Metric label={t.overview.disruptions} value={overviewQuery.data.disruptions_active} tone={overviewQuery.data.disruptions_active > 0 ? 'text-red-300' : 'text-emerald-300'} />
                        </div>
                    ) : null}
                </section>

                <section aria-labelledby="live-trains-heading" className="border-t border-white/8 pt-4">
                    <div className="mb-1 flex items-center justify-between"><h2 id="live-trains-heading" className="text-sm font-semibold text-white">{t.overview.trainsHeading}</h2><Link href="/pociagi" className="text-xs font-medium text-blue-300 hover:text-blue-200">{t.overview.allTrains}</Link></div>
                    <DataFreshness lastUpdated={overviewQuery.data?.data_freshness.operations_last_updated} className="mb-2" />
                    {trainsQuery.isLoading ? <div className="flex justify-center py-5"><Spinner /></div> : trainsQuery.isError ? <QueryMessage onRetry={() => trainsQuery.refetch()}>{t.overview.trainsError}</QueryMessage> : topDelayedTrains.length ? <div>{topDelayedTrains.map((train) => <TrainRow key={train.operation_id} train={train} />)}</div> : <div className="flex items-center gap-2 py-4 text-sm text-slate-400"><CheckCircle2 size={17} className="text-emerald-400" /> {t.overview.noTrains}</div>}
                </section>

                <section aria-labelledby="disruptions-heading" className="mt-3 border-t border-white/8 pt-4">
                    <div className="mb-1 flex items-center justify-between"><h2 id="disruptions-heading" className="text-sm font-semibold text-white">{t.overview.disruptionsHeading}</h2><Link href="/utrudnienia" className="text-xs font-medium text-blue-300 hover:text-blue-200">{t.overview.allDisruptions}</Link></div>
                    {disruptionsQuery.isLoading ? <div className="flex justify-center py-5"><Spinner /></div> : disruptionsQuery.isError ? <QueryMessage onRetry={() => disruptionsQuery.refetch()}>{t.overview.disruptionsError}</QueryMessage> : disruptionsQuery.data?.data.length ? <div>{disruptionsQuery.data.data.map((disruption) => <DisruptionRow key={disruption.id} disruption={disruption} />)}</div> : <div className="flex items-center gap-2 py-4 text-sm text-slate-400"><CheckCircle2 size={17} className="text-emerald-400" /> {t.overview.noDisruptions}</div>}
                </section>
                <p className="mt-4 border-t border-white/8 pt-3 text-[11px] leading-relaxed text-slate-500">{t.overview.positionsNote}</p>
                </>
                )}
            </section>
        </div>
    )
}
