// Generates public/voivodeships.geojson — the voivodeship borders and names the /mapa page
// draws under the railway network (see MapBackground in src/components/MapBackground.tsx).
//
// Data: OpenStreetMap via the Overpass API (boundary=administrative, admin_level=4 relations
// in Poland). © OpenStreetMap contributors, licensed under the ODbL
// (https://www.openstreetmap.org/copyright) — keep the OSM attribution on the map.
//
// Rerun only when the voivodeships change, or to move a label; the output is committed. From
// services/frontend/ (Node >= 18, no dependencies):
//
//     node scripts/build-voivodeships.mjs [toleranceMeters=50]
//
// Only the borders between two voivodeships are kept, each drawn once: the national border
// and the coast come from public/poland-border.geojson, which also clips the lines to land
// (one of them crosses the Vistula Lagoon). The ways are joined into lines that run from
// junction to junction (or to the national border), simplified with Douglas–Peucker in a
// local equirectangular projection and rounded to 4 decimals (~10 m). Line ends are never
// simplified away, so the three borders of a junction meet at identical coordinates.
//
// Output: one MultiLineString with every border, then one Point per voivodeship (where its
// name is centred) with `name` (Polish) and `name_en`.
//
// Set OVERPASS_CACHE=<path> to reuse a saved Overpass response (written on first run).

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const ENDPOINTS = [
    'https://overpass-api.de/api/interpreter',
    'https://overpass.kumi.systems/api/interpreter',
    'https://maps.mail.ru/osm/tools/overpass/api/interpreter',
]
const USER_AGENT = 'voivodeships-generator (one-off build script)'
const PUBLIC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'public')
const LAND_FILE = join(PUBLIC_DIR, 'poland-border.geojson')
const OUT_FILE = join(PUBLIC_DIR, 'voivodeships.geojson')
const TOLERANCE_M = Number(process.argv[2] ?? 50)

const QUERY = `
[out:json][timeout:100];
area["ISO3166-1"="PL"][admin_level=2]->.pl;
rel(area.pl)["boundary"="administrative"]["admin_level"="4"];
out geom;
`

// Keyed by the OSM name without "województwo". The English names are the ones Wikipedia uses
// (OSM's name:en has unusual ones such as "Holy Cross"). `label` is where the name is centred:
// picked so that at zoom 6–8, in both languages, it stays clear of the city names from
// geo-background.geojson and of most station clusters, which are painted over it.
const VOIVODESHIPS = {
    dolnośląskie: { en: 'Lower Silesian', label: [16.86, 51.39] },
    'kujawsko-pomorskie': { en: 'Kuyavian–Pomeranian', label: [18.78, 52.67] },
    lubelskie: { en: 'Lublin', label: [22.94, 51.69] },
    lubuskie: { en: 'Lubusz', label: [15.37, 51.74] },
    łódzkie: { en: 'Łódź', label: [19.43, 51.32] },
    małopolskie: { en: 'Lesser Poland', label: [20.46, 49.74] },
    mazowieckie: { en: 'Masovian', label: [20.78, 52.81] },
    opolskie: { en: 'Opole', label: [17.66, 50.44] },
    podkarpackie: { en: 'Podkarpackie', label: [22.22, 49.6] },
    podlaskie: { en: 'Podlaskie', label: [22.67, 53.48] },
    pomorskie: { en: 'Pomeranian', label: [17.74, 53.99] },
    śląskie: { en: 'Silesian', label: [19.33, 50.6] },
    świętokrzyskie: { en: 'Świętokrzyskie', label: [20.9, 50.55] },
    'warmińsko-mazurskie': { en: 'Warmian–Masurian', label: [21.89, 54.15] },
    wielkopolskie: { en: 'Greater Poland', label: [18.1, 52.09] },
    zachodniopomorskie: { en: 'West Pomeranian', label: [15.48, 53.75] },
}

const EARTH_RADIUS_M = 6_371_000
const DEG = Math.PI / 180

// The public servers answer 502/504 "at capacity" when busy and ask clients to retry with
// exponential backoff, so each endpoint gets a few attempts (10 s, 20 s, 40 s, …).
const ATTEMPTS_PER_ENDPOINT = 5

