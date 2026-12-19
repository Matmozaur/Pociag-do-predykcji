'use client'

import L from 'leaflet'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { CircleMarker, Popup, Tooltip, useMap, useMapEvents } from 'react-leaflet'
import { TrainPopupContent, delayTone, type DelayTone } from '@/components/TrainPopup'
import type { MapStation, TrainMapPoint, TrainMapStop } from '@/lib/api'
import { SYMBOL_DARK, SYMBOL_RADIUS } from '@/lib/mapSymbols'
import type { RailIndex } from '@/lib/railSnap'
import { snapTrainPosition, useOverlapOffsets } from '@/lib/useRailSnap'
import { useStationClusters, type StationMapItem } from '@/lib/useStationClusters'

// Stations are background context under the trains: small, dimmed symbols in a
// muted sky tone that can't be mistaken for a train's delay colour.
const STATION_RADIUS = SYMBOL_RADIUS.station
const STATION_PATH_OPTIONS: L.PathOptions = {
    color: SYMBOL_DARK,
    weight: 2,
    opacity: 0.7,
    fillColor: '#7dd3fc',
    fillOpacity: 0.75,
}
// Zoomed out below the label zoom, ~3k stations overlap along every line, so draw them
// smaller and fainter there to keep the trains readable.
const OVERVIEW_STATION_RADIUS = 4.5
const OVERVIEW_STATION_PATH_OPTIONS: L.PathOptions = { ...STATION_PATH_OPTIONS, opacity: 0.45, fillOpacity: 0.5 }
// While a train is selected the stations recede with the rest of the map.
const DIMMED_STATION_PATH_OPTIONS: L.PathOptions = { ...STATION_PATH_OPTIONS, opacity: 0.2, fillOpacity: 0.2 }
const DIMMED_OVERVIEW_STATION_PATH_OPTIONS: L.PathOptions = { ...STATION_PATH_OPTIONS, opacity: 0.12, fillOpacity: 0.12 }
// Nearby stations merge into count bubbles: a deeper shade of the station sky tone, opaque
// enough for the number on top to read. The radius grows with the square root of the count.
const CLUSTER_MIN_RADIUS = 9
const CLUSTER_MAX_RADIUS = 26
const CLUSTER_BASE_RADIUS = 5
const CLUSTER_RADIUS_PER_SQRT_COUNT = 2.4
const CLUSTER_PATH_OPTIONS: L.PathOptions = {
    stroke: true,
    color: '#7dd3fc',
    weight: 1,
    opacity: 0.7,
    fillColor: '#0284c7',
    fillOpacity: 0.75,
}
const DIMMED_CLUSTER_PATH_OPTIONS: L.PathOptions = { ...CLUSTER_PATH_OPTIONS, opacity: 0.2, fillOpacity: 0.2 }
const CLUSTER_FLY_DURATION_S = 0.6
const clusterRadius = (count: number) =>
    Math.min(CLUSTER_MAX_RADIUS, Math.max(CLUSTER_MIN_RADIUS, CLUSTER_BASE_RADIUS + CLUSTER_RADIUS_PER_SQRT_COUNT * Math.sqrt(count)))

// Selected station: a light outline around a soft fill — clearly picked out, but no larger
// than a train and not amber (that's the 1–5 min delay colour). Still painted under
// the trains on the shared canvas, so trains keep their clicks.
const SELECTED_STATION_RADIUS = 7.5
const SELECTED_STATION_PATH_OPTIONS: L.PathOptions = {
    color: '#bae6fd',
    weight: 2,
    opacity: 0.9,
    fillColor: '#38bdf8',
    fillOpacity: 0.6,
}
// The same station while it sits inside a cluster: the soft outline vanishes on the bubble, so
// here it's the one station bigger than a train, opaque and cased like the trains. Fuchsia
// because the near-white count digits can land on it, which rules out a light fill.
const PINNED_STATION_RADIUS = 9
const PINNED_STATION_PATH_OPTIONS: L.PathOptions = {
    color: SYMBOL_DARK,
    weight: 3,
    opacity: 1,
    fillColor: '#c026d3',
    fillOpacity: 1,
}
const DIMMED_PINNED_STATION_PATH_OPTIONS: L.PathOptions = { ...PINNED_STATION_PATH_OPTIONS, opacity: 0.3, fillOpacity: 0.3 }

