'use client'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { format } from 'date-fns'
import Link from 'next/link'
import { ArrowRight, Clock, MapPin, Search, Train } from 'lucide-react'
import { api, type ScheduleSearchResult, type StationSuggestion } from '@/lib/api'
import { useI18n } from '@/lib/i18n/I18nProvider'
import { Button, Card, EmptyState, Input, Spinner } from '@/lib/ui'
import { NavShell } from '@/components/NavShell'

interface SearchParams {
    from: string
    to: string
    date: string
}

const CARRIER_COLORS: Record<string, string> = {
    IC: 'bg-red-500/20 text-red-400',
    TLK: 'bg-orange-500/20 text-orange-400',
    KM: 'bg-purple-500/20 text-purple-400',
    REG: 'bg-slate-500/20 text-slate-400',
}

interface StationAutocompleteProps {
    label: string
    placeholder?: string
    value: string
    onSelect: (station: StationSuggestion) => void
}

function StationAutocomplete({ label, placeholder, value, onSelect }: StationAutocompleteProps) {
    const { t } = useI18n()
    const [inputValue, setInputValue] = useState(value)
    const [debouncedQ, setDebouncedQ] = useState('')
    const [open, setOpen] = useState(false)
    const containerRef = useRef<HTMLDivElement>(null)

    useEffect(() => {
        setInputValue(value)
    }, [value])

    useEffect(() => {
        const timer = setTimeout(() => {
            setDebouncedQ(inputValue)
        }, 300)
        return () => clearTimeout(timer)
    }, [inputValue])

    const stationsQuery = useQuery({
        queryKey: ['stations', debouncedQ],
        queryFn: () => api.searchStations(debouncedQ),
        enabled: debouncedQ.length >= 2,
        staleTime: 60_000,
    })

    useEffect(() => {
        function handleOutsideClick(e: MouseEvent) {
            if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
                setOpen(false)
            }
        }

        document.addEventListener('mousedown', handleOutsideClick)
        return () => document.removeEventListener('mousedown', handleOutsideClick)
    }, [])

    const suggestions = useMemo(() => stationsQuery.data?.suggestions ?? [], [stationsQuery.data])

    return (
        <div ref={containerRef} className="relative">
            <div className="relative">
                <Input
                    label={label}
                    placeholder={placeholder ?? t.search.stationPlaceholder}
                    value={inputValue}
                    onChange={(e) => {
                        setInputValue(e.target.value)
                        setOpen(true)
                    }}
                    onFocus={() => setOpen(true)}
                    autoComplete="off"
                />
                {stationsQuery.isLoading && debouncedQ.length >= 2 && (
                    <div className="absolute right-3 top-1/2 mt-2 -translate-y-1/2">
                        <Spinner className="h-4 w-4" />
                    </div>
                )}
            </div>

            {open && suggestions.length > 0 && (
                <ul className="absolute z-50 mt-1 w-full overflow-hidden rounded-lg border border-[#2d3148] bg-[#222536] shadow-xl">
                    {suggestions.map((station) => (
                        <li key={station.external_id}>
                            <button
                                className="w-full px-3 py-2.5 text-left text-sm transition-colors hover:bg-[#2d3148]"
                                onMouseDown={(e) => {
                                    e.preventDefault()
                                }}
                                onClick={() => {
                                    setInputValue(station.name)
                                    setOpen(false)
                                    onSelect(station)
                                }}
                            >
                                <div className="flex items-center gap-2">
                                    <MapPin size={14} className="flex-shrink-0 text-slate-500" />
                                    <div>
                                        <span className="text-white">{station.name}</span>
                                        {station.city && station.city !== station.name && (
                                            <span className="ml-1 text-xs text-slate-500">({station.city})</span>
                                        )}
                                    </div>
                                </div>
                            </button>
                        </li>
                    ))}
                </ul>
            )}
        </div>
    )
}

function StationBoardLink({ station }: { station: StationSuggestion | null }) {
    const { t } = useI18n()
    if (!station) return null
    return (
        <Link
            href={`/stations/${station.external_id}`}
            className="mt-1.5 inline-flex items-center gap-1 text-xs font-medium text-blue-400 hover:text-blue-300"
        >
            {t.board.title} <ArrowRight size={12} aria-hidden="true" />
            <span className="sr-only">: {station.name}</span>
        </Link>
    )
}

