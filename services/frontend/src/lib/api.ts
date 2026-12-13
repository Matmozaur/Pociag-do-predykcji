const BASE =
    typeof window !== 'undefined'
        ? (process.env.NEXT_PUBLIC_API_BASE ?? '/bff')
        : `${process.env.API_URL ?? 'http://localhost:8080'}`

/** Error thrown by `apiFetch` for non-2xx responses; `status` is the HTTP status code. */
export class ApiError extends Error {
    constructor(
        message: string,
        readonly status: number,
    ) {
        super(message)
        this.name = 'ApiError'
    }
}

export async function apiFetch<T>(
    path: string,
    params?: Record<string, string | undefined>,
): Promise<T> {
    const base =
        typeof window !== 'undefined' ? window.location.origin : 'http://localhost:3000'
    const url = new URL(`${BASE}${path}`, base)
    if (params) {
        Object.entries(params).forEach(([k, v]) => {
            if (v !== undefined) {
                url.searchParams.set(k, v)
            }
        })
    }

    const res = await fetch(url.toString())

    if (!res.ok) {
        const err = await res.json().catch(() => ({ message: res.statusText }))
        throw new ApiError((err as { message?: string }).message ?? 'Błąd API', res.status)
    }

    return res.json() as Promise<T>
}

export type TrainStatus = 'not_started' | 'in_progress' | 'completed' | 'cancelled' | 'partial_cancelled'

export interface StationSuggestion {
    external_id: number
    name: string
    city?: string
}

export interface StationSuggestionsResponse {
    suggestions: StationSuggestion[]
}

export interface MapStation {
    external_id: number
    name: string
    city?: string
    latitude: number
    longitude: number
}

export interface StationMapResponse {
    stations: MapStation[]
}

export interface TrainMapStop {
    station_name?: string
    /** RFC 3339 instant: effective departure for previous_stop, effective arrival for next_stop. */
    time: string
    latitude?: number
    longitude?: number
}

export interface TrainMapPoint {
    operation_id: number
    train_name: string
    carrier_code?: string
    status: TrainStatus
    phase: 'not_departed' | 'at_station' | 'en_route' | 'arrived'
    delay_minutes?: number
    latitude: number
    longitude: number
    progress: number
    method: 'station' | 'interpolated' | 'interpolated_sparse'
    confidence: 'high' | 'medium' | 'low'
    previous_stop?: TrainMapStop
    next_stop?: TrainMapStop
    origin?: string
    destination?: string
}

export interface TrainMapResponse {
    trains: TrainMapPoint[]
    unpositioned_count: number
    generated_at: string
    data_as_of?: string
}

export interface StationBoardRow {
    operation_id: number
    train_name: string
    train_number?: string
    commercial_category?: string
    carrier?: {
        code: string
        name?: string
    }
    origin?: string
    destination?: string
    planned_time?: string
    expected_time?: string
    expected_at?: string
    delay_minutes?: number
    platform?: string
    track?: string
    status: TrainStatus
    is_cancelled: boolean
    is_confirmed: boolean
}

export interface StationBoardView {
    station: {
        external_id: number
        name: string
        city?: string
        latitude?: number
        longitude?: number
    }
    generated_at: string
    data_as_of?: string
    at_station: StationBoardRow[]
    arrivals: StationBoardRow[]
    departures: StationBoardRow[]
}

export interface CarrierInfo {
    code: string
    name?: string
}

export interface ScheduleSearchResult {
    route_id: number
    train_name: string
    carrier: CarrierInfo
    commercial_category?: string
    departure: { station_name: string; station_external_id: number; time: string }
    arrival: { station_name: string; station_external_id: number; time: string }
    duration_minutes: number
    stops_count: number
}

export interface PaginationMeta {
    total: number
    limit: number
    offset: number
    has_more: boolean
}

export interface ScheduleSearchResponse {
    data: ScheduleSearchResult[]
    pagination: PaginationMeta
    query: { from?: string; to?: string; date?: string }
}

export interface ScheduleStopView {
    station_name: string
    station_external_id: number
    order: number
    arrival_time?: string
    departure_time?: string
    platform?: string
}

export interface ScheduleDetailView {
    route_id: number
    train_name: string
    carrier: CarrierInfo
    commercial_category?: string
    national_number?: string
    stops: ScheduleStopView[]
    operating_dates: string[]
    total_duration_minutes?: number
}

export type DelayRange = '0-5' | '5-10' | '10-20' | '20-40' | '40-60' | '60-120' | '120+'

/** Arrival delay d in (min_minutes, max_minutes]; the first range also holds on-time arrivals. */
export interface DelayBucket {
    range: DelayRange
    min_minutes: number
    max_minutes?: number
    probability: number
}

export interface DelayPrediction {
    route_id: number
    train_name: string
    date: string
    from: { station_name: string; station_external_id: number; time: string }
    to: { station_name: string; station_external_id: number; time: string }
    buckets: DelayBucket[]
    most_likely: DelayRange
    model_version: string
    /** True while the api returns a placeholder instead of a model output. */
    is_mock: boolean
    /** Name of the classification model behind `buckets`; absent when no trained model answered. */
    classification_model?: string
    /** Name of the regression model behind `expected_delay_min`; absent when none gave it. */
    regression_model?: string
    /** Days those models were trained (YYYY-MM-DD); present with their names. */
    classification_trained_on?: string
    regression_trained_on?: string
    /** Estimated arrival delay in minutes (negative: early); absent when there is no estimate. */
    expected_delay_min?: number
    generated_at: string
}