// Permanent station labels only from this zoom up — with ~3k stations they are
// unreadable (and slow, one DOM node each) on the country-wide view.
export const STATION_LABEL_MIN_ZOOM = 9

export const DELAY_COLORS: Record<DelayTone, string> = {
    onTime: '#22c55e',
    minor: '#f59e0b',
    major: '#ef4444',
    unknown: '#94a3b8',
}

// Pre-built style objects so react-leaflet only calls setStyle when a train's colour
// or confidence actually changes, not on every 5 s position tick.
// Dimmed: another train is selected, so this one fades into the background.
function buildTrainStyle(tone: DelayTone, lowConfidence: boolean, selected: boolean, dimmed: boolean): L.PathOptions {
    return {
        color: selected ? '#f8fafc' : SYMBOL_DARK,
        weight: selected ? 4 : 2,
        opacity: dimmed ? 0.25 : lowConfidence ? 0.45 : 1,
        fillColor: DELAY_COLORS[tone],
        fillOpacity: dimmed ? (lowConfidence ? 0.15 : 0.3) : lowConfidence ? 0.4 : 0.95,
    }
}
const SELECTED_TRAIN_RADIUS = 10
const TRAIN_STYLES = new Map<string, L.PathOptions>()
function trainStyle(tone: DelayTone, lowConfidence: boolean, selected: boolean, dimmed: boolean): L.PathOptions {
    const key = `${tone}:${lowConfidence}:${selected}:${dimmed}`
    let style = TRAIN_STYLES.get(key)
    if (!style) {
        style = buildTrainStyle(tone, lowConfidence, selected, dimmed)
        TRAIN_STYLES.set(key, style)
    }
    return style
}

function hasCoords(stop?: TrainMapStop): stop is TrainMapStop & { latitude: number; longitude: number } {
    return stop?.latitude != null && stop.longitude != null
}

// Wall-clock share (0–1, clamped) of an en-route train's run between its stops, or null
// whenever the segment can't be interpolated.
function segmentFraction(train: TrainMapPoint, now: number): number | null {
    const { previous_stop: prev, next_stop: next } = train
    if (train.phase !== 'en_route' || !hasCoords(prev) || !hasCoords(next)) return null
    const start = Date.parse(prev.time)
    const end = Date.parse(next.time)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null
    return Math.min(1, Math.max(0, (now - start) / (end - start)))
}

// Linear interpolation between the segment's stops at fraction f. Falls back to the
// server position whenever the segment can't be lerped.
function estimatePosition(train: TrainMapPoint, f: number | null): [number, number] {
    const { previous_stop: prev, next_stop: next } = train
    if (f == null || !hasCoords(prev) || !hasCoords(next)) return [train.latitude, train.longitude]
    return [prev.latitude + (next.latitude - prev.latitude) * f, prev.longitude + (next.longitude - prev.longitude) * f]
}

interface StationMarkerProps {
    station: MapStation
    selected: boolean
    pinned: boolean
    labelled: boolean
    overview: boolean
    dimmed: boolean
    renderer: L.Renderer
    onSelect: (station: MapStation) => void
}

