'use client'

import L from 'leaflet'
import { useEffect, useMemo, useState } from 'react'
import { GeoJSON, Marker, Pane, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import { STATION_LABEL_MIN_ZOOM } from '@/components/MapMarkers'
import { useI18n } from '@/lib/i18n/I18nProvider'

const POLAND_FILL_STYLE: L.PathOptions = {
    fillColor: '#10141f',
    fillOpacity: 1,
    color: '#64748b',
    weight: 1.5,
}

// Everything outside Poland is veiled over the railway tiles in the map background
// colour (see `.leaflet-container` in globals.css): foreign lines stay visible as dimmed
// background context (no train data exists for them), Polish ones stay the focus.
const OUTSIDE_POLAND_STYLE: L.PathOptions = {
    fillColor: '#1a1d27',
    fillOpacity: 0.6,
    color: '#64748b',
    weight: 1.5,
}

export type PolandFeature = GeoJSON.Feature<GeoJSON.MultiPolygon>

// World ring with every Polish land part (mainland + Baltic islands) cut out as a hole.
// Latitude is capped at ±85 (the Web Mercator limit).
function buildOutsideMask(poland: PolandFeature): GeoJSON.Feature<GeoJSON.Polygon> {
    const worldRing: GeoJSON.Position[] = [
        [-180, -85],
        [180, -85],
        [180, 85],
        [-180, 85],
        [-180, -85],
    ]
    const holes = poland.geometry.coordinates.map((polygon) => polygon[0])
    return {
        type: 'Feature',
        properties: {},
        geometry: { type: 'Polygon', coordinates: [worldRing, ...holes] },
    }
}

// Real-world track geometry from OpenRailwayMap (OSM data, CC-BY-SA). The tiles are
// transparent, so they overlay the dark Poland fill without needing a base map. Dimmed
// so the network reads as context and the markers stay the focal layer; outside Poland
// they are dimmed further by the outside mask.
const RAILWAY_TILES_URL = 'https://{s}.tiles.openrailwaymap.org/standard/{z}/{x}/{y}.png'

// The administrative map under the rails, both files fetched from public/:
// - voivodeships.geojson (OpenStreetMap, ODbL; built by scripts/build-voivodeships.mjs): the
//   borders between voivodeships and a point for each name. A border is a lilac dash-dot line,
//   as on printed administrative maps, on a faint band of the same colour: no track, station,
//   delay colour or national border looks like it.
// - geo-background.geojson (Natural Earth, public domain; built by
//   scripts/build-geo-background.mjs): city names, small and grey. Rank 1 is the voivodeship
//   seats and capitals; minor ones appear from CITY_MINOR_MIN_ZOOM.
// Voivodeship names are fainter than the city names, and larger only from
// VOIVODESHIP_NAMES_LARGE_MIN_ZOOM. They start at VOIVODESHIP_NAMES_MIN_ZOOM (below it, e.g.
// all of Poland on a phone, they don't fit) and, like the city names, give way to station
// labels from STATION_LABEL_MIN_ZOOM.
type Voivodeships = GeoJSON.FeatureCollection<GeoJSON.MultiLineString | GeoJSON.Point, { name?: string; name_en?: string }>
type Cities = GeoJSON.FeatureCollection<GeoJSON.Point, { rank: 1 | 2; name: string; name_en?: string }>
const BORDER_COLOR = '#a99fdb'
const BORDER_BAND_STYLE: L.PathOptions = { color: BORDER_COLOR, weight: 7, opacity: 0.16, lineJoin: 'round', lineCap: 'round' }
const BORDER_LINE_STYLE: L.PathOptions = { color: BORDER_COLOR, weight: 1.5, opacity: 0.9, dashArray: '9 3 2 3', lineJoin: 'round', lineCap: 'butt' }
const VOIVODESHIP_NAMES_MIN_ZOOM = 6
const VOIVODESHIP_NAMES_LARGE_MIN_ZOOM = 7
const CITY_MINOR_MIN_ZOOM = 7

interface PlaceLabel {
    name: string
    position: L.LatLngTuple
    icon: L.DivIcon
}

const escapeHtml = (text: string) => text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)

// A name styled by its class in globals.css, which also places it relative to the point.
function placeLabel(key: string, text: string, [lng, lat]: GeoJSON.Position, className: string): PlaceLabel {
    return {
        name: key,
        position: [lat, lng],
        icon: L.divIcon({ className, iconSize: [0, 0], html: `<span>${escapeHtml(text)}</span>` }),
    }
}

