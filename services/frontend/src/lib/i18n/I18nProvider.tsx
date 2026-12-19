'use client'

import { useRouter } from 'next/navigation'
import { createContext, useContext, useMemo } from 'react'
import { LANG_COOKIE, MESSAGES, type Lang, type Messages } from './lang'

const ONE_YEAR_S = 365 * 24 * 60 * 60

interface I18n {
    lang: Lang
    t: Messages
    setLang: (lang: Lang) => void
}

const I18nContext = createContext<I18n | null>(null)

/** `lang` comes from the cookie read in the root layout, so the server renders the right language. */
export function I18nProvider({ lang, children }: { lang: Lang; children: React.ReactNode }) {
    const router = useRouter()
    const value = useMemo<I18n>(
        () => ({
            lang,
            t: MESSAGES[lang],
            setLang: (next) => {
                document.cookie = `${LANG_COOKIE}=${next}; path=/; max-age=${ONE_YEAR_S}; samesite=lax`
                // Re-renders the root layout with the new cookie and keeps client state.
                router.refresh()
            },
        }),
        [lang, router],
    )
    return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n(): I18n {
    const value = useContext(I18nContext)
    if (!value) throw new Error('useI18n must be used inside I18nProvider')
    return value
}
