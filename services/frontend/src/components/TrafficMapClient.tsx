'use client'

import 'leaflet/dist/leaflet.css'
import L from 'leaflet'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown } from 'lucide-react'
import { MapContainer, Pane, Polyline, Rectangle, ZoomControl, useMap, useMapEvents } from 'react-leaflet'
import { MapBackground, type PolandFeature } from '@/components/MapBackground'
import { DELAY_COLORS, StationsLayer, TrainsLayer } from '@/components/MapMarkers'
import { formatClock, type DelayTone } from '@/components/TrainPopup'
import { api, type MapStation } from '@/lib/api'
import { useI18n } from '@/lib/i18n/I18nProvider'
import { MapSymbolIcon, symbolCanvas } from '@/lib/mapSymbols'
import { useRailIndex } from '@/lib/useRailSnap'
import { useTrainRoute } from '@/lib/useTrainRoute'
import { Spinner, cn } from '@/lib/ui'

// Padded bounding box around Poland — the initial view is fitted to it.
const POLAND_VIEW_BOUNDS: L.LatLngBoundsExpression = [
    [48.85, 13.85],
    [54.98, 24.4],
]
// Panning is locked to roughly Central Europe: enough to follow lines across the border
// into the neighbouring networks, without scrolling out into an empty void.
const MAX_BOUNDS = L.latLngBounds([
    [45, 5],
    [58, 32],
])

// Selected train: everything but the train and its whole route goes behind a veil in the
// map background colour, and the route is drawn as a light line on a dark casing — neither
// a delay colour nor the sky blue of the station symbols. The veil covers the whole world so
// no edge shows at minimum zoom.
const SELECTION_VEIL_BOUNDS = L.latLngBounds([
    [-85, -180],
    [85, 180],
])
const SELECTION_VEIL_STYLE: L.PathOptions = { stroke: false, fillColor: '#12151e', fillOpacity: 0.55 }
const ROUTE_CASING_STYLE: L.PathOptions = { color: '#0a0c14', weight: 7, opacity: 0.85, lineJoin: 'round', lineCap: 'round' }
const ROUTE_LINE_STYLE: L.PathOptions = { color: '#f1f5f9', weight: 3.5, opacity: 0.95, lineJoin: 'round', lineCap: 'round' }

const TRAINS_REFETCH_MS = 30_000
const TRAINS_STALE_MS = 20_000
// How often en-route trains are re-interpolated client-side between polls.
const TRAIN_TICK_MS = 5_000

const LEGEND: DelayTone[] = ['onTime', 'minor', 'major', 'unknown']

// Pans (without changing zoom) to the selected station whenever the selection changes.
function PanToStation({ station }: { station?: MapStation }) {
    const map = useMap()
    useEffect(() => {
        if (station) map.panTo([station.latitude, station.longitude], { animate: true })
    }, [map, station])
    return null
}

// Leaflet hard-codes the accessible name of a popup's close button, so it is set on every open
// and, for a popup that is already open, when the language changes.
function PopupCloseLabel({ label }: { label: string }) {
    const map = useMapEvents({ popupopen: (e) => setCloseLabel(e.popup.getElement(), label) })
    useEffect(() => setCloseLabel(map.getPane('popupPane'), label), [map, label])
    return null
}

function setCloseLabel(root: HTMLElement | undefined, label: string) {
    root?.querySelector('.leaflet-popup-close-button')?.setAttribute('aria-label', label)
}

function MapLoadError({ children, onRetry }: { children: React.ReactNode; onRetry: () => void }) {
    const { t } = useI18n()
    return (
        <div role="alert" className="text-slate-300">
            <p>{children}</p>
            <button
                type="button"
                onClick={onRetry}
                className="mt-1 font-semibold text-red-300 underline underline-offset-4 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
            >
                {t.common.retry}
            </button>
        </div>
    )
}

function LayerToggle({
    pressed,
    onToggle,
    icon,
    children,
}: {
    pressed: boolean
    onToggle: () => void
    icon: React.ReactNode
    children: React.ReactNode
}) {
    return (
        <button
            type="button"
            aria-pressed={pressed}
            onClick={onToggle}
            className={cn(
                'inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400',
                pressed ? 'bg-white/10 text-white' : 'text-slate-500 hover:text-slate-200',
            )}
        >
            {icon}
            {children}
        </button>
    )
}