const StationMarker = memo(function StationMarker({ station, selected, pinned, labelled, overview, dimmed, renderer, onSelect }: StationMarkerProps) {
    const center = useMemo<L.LatLngTuple>(() => [station.latitude, station.longitude], [station.latitude, station.longitude])
    const eventHandlers = useMemo(() => ({ click: () => onSelect(station) }), [onSelect, station])
    const markerRef = useRef<L.CircleMarker>(null)
    // Stations mount on zoom changes, after the trains: canvas paint and hit-test order is add
    // order, so without this they would cover the trains and steal their clicks.
    useEffect(() => {
        markerRef.current?.bringToBack()
    }, [])
    return (
        <CircleMarker
            ref={markerRef}
            center={center}
            symbol="station"
            radius={pinned ? PINNED_STATION_RADIUS : selected ? SELECTED_STATION_RADIUS : overview ? OVERVIEW_STATION_RADIUS : STATION_RADIUS}
            renderer={renderer}
            pathOptions={
                pinned
                    ? dimmed
                        ? DIMMED_PINNED_STATION_PATH_OPTIONS
                        : PINNED_STATION_PATH_OPTIONS
                    : selected
                      ? SELECTED_STATION_PATH_OPTIONS
                      : dimmed
                        ? overview
                            ? DIMMED_OVERVIEW_STATION_PATH_OPTIONS
                            : DIMMED_STATION_PATH_OPTIONS
                        : overview
                          ? OVERVIEW_STATION_PATH_OPTIONS
                          : STATION_PATH_OPTIONS
            }
            eventHandlers={eventHandlers}
        >
            {labelled ? (
                <Tooltip
                    key="label"
                    direction="top"
                    offset={[0, -4]}
                    opacity={1}
                    permanent
                    pane="stationLabelsPane"
                    className="station-label-tooltip"
                >
                    <span className="font-semibold">{station.name}</span>
                </Tooltip>
            ) : (
                <Tooltip key="hover" direction="top" offset={[0, -4]} opacity={1} className="station-label-tooltip">
                    <span className="font-semibold">{station.name}</span>
                </Tooltip>
            )}
        </CircleMarker>
    )
})

interface ClusterMarkerProps {
    latitude: number
    longitude: number
    count: number
    expansionZoom: number
    // Near the viewport. Each count is a DOM node that Leaflet repositions on every frame of a
    // flight, so off-screen ones would make zooming stutter.
    countShown: boolean
    dimmed: boolean
    renderer: L.Renderer
    // Returns the matching unregister function.
    onMount: (marker: L.CircleMarker) => () => void
}

const ClusterMarker = memo(function ClusterMarker({ latitude, longitude, count, expansionZoom, countShown, dimmed, renderer, onMount }: ClusterMarkerProps) {
    const map = useMap()
    const markerRef = useRef<L.CircleMarker>(null)
    const center = useMemo<L.LatLngTuple>(() => [latitude, longitude], [latitude, longitude])
    const eventHandlers = useMemo(
        () => ({ click: () => map.flyTo(center, expansionZoom, { duration: CLUSTER_FLY_DURATION_S }) }),
        [map, center, expansionZoom],
    )
    // Same reason as StationMarker; StationsLayer then sends clusters below the stations too.
    useEffect(() => {
        const marker = markerRef.current
        if (!marker) return
        marker.bringToBack()
        return onMount(marker)
    }, [onMount])
    return (
        <CircleMarker
            ref={markerRef}
            center={center}
            radius={clusterRadius(count)}
            renderer={renderer}
            pathOptions={dimmed ? DIMMED_CLUSTER_PATH_OPTIONS : CLUSTER_PATH_OPTIONS}
            eventHandlers={eventHandlers}
        >
            {/* Keyed because react-leaflet doesn't update a tooltip's class. In its own pane above
                the canvas: stationLabelsPane is under it, so the circle would cover the number. */}
            {countShown && (
                <Tooltip
                    key={dimmed ? 'dimmed' : 'normal'}
                    direction="center"
                    offset={[0, 0]}
                    opacity={1}
                    permanent
                    pane="clusterCountsPane"
                    className={dimmed ? 'station-cluster-count station-cluster-count--dimmed' : 'station-cluster-count'}
                >
                    {count}
                </Tooltip>
            )}
        </CircleMarker>
    )
})

interface StationsLayerProps {
    stations: MapStation[]
    selectedStationId?: number
    dimmed: boolean
    renderer: L.Renderer
    onStationSelect?: (station: MapStation) => void
}