/** How many days ahead a delay can be predicted (today included). */
export const DELAY_PREDICTION_HORIZON_DAYS = 14

export interface LiveTrainSummary {
    operation_id: number
    train_name: string
    carrier_code?: string
    status: TrainStatus
    status_code: 'S' | 'P' | 'C' | 'X' | 'Q'
    current_station?: string
    next_station?: string
    delay_minutes?: number
    origin?: string
    destination?: string
}

export interface LiveTrainsResponse {
    data: LiveTrainSummary[]
    pagination: PaginationMeta
    generated_at: string
}

export interface TrainStopView {
    station_name: string
    station_external_id: number
    sequence: number
    planned_arrival?: string
    planned_departure?: string
    actual_arrival?: string
    actual_departure?: string
    arrival_delay_minutes?: number
    departure_delay_minutes?: number
    is_confirmed: boolean
    is_cancelled: boolean
}

export interface TrainDetailView {
    operation_id: number
    train_name: string
    carrier?: CarrierInfo
    operating_date: string
    status: TrainStatus
    status_code: string
    stops: TrainStopView[]
}

export interface DisruptionSummaryView {
    id: number
    start_station?: string
    end_station?: string
    message: string
    date_from?: string
    date_to?: string
    affected_routes_count: number
    severity: 'low' | 'medium' | 'high'
}

export interface DisruptionListView {
    data: DisruptionSummaryView[]
    pagination: PaginationMeta
}

export interface DashboardOverview {
    statistics: {
        date: string
        total_trains: number
        in_progress: number
        completed: number
        cancelled: number
        avg_delay_minutes?: number
        on_time_percentage?: number
    }
    disruptions_active: number
    data_freshness: {
        schedules_last_updated?: string
        operations_last_updated?: string
    }
}

export const api = {
    searchStations: (q: string, limit = 10) =>
        apiFetch<StationSuggestionsResponse>('/api/v1/search/stations', {
            q,
            limit: String(limit),
        }),

    searchSchedules: (params: {
        from: string
        to: string
        date: string
        carriers?: string
        categories?: string
        sort?: 'departure' | 'arrival' | 'duration'
        limit?: number
        offset?: number
    }) =>
        apiFetch<ScheduleSearchResponse>('/api/v1/schedules/search', {
            from: params.from,
            to: params.to,
            date: params.date,
            carriers: params.carriers,
            categories: params.categories,
            sort: params.sort,
            limit: params.limit ? String(params.limit) : undefined,
            offset: params.offset !== undefined ? String(params.offset) : undefined,
        }),

    getScheduleDetail: (routeId: number) =>
        apiFetch<ScheduleDetailView>(`/api/v1/schedules/${routeId}`),

    getDelayPrediction: (routeId: number, params: { date: string; from?: number; to?: number }) =>
        apiFetch<DelayPrediction>(`/api/v1/schedules/${routeId}/delay-prediction`, {
            date: params.date,
            from: params.from !== undefined ? String(params.from) : undefined,
            to: params.to !== undefined ? String(params.to) : undefined,
        }),

    getLiveTrains: (params?: { carriers?: string; sort?: 'delay'; limit?: number; offset?: number }) =>
        apiFetch<LiveTrainsResponse>('/api/v1/trains/live', {
            carriers: params?.carriers,
            sort: params?.sort,
            limit: params?.limit ? String(params.limit) : undefined,
            offset: params?.offset ? String(params.offset) : undefined,
        }),

    getTrainDetail: (operationId: number) =>
        apiFetch<TrainDetailView>(`/api/v1/trains/${operationId}`),

    listDisruptions: (limit = 20, offset?: number) =>
        apiFetch<DisruptionListView>('/api/v1/disruptions', {
            limit: String(limit),
            offset: offset !== undefined ? String(offset) : undefined,
        }),

    getDashboardOverview: () => apiFetch<DashboardOverview>('/api/v1/dashboard/overview'),

    getMapStations: () => apiFetch<StationMapResponse>('/api/v1/map/stations'),

    getMapTrains: (carriers?: string) =>
        apiFetch<TrainMapResponse>('/api/v1/map/trains', { carriers }),

    getStationBoard: (externalId: number, limit?: number) =>
        apiFetch<StationBoardView>(`/api/v1/stations/${externalId}/board`, {
            limit: limit !== undefined ? String(limit) : undefined,
        }),
}

export function formatDelay(minutes: number | null | undefined): string {
    if (minutes == null) return '-'
    if (minutes === 0) return 'Na czas'
    if (minutes > 0) return `+${minutes} min`
    return `${minutes} min`
}

export function delayVariant(
    minutes: number | null | undefined,
): 'success' | 'warning' | 'danger' {
    if (minutes == null || minutes <= 1) return 'success'
    if (minutes < 15) return 'warning'
    return 'danger'
}

export function statusLabel(status: string): string {
    const map: Record<string, string> = {
        not_started: 'Nie rozpoczęty',
        in_progress: 'W trasie',
        completed: 'Zakończony',
        cancelled: 'Odwołany',
        partial_cancelled: 'Częściowo odwołany',
    }
    return map[status] ?? status
}

export function statusVariant(status: string): 'success' | 'warning' | 'danger' | 'default' {
    if (status === 'in_progress') return 'success'
    if (status === 'not_started') return 'default'
    if (status === 'cancelled') return 'danger'
    if (status === 'partial_cancelled') return 'warning'
    return 'default'
}