// Non-interactive voivodeship and city names in placeLabelsPane, in the interface language;
// all hidden at station-label zoom where station names take over.
function PlaceLabels({ voivodeships, cities }: { voivodeships: Voivodeships | null; cities: Cities | null }) {
    const map = useMap()
    const { lang } = useI18n()
    const [zoom, setZoom] = useState(() => map.getZoom())
    useMapEvents({ zoomend: () => setZoom(map.getZoom()) })
    const large = zoom >= VOIVODESHIP_NAMES_LARGE_MIN_ZOOM

    const voivodeshipLabels = useMemo<PlaceLabel[]>(
        () =>
            (voivodeships?.features ?? []).flatMap(({ geometry, properties: { name, name_en } }) =>
                geometry.type === 'Point' && name
                    ? [
                          placeLabel(
                              name,
                              (lang === 'en' && name_en) || name,
                              geometry.coordinates,
                              large ? 'voivodeship-label voivodeship-label--large' : 'voivodeship-label',
                          ),
                      ]
                    : [],
            ),
        [voivodeships, lang, large],
    )
    const cityLabels = useMemo(
        () =>
            (cities?.features ?? []).map(({ geometry, properties: { rank, name, name_en } }) => ({
                ...placeLabel(
                    name,
                    (lang === 'en' && name_en) || name,
                    geometry.coordinates,
                    rank === 1 ? 'city-label' : 'city-label city-label--minor',
                ),
                rank,
            })),
        [cities, lang],
    )

    if (zoom >= STATION_LABEL_MIN_ZOOM) return null
    return (
        <>
            {[
                ...(zoom >= VOIVODESHIP_NAMES_MIN_ZOOM ? voivodeshipLabels : []),
                ...cityLabels.filter((c) => c.rank === 1 || zoom >= CITY_MINOR_MIN_ZOOM),
            ].map((p) => (
                <Marker key={p.name} position={p.position} icon={p.icon} interactive={false} keyboard={false} pane="placeLabelsPane" />
            ))}
        </>
    )
}

// The background is decoration: a file that fails to load is just not drawn.
function useBackgroundFile<T>(url: string): T | null {
    const [data, setData] = useState<T | null>(null)
    useEffect(() => {
        fetch(url)
            .then((r) => {
                if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`)
                return r.json()
            })
            .then((json: T) => setData(json))
            .catch(() => {
                // fail silently
            })
    }, [url])
    return data
}

// Everything under the stations and trains; rendered inside the map's MapContainer.
export function MapBackground({ polandGeo }: { polandGeo?: PolandFeature }) {
    const { t } = useI18n()
    const voivodeships = useBackgroundFile<Voivodeships>('/voivodeships.geojson')
    const cities = useBackgroundFile<Cities>('/geo-background.geojson')
    const borders = useMemo(() => voivodeships?.features.find((f) => f.geometry.type === 'MultiLineString'), [voivodeships])

    const outsideMask = useMemo(() => (polandGeo ? buildOutsideMask(polandGeo) : null), [polandGeo])

    return (
        <>
            {polandGeo && (
                <GeoJSON
                    key="poland-shape"
                    data={polandGeo}
                    style={POLAND_FILL_STYLE}
                    interactive={false}
                />
            )}

            {/* Explicit panes pin the paint order: Poland fill (overlayPane, z 400) → voivodeship
                borders → voivodeship and city names → railway tiles → outside-Poland veil →
                station labels → selected-train veil → selected route → the canvas (clusters,
                stations, then trains) → cluster counts. The administrative map stays under
                the rails. */}
            <Pane name="voivodeshipsPane" style={{ zIndex: 405, pointerEvents: 'none' }}>
                {borders && (
                    <>
                        <GeoJSON data={borders} style={BORDER_BAND_STYLE} interactive={false} />
                        <GeoJSON data={borders} style={BORDER_LINE_STYLE} interactive={false} />
                    </>
                )}
            </Pane>

            <Pane name="placeLabelsPane" style={{ zIndex: 408, pointerEvents: 'none' }}>
                <PlaceLabels voivodeships={voivodeships} cities={cities} />
            </Pane>

            <Pane name="railwayPane" style={{ zIndex: 410 }}>
                <TileLayer
                    url={RAILWAY_TILES_URL}
                    attribution={t.map.attribution}
                    subdomains={['a', 'b', 'c']}
                    maxZoom={19}
                    opacity={0.4}
                />
            </Pane>

            <Pane name="outsideMaskPane" style={{ zIndex: 415 }}>
                {outsideMask && (
                    <GeoJSON
                        key="outside-poland-mask"
                        data={outsideMask}
                        style={OUTSIDE_POLAND_STYLE}
                        interactive={false}
                    />
                )}
            </Pane>
        </>
    )
}
