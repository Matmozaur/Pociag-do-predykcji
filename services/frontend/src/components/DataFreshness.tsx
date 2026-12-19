'use client'

import { formatDistanceToNowStrict, type Locale } from 'date-fns'
import { enGB, pl } from 'date-fns/locale'
import { useI18n } from '@/lib/i18n/I18nProvider'
import type { Lang } from '@/lib/i18n/lang'
import { Badge } from '@/lib/ui'

const STALE_AFTER_MS = 20 * 60_000

const DATE_LOCALES: Record<Lang, Locale> = { pl, en: enGB }

// "14:05" in both languages.
const warsawClock = new Intl.DateTimeFormat('pl-PL', {
    timeZone: 'Europe/Warsaw',
    hour: '2-digit',
    minute: '2-digit',
})

/** Shows when operations data was last refreshed from PLK, with a warning when it is stale. */
export function DataFreshness({ lastUpdated, className }: { lastUpdated?: string; className?: string }) {
    const { lang, t } = useI18n()
    if (!lastUpdated) return null
    const updatedAt = new Date(lastUpdated)
    if (Number.isNaN(updatedAt.getTime())) return null
    const isStale = Date.now() - updatedAt.getTime() > STALE_AFTER_MS

    return (
        <div className={className}>
            <p className="text-xs text-slate-500">{t.freshness.dataFrom(warsawClock.format(updatedAt))}</p>
            {isStale && (
                <Badge variant="warning" className="mt-1 rounded-lg">
                    {t.freshness.stale(formatDistanceToNowStrict(updatedAt, { locale: DATE_LOCALES[lang], addSuffix: true }))}
                </Badge>
            )}
        </div>
    )
}
