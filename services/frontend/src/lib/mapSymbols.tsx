'use client'

import L from 'leaflet'

export type MapSymbol = 'train' | 'station'

// The parts of Leaflet the symbol canvas builds on; @types/leaflet leaves them out because
// they are internal. Checked against Leaflet 1.9.4.
declare module 'leaflet' {
    interface CircleMarkerOptions {
        /** Drawn instead of the circle, scaled to its radius, by a symbolCanvas() renderer. */
        symbol?: MapSymbol
    }
    interface CircleMarker {
        _point: L.Point
        _radius: number
        _empty(): boolean
    }
    interface Canvas {
        _ctx: CanvasRenderingContext2D
        _drawing: boolean
        _updateCircle(layer: L.CircleMarker): void
    }
}

interface SymbolShape {
    // SVG path data in CSS pixels around (0, 0), with edges on whole pixels so the symbol is
    // sharp at its own radius. The outline goes behind the body: an opaque body hides
    // its inner half, a translucent one lets it show through.
    body: string
    details: string
    // Half of the longer side. Leaflet derives the redraw bounds and the hit circle from the
    // marker's radius, so the body may not reach further than this from the centre on either axis.
    radius: number
    width: number
    height: number
}

const SYMBOL_SHAPES: Record<MapSymbol, SymbolShape> = {
    // Front of a train: rounded cab, windscreen, two lights, and the track under the bumper.
    train: {
        body: 'M-5 3V-3Q-5-7-1-7H1Q5-7 5-3V3Q5 5 3 5L5 7H3L2 6H-2L-3 7H-5L-3 5Q-5 5-5 3Z',
        details: 'M-4-1V-3Q-4-5-2-5H2Q4-5 4-3V-1ZM-4 2h2v2h-2ZM2 2h2v2h-2Z',
        radius: 7,
        width: 12,
        height: 16,
    },
    // Station building: a gabled hall with a door between two low wings, on a platform.
    station: {
        body: 'M-6 4V3H-5V-1L-4-3H-2L0-5L2-3H4L5-1V3H6V4Z',
        details: 'M-1 0h2v3h-2ZM-4 0h1v2h-1ZM3 0h1v2h-1Z',
        radius: 6,
        width: 14,
        height: 12,
    },
}

export const SYMBOL_RADIUS: Record<MapSymbol, number> = {
    train: SYMBOL_SHAPES.train.radius,
    station: SYMBOL_SHAPES.station.radius,
}

// The casing colour too, so windscreen, lights and door look cut out of the body.
export const SYMBOL_DARK = '#0a0c14'

/** Leaflet canvas that draws circle markers with a `symbol` option as that symbol. */
class SymbolCanvas extends L.Canvas {
    private readonly paths = {
        train: { body: new Path2D(SYMBOL_SHAPES.train.body), details: new Path2D(SYMBOL_SHAPES.train.details) },
        station: { body: new Path2D(SYMBOL_SHAPES.station.body), details: new Path2D(SYMBOL_SHAPES.station.details) },
    }

    _updateCircle(layer: L.CircleMarker) {
        const { symbol, fillColor, fillOpacity = 1, stroke, color, weight = 1, opacity = 1 } = layer.options
        if (!symbol) {
            super._updateCircle(layer)
            return
        }
        if (!this._drawing || layer._empty()) return

        const ctx = this._ctx
        const { body, details } = this.paths[symbol]
        const scale = layer._radius / SYMBOL_RADIUS[symbol]
        ctx.save()
        ctx.translate(layer._point.x, layer._point.y)
        ctx.scale(scale, scale)
        if (stroke) {
            ctx.globalAlpha = opacity
            ctx.strokeStyle = color ?? SYMBOL_DARK
            ctx.lineWidth = weight / scale
            ctx.lineJoin = 'round'
            ctx.stroke(body)
        }
        ctx.globalAlpha = fillOpacity
        ctx.fillStyle = fillColor ?? SYMBOL_DARK
        ctx.fill(body)
        ctx.fillStyle = SYMBOL_DARK
        ctx.fill(details)
        ctx.restore()
    }
}

export function symbolCanvas(options: L.RendererOptions): L.Canvas {
    return new SymbolCanvas(options)
}

/** The same symbol as an inline SVG at its map size, in the current text colour. */
export function MapSymbolIcon({ symbol, className, style }: { symbol: MapSymbol; className?: string; style?: React.CSSProperties }) {
    const { body, details, width, height } = SYMBOL_SHAPES[symbol]
    return (
        <svg
            aria-hidden="true"
            width={width}
            height={height}
            viewBox={`${-width / 2} ${-height / 2} ${width} ${height}`}
            className={className}
            style={style}
        >
            <path d={body} fill="currentColor" stroke={SYMBOL_DARK} strokeWidth={2} strokeLinejoin="round" paintOrder="stroke" />
            <path d={details} fill={SYMBOL_DARK} />
        </svg>
    )
}