async function fetchOverpass() {
    for (const url of ENDPOINTS) {
        for (let attempt = 1; attempt <= ATTEMPTS_PER_ENDPOINT; attempt++) {
            try {
                console.log(`Querying ${url} (attempt ${attempt}) …`)
                const res = await fetch(url, {
                    method: 'POST',
                    headers: { 'User-Agent': USER_AGENT, 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: 'data=' + encodeURIComponent(QUERY),
                    signal: AbortSignal.timeout(200_000),
                })
                if (!res.ok) throw new Error(`HTTP ${res.status}`)
                return await res.json()
            } catch (err) {
                console.warn(`  failed: ${err.message}`)
                if (attempt < ATTEMPTS_PER_ENDPOINT) await new Promise((r) => setTimeout(r, 10_000 * 2 ** (attempt - 1)))
            }
        }
    }
    throw new Error('All Overpass endpoints failed')
}

// Perpendicular distance (metres) of p from segment a–b, all as [x, y] metres.
function segmentDistance(p, a, b) {
    const dx = b[0] - a[0]
    const dy = b[1] - a[1]
    const len2 = dx * dx + dy * dy
    let t = len2 === 0 ? 0 : ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len2
    t = Math.max(0, Math.min(1, t))
    return Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))
}

// Iterative Douglas–Peucker over [lng, lat] points in a local equirectangular projection.
function simplify(coords, toleranceM) {
    if (coords.length <= 2) return coords
    const lat0 = coords.reduce((s, c) => s + c[1], 0) / coords.length
    const kx = EARTH_RADIUS_M * DEG * Math.cos(lat0 * DEG)
    const ky = EARTH_RADIUS_M * DEG
    const xy = coords.map(([lng, lat]) => [lng * kx, lat * ky])
    const keep = new Uint8Array(coords.length)
    keep[0] = keep[coords.length - 1] = 1
    const stack = [[0, coords.length - 1]]
    while (stack.length) {
        const [first, last] = stack.pop()
        let maxDist = 0
        let index = -1
        for (let i = first + 1; i < last; i++) {
            const d = segmentDistance(xy[i], xy[first], xy[last])
            if (d > maxDist) {
                maxDist = d
                index = i
            }
        }
        if (maxDist > toleranceM) {
            keep[index] = 1
            stack.push([first, index], [index, last])
        }
    }
    return coords.filter((_, i) => keep[i])
}

// Even-odd test against an area given as lines that together close its rings, in any order.
function contains(lines, [x, y]) {
    let inside = false
    for (const line of lines) {
        for (let i = 1; i < line.length; i++) {
            const [x1, y1] = line[i - 1]
            const [x2, y2] = line[i]
            if (y1 > y !== y2 > y && x < x1 + ((x2 - x1) * (y - y1)) / (y2 - y1)) inside = !inside
        }
    }
    return inside
}

// Where segment a–b crosses the lines, as sorted fractions of a–b.
function crossings(a, b, lines) {
    const found = []
    const dx = b[0] - a[0]
    const dy = b[1] - a[1]
    for (const line of lines) {
        for (let i = 1; i < line.length; i++) {
            const [x1, y1] = line[i - 1]
            const ex = line[i][0] - x1
            const ey = line[i][1] - y1
            const det = dx * ey - dy * ex
            if (det === 0) continue
            const t = ((x1 - a[0]) * ey - (y1 - a[1]) * ex) / det
            const u = ((x1 - a[0]) * dy - (y1 - a[1]) * dx) / det
            if (t > 0 && t < 1 && u >= 0 && u <= 1) found.push(t)
        }
    }
    return found.sort((s, t) => s - t)
}

// The parts of a line that lie on land. Segments with an end off the land are cut exactly
// where they cross the border.
function clipToLand(coords, land) {
    const onLand = coords.map((c) => contains(land, c))
    const parts = []
    let part = []
    const endPart = () => {
        if (part.length) parts.push(part)
        part = []
    }
    for (let i = 1; i < coords.length; i++) {
        const a = coords[i - 1]
        const b = coords[i]
        const cuts = onLand[i - 1] && onLand[i] ? [] : crossings(a, b, land)
        const at = (t) => (t === 0 ? a : t === 1 ? b : [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t])
        const stops = [0, ...cuts, 1]
        for (let k = 1; k < stops.length; k++) {
            if ((onLand[i - 1] && onLand[i]) || contains(land, at((stops[k - 1] + stops[k]) / 2))) {
                if (part.length === 0) part.push(at(stops[k - 1]))
                part.push(at(stops[k]))
            } else endPart()
        }
    }
    endPart()
    return parts
}