export function StationsLayer({ stations, selectedStationId, dimmed, renderer, onStationSelect }: StationsLayerProps) {
    const map = useMap()
    const [view, setView] = useState(() => ({ zoom: map.getZoom(), bounds: map.getBounds().pad(0.2) }))
    useMapEvents({
        moveend: () => setView({ zoom: map.getZoom(), bounds: map.getBounds().pad(0.2) }),
    })

    // Keep the click handler stable so memoised markers don't re-render when the
    // parent passes a fresh callback.
    const onSelectRef = useRef(onStationSelect)
    useEffect(() => {
        onSelectRef.current = onStationSelect
    }, [onStationSelect])
    const handleSelect = useCallback((station: MapStation) => onSelectRef.current?.(station), [])

    const items = useStationClusters(stations, view.zoom)
    // The selected station is always its own symbol, even while it sits in a cluster. Appended to
    // the same list under the same key, so it doesn't remount going in and out of a cluster.
    const drawnItems = useMemo<StationMapItem[]>(() => {
        if (selectedStationId == null) return items
        if (items.some((item) => item.kind === 'station' && item.station.external_id === selectedStationId)) return items
        const selected = stations.find((station) => station.external_id === selectedStationId)
        return selected ? [...items, { kind: 'station', station: selected }] : items
    }, [items, stations, selectedStationId])

    const clusterMarkers = useRef(new Set<L.CircleMarker>())
    const registerClusterMarker = useCallback((marker: L.CircleMarker) => {
        const markers = clusterMarkers.current
        markers.add(marker)
        return () => {
            markers.delete(marker)
        }
    }, [])
    // Runs after the markers' own mount effects, which have just sent new stations (and a newly
    // pinned selected one) below the clusters. Final order: clusters, stations, trains.
    useEffect(() => {
        clusterMarkers.current.forEach((marker) => marker.bringToBack())
    }, [items, selectedStationId])

    const showLabels = view.zoom >= STATION_LABEL_MIN_ZOOM
    return (
        <>
            {drawnItems.map((item) =>
                item.kind === 'cluster' ? (
                    <ClusterMarker
                        key={`c${item.id}`}
                        latitude={item.latitude}
                        longitude={item.longitude}
                        count={item.count}
                        expansionZoom={item.expansionZoom}
                        countShown={view.bounds.contains([item.latitude, item.longitude])}
                        dimmed={dimmed}
                        renderer={renderer}
                        onMount={registerClusterMarker}
                    />
                ) : (
                    <StationMarker
                        key={`s${item.station.external_id}`}
                        station={item.station}
                        selected={item.station.external_id === selectedStationId}
                        pinned={drawnItems !== items && item.station.external_id === selectedStationId}
                        labelled={showLabels && view.bounds.contains([item.station.latitude, item.station.longitude])}
                        overview={!showLabels}
                        dimmed={dimmed}
                        renderer={renderer}
                        onSelect={handleSelect}
                    />
                ),
            )}
        </>
    )
}

// Keep auto-panned popups clear of the overlays drawn over the map: the operations panel
// (left on desktop, bottom sheet on mobile), the search bar (top) and the layers panel
// (top right).
function popupPanPadding(): { topLeft: L.PointTuple; bottomRight: L.PointTuple } {
    if (window.innerWidth >= 768) return { topLeft: [430, 76], bottomRight: [260, 24] }
    return { topLeft: [12, 72], bottomRight: [12, Math.round(window.innerHeight * 0.5)] }
}

interface TrainMarkerProps {
    train: TrainMapPoint
    latitude: number
    longitude: number
    dataAsOf?: string
    renderer: L.Renderer
    // Another train is selected (its popup is open).
    dimmed: boolean
    // Set only on the train picked in search (undefined for every other marker, so memo holds).
    focusNonce?: number
    onFocusHandled: (nonce: number) => void
    onOpenChange: (operationId: number, open: boolean) => void
}