interface TrafficMapClientProps {
    selectedStationId?: number
    onStationSelect?: (station: MapStation) => void
    // Train picked in search; a new nonce re-focuses even when the same train is picked again.
    focusedTrain?: { id: number; nonce: number }
}

export function TrafficMapClient({ selectedStationId, onStationSelect, focusedTrain }: TrafficMapClientProps = {}) {
    const { t } = useI18n()
    const [showStations, setShowStations] = useState(true)
    const [showTrains, setShowTrains] = useState(true)
    // Below md the legend is folded by default so the layers card covers less of a small map.
    const [legendOpen, setLegendOpen] = useState(false)

    // One canvas for both stations and trains: a Leaflet canvas swallows pointer events
    // for everything underneath it, so two stacked canvases would leave the lower layer
    // unclickable. It lives in trainsPane (above stationsPane); trains are drawn last, as
    // station and cluster markers send themselves to the back when they mount.
    const pointsRenderer = useMemo(() => symbolCanvas({ pane: 'trainsPane', padding: 0.5, tolerance: 4 }), [])

    const stationsQuery = useQuery({
        queryKey: ['mapStations'],
        queryFn: api.getMapStations,
        staleTime: 60 * 60 * 1000,
    })
    const stationsData = stationsQuery.data

    const trainsQuery = useQuery({
        queryKey: ['mapTrains'],
        queryFn: () => api.getMapTrains(),
        refetchInterval: TRAINS_REFETCH_MS,
        staleTime: TRAINS_STALE_MS,
        enabled: showTrains,
    })
    const trainsData = trainsQuery.data

    // Interpolation clock. A tick older than the latest response is ignored, so fresh
    // data is placed as of its fetch time until the next tick moves it on — still along
    // the railway route, so trains don't jump off their line after every refetch.
    const [tick, setTick] = useState<number | null>(null)
    useEffect(() => {
        if (!showTrains) return
        const id = window.setInterval(() => setTick(Date.now()), TRAIN_TICK_MS)
        return () => window.clearInterval(id)
    }, [showTrains])
    const now = tick != null && tick > trainsQuery.dataUpdatedAt ? tick : trainsQuery.dataUpdatedAt || null
    // Railway line geometry for snapping; only fetched once trains are shown.
    const railIndex = useRailIndex(showTrains)

    // The train whose popup is open. Opening popup B closes popup A first, so a close only
    // clears the selection when it is still the closing train's.
    const [selectedTrainId, setSelectedTrainId] = useState<number | undefined>(undefined)
    const handleTrainOpenChange = useCallback((operationId: number, open: boolean) => {
        setSelectedTrainId((current) => (open ? operationId : current === operationId ? undefined : current))
    }, [])

    // A train picked in search turns the trains layer back on; the focus stays pending until
    // its marker has flown there (handles the trains still loading), and is then dropped so
    // a TrainsLayer remount doesn't fly to it again.
    const [handledFocusNonce, setHandledFocusNonce] = useState<number | null>(null)
    const focusNonce = focusedTrain?.nonce
    useEffect(() => {
        if (focusNonce != null) setShowTrains(true)
    }, [focusNonce])
    const focusUnhandled = focusedTrain != null && focusedTrain.nonce !== handledFocusNonce
    const focusInData = focusedTrain != null && !!trainsData?.trains.some((t) => t.operation_id === focusedTrain.id)
    const pendingFocus = focusUnhandled && focusInData ? focusedTrain : undefined
    // Fresh data without the picked train drops the focus, so a later refetch that brings the
    // train back doesn't fly the map unprompted.
    const dropFocus = focusUnhandled && trainsData != null && !trainsQuery.isFetching && !focusInData
    useEffect(() => {
        if (dropFocus && focusNonce != null) setHandledFocusNonce(focusNonce)
    }, [dropFocus, focusNonce])

    const borderQuery = useQuery({
        queryKey: ['polandBorder'],
        queryFn: () =>
            fetch('/poland-border.geojson').then((r) => {
                if (!r.ok) throw new Error(`poland border: HTTP ${r.status}`)
                return r.json() as Promise<PolandFeature>
            }),
        staleTime: Infinity,
    })
    const polandGeo = borderQuery.data

    const selectedStation = stationsData?.stations.find((s) => s.external_id === selectedStationId)
    const selectedRoute = useTrainRoute(selectedTrainId, stationsData?.stations, railIndex)
    const trainSelected = selectedTrainId != null
    const stationsDrawn = showStations && stationsData != null

    const trainCount = trainsData?.trains.length ?? 0
    const unpositioned = trainsData?.unpositioned_count ?? 0

    return (
        <div className="relative h-full w-full">
            <MapContainer
                bounds={POLAND_VIEW_BOUNDS}
                maxBounds={MAX_BOUNDS}
                maxBoundsViscosity={1.0}
                minZoom={5}
                maxZoom={19}
                worldCopyJump={false}
                style={{ width: '100%', height: '100%' }}
                zoomControl={false}
            >
                <MapBackground polandGeo={polandGeo} />

                <Pane name="stationsPane" style={{ zIndex: 420 }}>
                    {stationsDrawn && (
                        <StationsLayer
                            stations={stationsData.stations}
                            selectedStationId={selectedStationId}
                            dimmed={trainSelected}
                            renderer={pointsRenderer}
                            onStationSelect={onStationSelect}
                        />
                    )}
                </Pane>

                {/* Permanent station labels sit under the trains (the default tooltip pane is z 650). */}
                <Pane name="stationLabelsPane" style={{ zIndex: 425 }} />

                {/* Stations and other trains share the canvas above, so they are dimmed
                    through their own styles instead. */}
                <Pane name="selectionVeilPane" style={{ zIndex: 426, pointerEvents: 'none' }}>
                    {trainSelected && (
                        <Rectangle bounds={SELECTION_VEIL_BOUNDS} pathOptions={SELECTION_VEIL_STYLE} interactive={false} />
                    )}
                </Pane>

                <Pane name="selectedRoutePane" style={{ zIndex: 428, pointerEvents: 'none' }}>
                    {trainSelected && selectedRoute && (
                        <>
                            <Polyline positions={selectedRoute} pathOptions={ROUTE_CASING_STYLE} interactive={false} />
                            <Polyline positions={selectedRoute} pathOptions={ROUTE_LINE_STYLE} interactive={false} />
                        </>
                    )}
                </Pane>

                <Pane name="trainsPane" style={{ zIndex: 430 }}>
                    {showTrains && trainsData && (
                        // Remount when stations (re)appear so trains are re-added to the
                        // shared canvas after them and stay drawn — and clickable — on top.
                        <TrainsLayer
                            key={stationsDrawn ? 'over-stations' : 'alone'}
                            trains={trainsData.trains}
                            dataAsOf={trainsData.data_as_of}
                            now={now}
                            railIndex={railIndex}
                            renderer={pointsRenderer}
                            selectedTrainId={selectedTrainId}
                            focus={pendingFocus}
                            onFocusHandled={setHandledFocusNonce}
                            onTrainOpenChange={handleTrainOpenChange}
                        />
                    )}
                </Pane>
                {/* Numbers on the canvas's cluster circles; clicks pass through to the canvas. */}
                <Pane name="clusterCountsPane" style={{ zIndex: 431, pointerEvents: 'none' }} />
                <PanToStation station={selectedStation} />
                {/* Leaflet reads the titles only when the control is created, hence the key. */}
                <ZoomControl key={t.map.zoomIn} position="topleft" zoomInTitle={t.map.zoomIn} zoomOutTitle={t.map.zoomOut} />
                <PopupCloseLabel label={t.map.closePopup} />
            </MapContainer>

            <div className="absolute right-3 top-[4.25rem] z-[450] w-48 rounded-xl border border-white/10 bg-[#121622]/90 p-2.5 text-xs text-slate-300 shadow-lg shadow-black/30 backdrop-blur md:right-4 md:w-56 xl:top-4">
                <div role="group" aria-label={t.map.layers} className="grid grid-cols-2 gap-1 rounded-lg bg-black/25 p-1">
                    <LayerToggle pressed={showStations} onToggle={() => setShowStations((v) => !v)} icon={<MapSymbolIcon symbol="station" className="flex-none" />}>
                        {t.map.stations}
                    </LayerToggle>
                    <LayerToggle pressed={showTrains} onToggle={() => setShowTrains((v) => !v)} icon={<MapSymbolIcon symbol="train" className="flex-none" />}>
                        {t.map.trains}
                    </LayerToggle>
                </div>

                {showStations && stationsData == null && (
                    <div className="mt-2.5 px-1" aria-live="polite">
                        {stationsQuery.isPending || stationsQuery.isFetching ? (
                            <div className="flex items-center gap-2 text-slate-400">
                                <Spinner className="h-3.5 w-3.5" /> {t.map.loadingStations}
                            </div>
                        ) : (
                            <MapLoadError onRetry={() => void stationsQuery.refetch()}>{t.map.stationsError}</MapLoadError>
                        )}
                    </div>
                )}

                {showTrains && (
                    <div className="mt-2.5 px-1" aria-live="polite">
                        {trainsQuery.isPending ? (
                            <div className="flex items-center gap-2 text-slate-400">
                                <Spinner className="h-3.5 w-3.5" /> {t.map.loadingTrains}
                            </div>
                        ) : trainsData == null ? (
                            <div role="alert" className="text-slate-300">
                                <p>{t.map.trainsError}</p>
                                <button
                                    type="button"
                                    onClick={() => void trainsQuery.refetch()}
                                    className="mt-1 font-semibold text-red-300 underline underline-offset-4 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                                >
                                    {t.common.retry}
                                </button>
                            </div>
                        ) : (
                            <>
                                <p className="font-medium tabular-nums text-slate-200">
                                    {t.map.trainCount(trainCount, unpositioned)}
                                </p>
                                <p className="mt-0.5 text-[11px] text-slate-500">
                                    {t.map.dataFrom(formatClock(trainsData.data_as_of))}
                                    {trainsQuery.isError && <span className="text-amber-300"> · {t.map.refreshFailed}</span>}
                                </p>
                                <button
                                    type="button"
                                    onClick={() => setLegendOpen((v) => !v)}
                                    aria-expanded={legendOpen}
                                    aria-controls="map-delay-legend"
                                    className="-mx-1 mt-1.5 flex min-h-8 w-[calc(100%+0.5rem)] items-center justify-between rounded-md px-1 text-[11px] font-medium text-slate-400 transition-colors hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 md:hidden"
                                >
                                    {t.map.legendToggle}
                                    <ChevronDown size={14} className={cn('transition-transform', legendOpen && 'rotate-180')} aria-hidden="true" />
                                </button>
                                <ul id="map-delay-legend" aria-label={t.map.legendLabel} className={cn(legendOpen ? 'grid' : 'hidden', 'mt-2 grid-cols-2 gap-x-2 gap-y-1 border-t border-white/8 pt-2 text-[11px] text-slate-400 md:grid')}>
                                    {LEGEND.map((tone) => (
                                        <li key={tone} className="flex items-center gap-1.5">
                                            <MapSymbolIcon symbol="train" className="flex-none" style={{ color: DELAY_COLORS[tone] }} />
                                            {t.map.legend[tone]}
                                        </li>
                                    ))}
                                    <li className="col-span-2 flex items-center gap-1.5">
                                        <MapSymbolIcon symbol="train" className="flex-none opacity-40" style={{ color: DELAY_COLORS.onTime }} />
                                        {t.map.approximatePosition}
                                    </li>
                                </ul>
                            </>
                        )}
                    </div>
                )}

                {borderQuery.isError && !borderQuery.isFetching && (
                    <div className="mt-2.5 px-1">
                        <MapLoadError onRetry={() => void borderQuery.refetch()}>{t.map.borderError}</MapLoadError>
                    </div>
                )}

                <p className={cn(legendOpen ? 'flex' : 'hidden', 'mt-2.5 items-center gap-1.5 border-t border-white/8 px-1 pt-2 text-[11px] text-slate-500 md:flex')}>
                    <span aria-hidden="true" className="h-0.5 w-2.5 flex-none rounded-full bg-slate-500/60" />
                    {t.map.foreignLines}
                </p>
            </div>
        </div>
    )
}
