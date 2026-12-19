'use client'
import Link from 'next/link'
import { ArrowRight, SearchX } from 'lucide-react'
import { useI18n } from '@/lib/i18n/I18nProvider'
import { EmptyState } from '@/lib/ui'
import { NavShell } from '@/components/NavShell'

export default function NotFound() {
    const { t } = useI18n()
    return (
        <NavShell>
            <div className="max-w-2xl mx-auto p-4 md:p-6">
                <EmptyState
                    icon={<SearchX />}
                    title={t.notFound.title}
                    description={t.notFound.description}
                    action={
                        <Link
                            href="/mapa"
                            className="inline-flex items-center gap-1 rounded text-sm font-medium text-blue-400 hover:text-blue-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                        >
                            {t.notFound.toMap} <ArrowRight size={14} aria-hidden="true" />
                        </Link>
                    }
                />
            </div>
        </NavShell>
    )
}