const TrainMarker = memo(function TrainMarker({
    train,
    latitude,
    longitude,
    dataAsOf,
    renderer,
    dimmed,
    focusNonce,
    onFocusHandled,
    onOpenChange,
}: TrainMarkerProps) {
    const map = useMap()
    const markerRef = useRef<L.CircleMarker>(null)
    const [open, setOpen] = useState(false)
    const center = useMemo<L.LatLngTuple>(() => [latitude, longitude], [latitude, longitude])
    const padding = useMemo(popupPanPadding, [])
    const operationId = train.operation_id
    const eventHandlers = useMemo(
        () => ({
            popupopen: () => {
                setOpen(true)
                onOpenChange(operationId, true)
            },
            popupclose: () => {
                setOpen(false)
                onOpenChange(operationId, false)
            },
        }),
        [onOpenChange, operationId],
    )

    // Draw the selected train over the others on the shared canvas; if the marker goes away
    // with its popup open (refetch without it, trains layer hidden), drop the selection too.
    useEffect(() => {
        if (!open) return
        markerRef.current?.bringToFront()
        return () => onOpenChange(operationId, false)
    }, [open, onOpenChange, operationId])

    // Fly to the train's drawn position and open its popup once the flight ends. Keyed on
    // the nonce alone so interpolation ticks don't re-fly; the nonce is marked handled only
    // after the popup opens, so a remount mid-flight simply starts over.
    useEffect(() => {
        const marker = markerRef.current
        if (focusNonce == null || !marker) return
        const onMoveEnd = () => {
            marker.openPopup()
            onFocusHandled(focusNonce)
        }
        // flyTo first: it synchronously stops any running pan, which fires its own moveend.
        map.flyTo(marker.getLatLng(), Math.max(map.getZoom(), 10), { duration: 0.8 })
        map.once('moveend', onMoveEnd)
        return () => {
            map.off('moveend', onMoveEnd)
        }
    }, [focusNonce, map, onFocusHandled])

    return (
        <CircleMarker
            ref={markerRef}
            center={center}
            symbol="train"
            radius={open ? SELECTED_TRAIN_RADIUS : SYMBOL_RADIUS.train}
            renderer={renderer}
            pathOptions={trainStyle(delayTone(train.delay_minutes), train.confidence === 'low', open, dimmed)}
            eventHandlers={eventHandlers}
        >
            {/* Explicit pane: a Popup otherwise inherits trainsPane and the canvas symbols paint over it. */}
            <Popup
                pane="popupPane"
                // Above the train: at Leaflet's default offset the tip covers its windscreen.
                offset={[0, -4]}
                minWidth={240}
                maxWidth={280}
                autoPanPaddingTopLeft={padding.topLeft}
                autoPanPaddingBottomRight={padding.bottomRight}
            >
                <TrainPopupContent train={train} dataAsOf={dataAsOf} />
            </Popup>
        </CircleMarker>
    )
})

interface TrainsLayerProps {
    trains: TrainMapPoint[]
    dataAsOf?: string
    now: number | null
    railIndex: RailIndex | null
    renderer: L.Renderer
    selectedTrainId?: number
    focus?: { id: number; nonce: number }
    onFocusHandled: (nonce: number) => void
    onTrainOpenChange: (operationId: number, open: boolean) => void
}

export function TrainsLayer({
    trains,
    dataAsOf,
    now,
    railIndex,
    renderer,
    selectedTrainId,
    focus,
    onFocusHandled,
    onTrainOpenChange,
}: TrainsLayerProps) {
    // The single place each train's drawn position is decided: place it along the railway
    // route between its stops (or snap onto the nearest line), then slide trains that would
    // overlap on screen apart along their tracks.
    const points = useMemo(
        () =>
            trains.map((train) => {
                const fraction = now == null ? null : segmentFraction(train, now)
                const { position, bearing, track } = snapTrainPosition(railIndex, train, estimatePosition(train, fraction), fraction)
                return { id: train.operation_id, latitude: position[0], longitude: position[1], bearing, track }
            }),
        [trains, now, railIndex],
    )
    const spread = useOverlapOffsets(points)
    return (
        <>
            {trains.map((train, i) => {
                const [latitude, longitude] = spread.get(train.operation_id) ?? [points[i].latitude, points[i].longitude]
                return (
                    <TrainMarker
                        key={train.operation_id}
                        train={train}
                        latitude={latitude}
                        longitude={longitude}
                        dataAsOf={dataAsOf}
                        renderer={renderer}
                        dimmed={selectedTrainId != null && selectedTrainId !== train.operation_id}
                        focusNonce={focus?.id === train.operation_id ? focus.nonce : undefined}
                        onFocusHandled={onFocusHandled}
                        onOpenChange={onTrainOpenChange}
                    />
                )
            })}
        </>
    )
}
