// Generates public/geo-background.geojson — the city names the /mapa page draws on the
// administrative map under the railway network (see MapBackground in
// src/components/MapBackground.tsx).
//
// Data: Natural Earth 1:10m (https://www.naturalearthdata.com), public domain — no
// attribution required. Read from the nvkelso/natural-earth-vector GitHub mirror, pinned
// to commit ca96624a so reruns are reproducible (bump SOURCE deliberately to refresh):
// populated_places (city points with Polish and English names).
//
// Rerun only to change the selection or ranks; the output is committed. From
// services/frontend/ (Node >= 18, no dependencies):
//
//     node scripts/build-geo-background.mjs
//
// Coordinates are rounded to 4 decimals (~10 m). Every city keeps only `rank` (1 = major,
// 2 = minor; the client reveals the labels by it), `name` (Polish) and, for foreign cities
// whose English name differs, `name_en`. Polish cities keep their Polish name in English.
//
// Set NE_CACHE=<dir> to reuse downloaded source files (written there on first run).

import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const SOURCE = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/ca96624a56bd078437bca8184e78163e5039ad19/geojson'
const OUT_FILE = join(dirname(fileURLToPath(import.meta.url)), '..', 'public', 'geo-background.geojson')

// Poland plus its neighbours' border regions: everything the map shows at country zoom.
// Tighter than the map's MAX_BOUNDS — the far corners are behind the outside veil anyway.
const BBOX = { west: 12, south: 48, east: 27, north: 56 }

// Polish cities from populated_places: voivodeship seats and Warszawa are rank 1 (always
// labelled), other cities of at least MIN_POLISH_POP rank 2. Foreign capitals and big
// border-region cities (MIN_FOREIGN_POP) are context: rank 1 for capitals, rank 2 otherwise.
const MIN_POLISH_POP = 100_000
const MIN_FOREIGN_POP = 250_000
// Natural Earth still tags Elbląg as an Admin-1 capital (a pre-1999 voivodeship seat).
const DEMOTED_CAPITALS = new Set(['Elbląg'])
// populated_places has only ~24 Polish points, so it lacks two voivodeship seats and most
// cities over MIN_POLISH_POP (GUS 2023); they are added by hand.
const EXTRA_CITIES = [
    { name: 'Toruń', rank: 1, coordinates: [18.6046, 53.0138] },
    { name: 'Gorzów Wielkopolski', rank: 1, coordinates: [15.2288, 52.7368] },
    { name: 'Częstochowa', rank: 2, coordinates: [19.1203, 50.8118] },
    { name: 'Radom', rank: 2, coordinates: [21.1471, 51.4027] },
    { name: 'Sosnowiec', rank: 2, coordinates: [19.1041, 50.2863] },
    { name: 'Zabrze', rank: 2, coordinates: [18.7857, 50.3249] },
    { name: 'Bielsko-Biała', rank: 2, coordinates: [19.0584, 49.8224] },
    { name: 'Ruda Śląska', rank: 2, coordinates: [18.8556, 50.2558] },
    { name: 'Rybnik', rank: 2, coordinates: [18.5463, 50.1022] },
    { name: 'Tychy', rank: 2, coordinates: [18.9667, 50.1236] },
    { name: 'Dąbrowa Górnicza', rank: 2, coordinates: [19.1949, 50.3217] },
    { name: 'Płock', rank: 2, coordinates: [19.7065, 52.5463] },
    { name: 'Wałbrzych', rank: 2, coordinates: [16.2845, 50.7845] },
    { name: 'Chorzów', rank: 2, coordinates: [18.9545, 50.2975] },
    { name: 'Tarnów', rank: 2, coordinates: [20.9858, 50.0121] },
]

async function load(name) {
    const cacheDir = process.env.NE_CACHE
    const cached = cacheDir && join(cacheDir, `${name}.geojson`)
    if (cached && existsSync(cached)) return JSON.parse(readFileSync(cached, 'utf8'))
    console.log(`Downloading ${name} …`)
    const res = await fetch(`${SOURCE}/${name}.geojson`, { signal: AbortSignal.timeout(120_000) })
    if (!res.ok) throw new Error(`${name}: HTTP ${res.status}`)
    const text = await res.text()
    if (cached) {
        mkdirSync(cacheDir, { recursive: true })
        writeFileSync(cached, text)
    }
    return JSON.parse(text)
}

const inBox = ([lng, lat]) => lng >= BBOX.west && lng <= BBOX.east && lat >= BBOX.south && lat <= BBOX.north

const round4 = (v) => Math.round(v * 1e4) / 1e4

const features = []

function addCities(collection) {
    for (const f of collection.features) {
        const p = f.properties ?? {}
        const coords = f.geometry?.coordinates
        if (!coords || !inBox(coords)) continue
        const polish = p.ADM0_A3 === 'POL'
        const name = p.NAME_PL || p.NAME
        let rank
        if (polish) {
            const capital = p.FEATURECLA === 'Admin-0 capital' || p.FEATURECLA === 'Admin-1 capital'
            if (capital && !DEMOTED_CAPITALS.has(name)) rank = 1
            else if (p.POP_MAX >= MIN_POLISH_POP) rank = 2
        } else if (p.FEATURECLA === 'Admin-0 capital') rank = 1
        else if (p.POP_MAX >= MIN_FOREIGN_POP) rank = 2
        if (!rank) continue
        features.push({
            type: 'Feature',
            properties: { rank, name, ...(!polish && p.NAME_EN && p.NAME_EN !== name && { name_en: p.NAME_EN }) },
            geometry: { type: 'Point', coordinates: [round4(coords[0]), round4(coords[1])] },
        })
    }
    for (const c of EXTRA_CITIES) {
        features.push({ type: 'Feature', properties: { rank: c.rank, name: c.name }, geometry: { type: 'Point', coordinates: c.coordinates } })
    }
}

addCities(await load('ne_10m_populated_places'))

if (features.length === 0) throw new Error('No features selected — refusing to write an empty file')

const json = JSON.stringify({ type: 'FeatureCollection', attribution: 'Natural Earth (public domain)', features })
writeFileSync(OUT_FILE, json)
console.log(`Cities: ${features.length}`)
console.log(`Size: ${(Buffer.byteLength(json) / 1024).toFixed(0)} KB → ${OUT_FILE}`)