// Joins ways end to end wherever exactly two of them meet; lines end where three borders
// meet or at the national border.
function joinWays(ways) {
    const key = (c) => c.join()
    const byEnd = new Map()
    for (const way of ways) {
        for (const end of [way[0], way[way.length - 1]]) {
            if (!byEnd.has(key(end))) byEnd.set(key(end), [])
            byEnd.get(key(end)).push(way)
        }
    }
    const used = new Set()
    const follow = (start, first) => {
        const line = [start]
        let way = first
        while (way) {
            used.add(way)
            const forward = key(way[0]) === key(line[line.length - 1])
            line.push(...(forward ? way : [...way].reverse()).slice(1))
            const meeting = byEnd.get(key(line[line.length - 1]))
            way = meeting.length === 2 ? meeting.find((w) => !used.has(w)) : undefined
        }
        return line
    }
    const lines = []
    for (const meeting of byEnd.values()) {
        if (meeting.length === 2) continue
        for (const way of meeting) {
            if (used.has(way)) continue
            const start = byEnd.get(key(way[0])) === meeting ? way[0] : way[way.length - 1]
            lines.push(follow(start, way))
        }
    }
    // What is left are closed loops (an exclave inside another voivodeship).
    for (const way of ways) if (!used.has(way)) lines.push(follow(way[0], way))
    return lines
}

const round4 = (v) => Math.round(v * 1e4) / 1e4

const CACHE = process.env.OVERPASS_CACHE
let data
if (CACHE && existsSync(CACHE)) {
    data = JSON.parse(readFileSync(CACHE, 'utf8'))
} else {
    data = await fetchOverpass()
    if (CACHE) writeFileSync(CACHE, JSON.stringify(data))
}

// Outer rings only, like the outside-Poland veil.
const land = JSON.parse(readFileSync(LAND_FILE, 'utf8')).geometry.coordinates.map((polygon) => polygon[0])

const ways = new Map()
const labels = []
for (const relation of data.elements ?? []) {
    if (relation.type !== 'relation') continue
    const name = relation.tags.name.replace(/^województwo /, '')
    const voivodeship = VOIVODESHIPS[name]
    if (!voivodeship) throw new Error(`Unknown voivodeship: ${relation.tags.name}`)
    const outline = []
    for (const member of relation.members) {
        if (member.type !== 'way') continue
        const coords = member.geometry.map(({ lon, lat }) => [lon, lat])
        outline.push(coords)
        const way = ways.get(member.ref) ?? { coords, uses: 0 }
        way.uses++
        ways.set(member.ref, way)
    }
    if (!contains(outline, voivodeship.label)) throw new Error(`The label of ${name} is outside its borders`)
    labels.push({
        type: 'Feature',
        properties: { name, name_en: voivodeship.en },
        geometry: { type: 'Point', coordinates: voivodeship.label },
    })
}
const names = new Set(labels.map((f) => f.properties.name))
if (labels.length !== 16 || names.size !== 16) {
    throw new Error(`Expected 16 voivodeships, got ${labels.length} — refusing to write the file`)
}

const shared = [...ways.values()].filter((way) => way.uses === 2).map((way) => way.coords)
const borders = joinWays(shared)
    .map((line) => simplify(line, TOLERANCE_M))
    .flatMap((line) => clipToLand(line, land))
    .map((line) => line.map(([lng, lat]) => [round4(lng), round4(lat)]))
    // Rounding can collapse consecutive points; drop the duplicates.
    .map((line) => line.filter((c, i) => i === 0 || c[0] !== line[i - 1][0] || c[1] !== line[i - 1][1]))
    .filter((line) => line.length >= 2)
if (borders.length === 0) throw new Error('No shared borders found — refusing to write the file')

// The file is an OSM-derived database served publicly, so it carries its ODbL notice.
const json = JSON.stringify({
    type: 'FeatureCollection',
    attribution: '© OpenStreetMap contributors',
    license: 'ODbL-1.0',
    features: [{ type: 'Feature', properties: {}, geometry: { type: 'MultiLineString', coordinates: borders } }, ...labels],
})
writeFileSync(OUT_FILE, json)
console.log(`Tolerance: ${TOLERANCE_M} m`)
console.log(`Voivodeships: ${labels.length}, border lines: ${borders.length} (from ${shared.length} ways)`)
console.log(`Vertices: ${borders.reduce((n, line) => n + line.length, 0)}`)
console.log(`Size: ${(Buffer.byteLength(json) / 1024).toFixed(0)} KB → ${OUT_FILE}`)