function ConnectionResultCard({ result }: { result: ScheduleSearchResult }) {
    const { t } = useI18n()
    const category = result.commercial_category ?? result.carrier.code
    const colorClass = CARRIER_COLORS[category] ?? 'bg-blue-500/20 text-blue-400'

    return (
        <Link href={`/rozklad/${result.route_id}`} className="block">
            <Card className="flex items-center gap-3 sm:gap-4">
                <span className={`flex-shrink-0 rounded-md px-2 py-1 text-xs font-bold ${colorClass}`}>
                    {category}
                </span>

                <div className="min-w-0 flex-1">
                    <p className="line-clamp-2 break-words text-sm font-semibold text-white sm:truncate">{result.train_name}</p>
                    <div className="mt-0.5 flex min-w-0 items-center gap-1 text-xs text-slate-500">
                        <MapPin size={11} className="flex-none" />
                        <span className="truncate">
                            {result.carrier.name} · {t.common.stops(result.stops_count)}
                        </span>
                    </div>
                </div>

                <div className="flex flex-shrink-0 flex-col items-end text-sm">
                    <div className="flex items-center gap-1.5 tabular-nums sm:gap-2">
                        <span className="font-semibold text-white">{result.departure.time}</span>
                        <span className="text-slate-600">→</span>
                        <span className="font-semibold text-white">{result.arrival.time}</span>
                    </div>
                    <div className="mt-0.5 flex items-center gap-1 text-xs text-slate-500">
                        <Clock size={11} />
                        <span>
                            {Math.floor(result.duration_minutes / 60)}h{' '}
                            {result.duration_minutes % 60 > 0 ? `${result.duration_minutes % 60}min` : ''}
                        </span>
                    </div>
                </div>
            </Card>
        </Link>
    )
}

export default function WyszukajPage() {
    const { t } = useI18n()
    const [fromStation, setFromStation] = useState<StationSuggestion | null>(null)
    const [toStation, setToStation] = useState<StationSuggestion | null>(null)
    const [date, setDate] = useState(format(new Date(), 'yyyy-MM-dd'))
    const [submitted, setSubmitted] = useState<SearchParams | null>(null)

    const scheduleQuery = useQuery({
        queryKey: ['schedules', submitted],
        queryFn: () => api.searchSchedules(submitted!),
        enabled:
            submitted !== null &&
            submitted.from.length > 0 &&
            submitted.to.length > 0 &&
            submitted.date.length > 0,
        staleTime: 30_000,
    })

    function handleSearch() {
        if (!fromStation || !toStation) return
        setSubmitted({
            from: String(fromStation.external_id),
            to: String(toStation.external_id),
            date,
        })
    }

    return (
        <NavShell title={t.search.title}>
            <div className="max-w-2xl mx-auto p-4 md:p-6 space-y-6">
                <div>
                    <h1 className="text-xl font-bold text-white mb-1">{t.search.title}</h1>
                    <p className="text-sm text-slate-500">{t.search.subtitle}</p>
                </div>

                {/* Search form */}
                <div className="bg-[#1a1d27] border border-[#2d3148] rounded-xl p-4 space-y-4">
                    <div>
                        <StationAutocomplete
                            label={t.search.from}
                            placeholder={t.search.fromPlaceholder}
                            value={fromStation?.name ?? ''}
                            onSelect={setFromStation}
                        />
                        <StationBoardLink station={fromStation} />
                    </div>
                    <div>
                        <StationAutocomplete
                            label={t.search.to}
                            placeholder={t.search.toPlaceholder}
                            value={toStation?.name ?? ''}
                            onSelect={setToStation}
                        />
                        <StationBoardLink station={toStation} />
                    </div>
                    <div className="flex flex-col gap-1">
                        <label className="text-xs font-medium text-slate-400 uppercase tracking-wide">
                            {t.search.date}
                        </label>
                        <input
                            type="date"
                            value={date}
                            min={format(new Date(), 'yyyy-MM-dd')}
                            onChange={(e) => setDate(e.target.value)}
                            className="w-full rounded-lg bg-[#222536] border border-[#2d3148] px-3 py-2 text-slate-100 focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-colors"
                        />
                    </div>
                    <Button
                        className="w-full"
                        size="lg"
                        onClick={handleSearch}
                        disabled={!fromStation || !toStation || scheduleQuery.isLoading}
                    >
                        {scheduleQuery.isLoading ? (
                            <Spinner className="mr-2 h-4 w-4" />
                        ) : (
                            <Search size={16} className="mr-2" />
                        )}
                        {t.search.submit}
                    </Button>
                </div>

                {/* Results */}
                {submitted && (
                    <div>
                        {scheduleQuery.isLoading ? (
                            <div className="flex justify-center py-12">
                                <Spinner className="h-8 w-8" />
                            </div>
                        ) : scheduleQuery.isError ? (
                            <EmptyState
                                title={t.common.errorTitle}
                                description={t.search.error}
                                action={
                                    <Button variant="secondary" onClick={() => scheduleQuery.refetch()}>
                                        {t.common.retry}
                                    </Button>
                                }
                            />
                        ) : scheduleQuery.data && scheduleQuery.data.data.length > 0 ? (
                            <div className="space-y-3">
                                <p className="text-xs text-slate-500">
                                    {t.common.connectionsFound(scheduleQuery.data.pagination.total)}
                                </p>
                                {scheduleQuery.data.data.map((result) => (
                                    <ConnectionResultCard key={result.route_id} result={result} />
                                ))}
                            </div>
                        ) : (
                            <EmptyState
                                icon={<Train />}
                                title={t.search.noneTitle}
                                description={t.search.none}
                            />
                        )}
                    </div>
                )}
            </div>
        </NavShell>
    )
}
