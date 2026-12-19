'use client'
import { useParams } from 'next/navigation'
import { NavShell } from '@/components/NavShell'
import { StationBoard } from '@/components/StationBoard'
import { useI18n } from '@/lib/i18n/I18nProvider'

export default function StationBoardPage() {
    const { t } = useI18n()
    const { id } = useParams<{ id: string }>()
    const stationId = id && /^\d+$/.test(id) ? parseInt(id, 10) : null

    return (
        <NavShell title={t.board.title} showBack>
            <div className="max-w-2xl mx-auto p-4 md:p-6">
                <StationBoard key={stationId} stationId={stationId} variant="page" />
            </div>
        </NavShell>
    )
}
