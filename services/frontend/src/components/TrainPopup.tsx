'use client'

import Link from 'next/link'
import { ArrowRight } from 'lucide-react'
import { formatDelay, type TrainMapPoint, type TrainMapStop } from '@/lib/api'
import { useI18n } from '@/lib/i18n/I18nProvider'
import { cn } from '@/lib/ui'

// "14:05" in both languages.
const warsawClock = new Intl.DateTimeFormat('pl-PL', {
    timeZone: 'Europe/Warsaw',
    hour: '2-digit',
    minute: '2-digit',
})

export function formatClock(instant?: string): string {
    if (!instant) return '—'
    const date = new Date(instant)
    return Number.isNaN(date.getTime()) ? '—' : warsawClock.format(date)
}

export type DelayTone = 'onTime' | 'minor' | 'major' | 'unknown'

export function delayTone(minutes?: number): DelayTone {
    if (minutes == null) return 'unknown'
    if (minutes <= 0) return 'onTime'
    if (minutes <= 5) return 'minor'
    return 'major'
}

const DELAY_TEXT_CLASS: Record<DelayTone, string> = {
    onTime: 'text-emerald-300',
    minor: 'text-amber-300',
    major: 'text-red-300',
    unknown: 'text-slate-400',
}

function StopLine({ label, stop }: { label: string; stop?: TrainMapStop }) {
    const { t } = useI18n()
    return (
        <div className="flex items-baseline justify-between gap-3">
            <dt className="sr-only">{label}</dt>
            <dd className="min-w-0 truncate text-slate-200">{stop?.station_name ?? t.popup.unknownStation}</dd>
            <dd className="flex-none tabular-nums text-slate-400">{formatClock(stop?.time)}</dd>
        </div>
    )
}

export function TrainPopupContent({ train, dataAsOf }: { train: TrainMapPoint; dataAsOf?: string }) {
    const { t } = useI18n()
    const tone = delayTone(train.delay_minutes)
    const route = train.origin && train.destination ? `${train.origin} → ${train.destination}` : undefined
    return (
        <div className="w-60 text-xs text-slate-300">
            <p className="text-sm font-semibold leading-snug text-white">{train.train_name}</p>
            <p className="mt-0.5 text-slate-400">
                {[train.carrier_code, t.popup.phase[train.phase]].filter(Boolean).join(' · ')}
            </p>
            {route && <p className="mt-1 truncate text-slate-500" title={route}>{route}</p>}

            {(train.previous_stop || train.next_stop) && (
                <dl className="mt-2.5 space-y-1 rounded-md border border-white/8 bg-black/20 px-2 py-1.5">
                    {train.previous_stop && <StopLine label={t.popup.previousStation} stop={train.previous_stop} />}
                    {train.previous_stop && train.next_stop && (
                        <div aria-hidden="true" className="pl-1 text-[10px] leading-none text-slate-600">↓</div>
                    )}
                    {train.next_stop && <StopLine label={t.popup.nextStation} stop={train.next_stop} />}
                </dl>
            )}

            <div className="mt-2.5 flex items-center justify-between gap-3">
                <span>
                    {t.popup.delay}{' '}
                    <span className={cn('font-semibold tabular-nums', DELAY_TEXT_CLASS[tone])}>
                        {train.delay_minutes == null ? t.popup.noData : formatDelay(train.delay_minutes, t)}
                    </span>
                </span>
                <span className="text-slate-500">{t.map.dataFrom(formatClock(dataAsOf))}</span>
            </div>
            {train.confidence === 'low' && (
                <p className="mt-1.5 text-[11px] text-slate-500">{t.popup.lowConfidence}</p>
            )}

            <Link
                href={`/pociagi/${train.operation_id}`}
                className="mt-3 inline-flex items-center gap-1 font-medium !text-blue-300 hover:!text-blue-200 focus-visible:rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
            >
                {t.popup.details} <ArrowRight size={13} aria-hidden="true" />
            </Link>
        </div>
    )
}
